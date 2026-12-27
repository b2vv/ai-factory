package ingest

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/wal"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"
)

// Reclaim removes only checkpoint-covered records verified byte-for-byte in the
// authoritative archive. Quarantine, pending records and ambiguous journals remain.
// Canonical receipt and dedup lookup fall back to that same archive after reclamation, and to the
// receipt journal when the archive is unreachable (T43).
func (i *Ingestor) Reclaim() (CompactOutcome, error) { return i.ReclaimGated(nil) }

// ReclaimGated additionally preserves records currently withheld by policy, even
// if an older authoritative archive copy exists. Caller holds the authority fence.
func (i *Ingestor) ReclaimGated(eligible func(archive.Record) bool) (CompactOutcome, error) {
	return i.ReclaimBudgeted(eligible, i.acct.WALMaintenanceLimit())
}

// ReclaimBudgeted applies the caller's measured live/free staging ceiling in
// addition to the configured WAL cap. Caller serializes other resource writers.
func (i *Ingestor) ReclaimBudgeted(eligible func(archive.Record) bool, peakLimit int64) (CompactOutcome, error) {
	i.mu.Lock()
	return i.reclaimBudgetedLocked(eligible, peakLimit)
}

// ReclaimWithUsage serves explicit maintenance and the background worker (api.Server.ReclaimOnce, T43). The caller
// holds the cross-writer authority fence and supplies a reconciled measurement.
// Pending archive debt is read under the same lock as generation selection/flip.
func (i *Ingestor) ReclaimWithUsage(eligible func(archive.Record) bool, usage config.Usage) (CompactOutcome, error) {
	i.mu.Lock()
	current, e := wal.ManagedBytes(i.dir)
	if e != nil {
		i.mu.Unlock()
		return CompactOutcome{}, e
	}
	peak, e := i.acct.MaintenancePeakWithPending(usage, current, i.pendingArchiveBytes)
	if e != nil {
		i.mu.Unlock()
		return CompactOutcome{}, fmt.Errorf("%w: %v", wal.ErrMaintenanceBudget, e)
	}
	return i.reclaimBudgetedLocked(eligible, peak)
}

// Consumes the held ingest lock and releases it on every path.
func (i *Ingestor) reclaimBudgetedLocked(eligible func(archive.Record) bool, peakLimit int64) (CompactOutcome, error) {
	if peakLimit <= 0 {
		i.mu.Unlock()
		return CompactOutcome{}, wal.ErrMaintenanceBudget
	}
	if peakLimit > i.acct.WALMaintenanceLimit() {
		peakLimit = i.acct.WALMaintenanceLimit()
	}
	// A pass that would find nothing to select must still release an intent stranded by an earlier
	// pass whose Finish failed after the flip (round 3, finding 3).
	if err := i.reconcileOwnIntentLocked(); err != nil {
		i.mu.Unlock()
		return CompactOutcome{}, err
	}
	var err error
	if i.reclaimScan == nil {
		i.reclaimScan, err = wal.NewScanner(i.dir, i.acct.WALMaintenanceLimit())
		if err != nil {
			i.mu.Unlock()
			return CompactOutcome{}, err
		}
		// A new scan starts a new selection. The selection grows across passes (T43): one pass
		// reads a bounded batch, but the compaction runs on everything selected so far, so a WAL
		// near its cap can still shrink in one flip instead of staging almost every record.
		i.reclaimDrop, i.reclaimMeta = map[string]archive.Record{}, map[string]journalEntry{}
	}
	// T43: a small batch, every record of which is verified before the next pass: the scanner has
	// already moved past the batch, so a record left unverified here would be skipped until the
	// next full scan (a stall with a slow archive near the cap).
	recs, done, err := i.reclaimScan.Next(32, 16<<20)
	if err != nil {
		i.reclaimScan = nil
		i.mu.Unlock()
		if errors.Is(err, wal.ErrScanChanged) {
			return CompactOutcome{}, nil
		}
		return CompactOutcome{}, err
	}
	if done {
		i.reclaimScan = nil
	}
	drop, dropMeta := i.reclaimDrop, i.reclaimMeta
	for _, rc := range recs {
		if rc.Seq <= i.reclaimAfter {
			continue
		}
		i.reclaimAfter = rc.Seq
		if rc.Seq > i.committed {
			continue
		}
		var r archive.Record
		if err = decodeWALRecord(rc, &r); err != nil {
			i.mu.Unlock()
			return CompactOutcome{}, err
		}
		if eligible != nil && !eligible(r) {
			continue
		}
		// Opaque historical receipt aliases are not reconstructible from an archive identity.
		// Keep their WAL evidence until explicit purge; never silently invalidate them.
		if rc.Key != archive.IdentityKey(r) {
			continue
		}
		stored, found, e := i.store.Lookup(r)
		if e != nil {
			i.mu.Unlock()
			return CompactOutcome{}, e
		}
		if found && stored == r {
			if rc.Version == 2 {
				same, e := i.verifyEnvelopeSource(rc)
				if e != nil {
					i.reclaimScan = nil
					i.reclaimAfter = 0
					i.mu.Unlock()
					return CompactOutcome{}, e
				}
				if !same {
					continue
				}
			}
			drop[archive.IdentityKey(r)] = r
			var eventTime *time.Time
			if env, e := archive.DecodeEnvelope(rc.Version, rc.Payload); e == nil {
				eventTime = env.Metadata.SourceEventTime
			}
			dropMeta[archive.IdentityKey(r)] = reclaimedEntry(r, rc.Seq, wal.RecordCost(rc.Key, rc.Payload), eventTime)
		}
	}
	if done {
		i.reclaimAfter = 0
	}
	// Records selected in earlier passes are rechecked against the current policy.
	if eligible != nil {
		for k, r := range drop {
			if !eligible(r) {
				delete(drop, k)
				delete(dropMeta, k)
			}
		}
	}
	if len(drop) == 0 {
		i.mu.Unlock()
		return CompactOutcome{}, nil
	}
	// The complete-generation transition remains bounded by the configured input cap; selection
	// above is incremental and holds at most the selected records, themselves bounded by that cap.
	all, rep, e := wal.AcceptedWithin(i.dir, i.acct.WALMaintenanceLimit())
	if e != nil || rep.IsBlocked() {
		i.mu.Unlock()
		if e != nil {
			return CompactOutcome{}, e
		}
		return CompactOutcome{}, fmt.Errorf("ingest: reclaim refused on BLOCKED WAL")
	}
	formats := map[string]uint8{}
	for _, rc := range all {
		formats[rc.Key] = rc.Version
	}
	keepRaw := func(key string, payload []byte) bool {
		var r archive.Record
		if decodeWALRecord(wal.Record{Key: key, Payload: payload, Version: formats[key]}, &r) != nil {
			return true
		}
		stored, ok := drop[archive.IdentityKey(r)]
		return !ok || stored != r
	}
	budget := wal.MaintenanceBudget{MaxInputBytes: i.acct.WALMaintenanceLimit(), MaxPeakBytes: peakLimit}
	// 64 bytes bounds the JSON watermark replacement; 3 bytes covers the marker.
	plan, e := wal.PlanCompaction(i.dir, all, keepRaw, budget, 67)
	if e != nil {
		i.mu.Unlock()
		if errors.Is(e, wal.ErrMaintenanceBudget) && !done {
			// Not enough selected yet for the new generation to fit: keep selecting.
			return CompactOutcome{}, nil
		}
		return CompactOutcome{}, e
	}
	// T43: the journal entries this pass drops, in WAL order. Their bytes (and the journal's creation
	// and commit file) are part of the same budget reservation as the WAL staging, made before any write.
	// The selection maps persist across passes, so they are read here, never consumed: a pass that
	// fails after this point must still journal every selected identity on its retry.
	entries := make([]journalEntry, 0, len(dropMeta))
	seen := map[string]bool{}
	for _, rc := range all {
		var r archive.Record
		if decodeWALRecord(rc, &r) != nil {
			continue
		}
		k := archive.IdentityKey(r)
		if en, ok := dropMeta[k]; ok && drop[k] == r && !seen[k] {
			entries = append(entries, en)
			seen[k] = true
		}
	}
	entries = i.journal.uncommitted(entries)
	journalGrowth, e := i.journal.appendGrowth(entries)
	if e != nil {
		i.mu.Unlock()
		return CompactOutcome{}, e
	}
	if e = i.reserveMaintenance(all, keepRaw, plan.PeakBytes-plan.InputBytes+journalGrowth); e != nil {
		i.mu.Unlock()
		return CompactOutcome{}, e
	}
	i.reclaimScan = nil
	// The journal exists (and is committed) before the reclaimed marker, so a reader never sees a
	// reclaim without the journal that covers it.
	if e = i.journal.create(); e != nil {
		i.mu.Unlock()
		return CompactOutcome{}, e
	}
	i.reclaimDrop, i.reclaimMeta = nil, nil
	// Persist the need for archive dedup BEFORE dropping any WAL evidence. The marker is published
	// by atomic rename (T43 S7 round 3, finding 1): a crash leaves it absent (nothing dropped yet)
	// or complete, never empty, which Open would refuse.
	if !i.hasReclaimed {
		if e = publishReclaimedMarker(i.dir); e != nil {
			i.mu.Unlock()
			return CompactOutcome{}, e
		}
		i.hasReclaimed = true
	}
	// T43: journal every identity this pass drops (every pass, not only the first) and commit it
	// BEFORE compaction removes its WAL evidence, so receipts and dedup survive an archive outage.
	// A retried pass appends only entries the journal does not already hold identically.
	if e = i.journal.append(entries); e != nil {
		i.mu.Unlock()
		return CompactOutcome{}, e
	}
	// Keep the reservation fence through the transition: a concurrent Accept
	// cannot consume the reserved staging bytes between preflight and the flip.
	defer i.mu.Unlock()
	out, e := i.compactLocked(func(r archive.Record) bool { stored, ok := drop[archive.IdentityKey(r)]; return !ok || stored != r })
	if e == nil && out.Dropped > 0 {
		i.walFull = false
	}
	return out, e
}

// reclaimHeadroom is WAL space admission keeps free (T43): a WAL filled with committed records must
// still fit its compaction sentinel, checkpoint scratch and metadata files under the cap, or reclaim
// could never shrink it again. 1/32 of the cap, at least 256 bytes, at most 4 KiB.
// AdmissibleWALBytes is the WAL size admission can reach under walCap. Compaction stages the records
// it keeps beside the old generation, and nothing bounds how many are kept (records withheld by
// policy or not yet committed), so the WAL is filled only to half of the cap minus the headroom: a
// full rewrite of everything it holds then still fits (T43 S7 round 3, finding 4). Automatic
// reclaim thresholds are fractions of it, so 1.0 is reachable.
func AdmissibleWALBytes(walCap int64) int64 { return (walCap - reclaimHeadroom(walCap)) / 2 }

// ErrRecordTooLarge refuses a record that could not be admitted even into an empty WAL under the
// half-cap rule: reclaim cannot make room for it, so it is not WAL backpressure (round 4, finding 6).
var ErrRecordTooLarge = errors.New("ingest: record too large for the WAL cap")

func neverFits(cost, walCap int64) bool { return cost > 0 && 2*cost+reclaimHeadroom(walCap) > walCap }

// admissionWALBytes is the WAL figure admission compares, with the record's cost added on top,
// against the cap: growth is admitted only while 2*(wal+cost)+headroom <= cap.
func admissionWALBytes(walBytes, cost, walCap int64) int64 {
	if cost == 0 {
		return walBytes + reclaimHeadroom(walCap) // no growth (a duplicate)
	}
	return 2*walBytes + cost + reclaimHeadroom(walCap)
}

// WALFull reports whether admission refused a record for lack of WAL space since the last reclaim
// that freed space. The automatic reclaim treats it as reaching any threshold.
func (i *Ingestor) WALFull() bool { i.mu.Lock(); defer i.mu.Unlock(); return i.walFull }

func reclaimHeadroom(walCap int64) int64 {
	h := walCap / 32
	if h < 256 {
		h = 256
	}
	if h > 4096 {
		h = 4096
	}
	return h
}

func (i *Ingestor) WALBytes() int64 { i.mu.Lock(); defer i.mu.Unlock(); return i.walBytes }
func recordIdentity(key string) (archive.Record, bool) {
	var v []string
	if json.Unmarshal([]byte(key), &v) != nil || len(v) != 4 {
		return archive.Record{}, false
	}
	return archive.Record{Project: v[0], SourceInstance: v[1], SessionID: v[2], MessageID: v[3]}, true
}

// MaintenanceBytes includes current journal and maintenance/checkpoint metadata.
func (i *Ingestor) MaintenanceBytes() (int64, error) {
	i.mu.Lock()
	defer i.mu.Unlock()
	return wal.ManagedBytes(i.dir)
}

func reclaimedMarkerStaging(walDir string) string { return filepath.Clean(walDir) + ".reclaimed.tmp" }

// publishReclaimedMarker writes the marker beside the WAL directory, then renames it in.
func publishReclaimedMarker(walDir string) error {
	tmp := reclaimedMarkerStaging(walDir)
	if err := writeSynced(tmp, []byte("v1\n")); err != nil {
		return err
	}
	if err := os.Rename(tmp, filepath.Join(walDir, "reclaimed")); err != nil {
		os.Remove(tmp)
		return err
	}
	if err := syncDir(walDir); err != nil {
		return err
	}
	return syncDir(filepath.Dir(filepath.Clean(walDir)))
}
