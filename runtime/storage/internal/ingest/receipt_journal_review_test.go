package ingest

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/wal"
	"encoding/binary"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Tests for the T43 S7 review round 1 findings on the receipt journal.

// journalWithTwoEntries reclaims two records in two passes, so the journal holds two committed frames.
func journalWithTwoEntries(t *testing.T) (string, *archive.MemStore, *config.Accountant, config.Usage) {
	t.Helper()
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "a"})
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "b"})
	i.Close()
	return d, s, cfg, u
}

// Finding 1: damage inside the committed prefix refuses open, even in the final frame or a length field;
// it is never mistaken for a torn tail and truncated away.
func TestJournalCommittedDamageRefusesOpen(t *testing.T) {
	for name, damage := range map[string]func([]byte) []byte{
		"final frame checksum": func(raw []byte) []byte { raw[len(raw)-1] ^= 0xff; return raw },
		"interior length": func(raw []byte) []byte {
			off := len(journalMagic)
			n := binary.BigEndian.Uint32(raw[off:])
			off += 4 + int(n) + 32                                  // the frame after the header
			binary.BigEndian.PutUint32(raw[off:], uint32(len(raw))) // claims to run past the end
			return raw
		},
		"truncated committed bytes": func(raw []byte) []byte { return raw[:len(raw)-10] },
	} {
		t.Run(name, func(t *testing.T) {
			d, s, cfg, _ := journalWithTwoEntries(t)
			raw, e := os.ReadFile(journalPathFor(d))
			if e != nil {
				t.Fatal(e)
			}
			if e = os.WriteFile(journalPathFor(d), damage(raw), 0600); e != nil {
				t.Fatal(e)
			}
			if _, e = Open(d, cfg, s); e == nil || !strings.Contains(e.Error(), "receipt journal") {
				t.Fatal("committed damage must refuse open", e)
			}
			if after, _ := os.ReadFile(journalPathFor(d)); len(after) == 0 {
				t.Fatal("refused open must not rewrite the journal")
			}
		})
	}
}

// Finding 1: bytes past the commit boundary were never relied on and are discarded.
func TestJournalUncommittedTailIsDiscarded(t *testing.T) {
	d, s, cfg, _ := journalWithTwoEntries(t)
	before, _ := os.ReadFile(journalPathFor(d))
	f, e := os.OpenFile(journalPathFor(d), os.O_WRONLY|os.O_APPEND, 0600)
	if e != nil {
		t.Fatal(e)
	}
	fr, _ := journalFrame(journalEntry{Kind: "reclaimed", Project: "p", SessionID: "s", MessageID: "uncommitted", PayloadSHA256: strings.Repeat("0", 64)})
	f.Write(fr) // a complete, intact frame that was appended but never committed
	f.Close()
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	if after, _ := os.ReadFile(journalPathFor(d)); len(after) != len(before) {
		t.Fatal("uncommitted tail kept", len(after), len(before))
	}
	if _, ok := i.journal.get(archive.IdentityKey(archive.Record{Project: "p", SessionID: "s", MessageID: "uncommitted"})); ok {
		t.Fatal("uncommitted entry loaded")
	}
}

// Finding 1: an interrupted erase is completed or discarded on open, never half-applied.
func TestJournalInterruptedEraseRecovers(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "a"}, archive.Record{Project: "q", SessionID: "s", MessageID: "b"})
	i.Close()
	oldJournal, _ := os.ReadFile(journalPathFor(d))
	oldCommit, _ := os.ReadFile(commitPathFor(d))
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	if e = i.PruneJournal("p"); e != nil {
		t.Fatal(e)
	}
	i.Close()
	newJournal, _ := os.ReadFile(journalPathFor(d))
	newCommit, _ := os.ReadFile(commitPathFor(d))
	pAbsent := func(i *Ingestor) bool {
		_, ok := i.journal.get(archive.IdentityKey(archive.Record{Project: "p", SessionID: "s", MessageID: "a"}))
		return !ok
	}
	for name, c := range map[string]struct {
		journal, commit, next, staged []byte
		pruned                        bool
	}{
		// Round 3, finding 2: the staged rewrite is left beside the old journal and must be discarded.
		"crash before the journal rename": {oldJournal, oldCommit, newCommit, newJournal, false},
		"crash before the commit rename":  {newJournal, oldCommit, newCommit, nil, true},
	} {
		t.Run(name, func(t *testing.T) {
			os.WriteFile(journalPathFor(d), c.journal, 0600)
			os.WriteFile(commitPathFor(d), c.commit, 0600)
			os.WriteFile(commitPathFor(d)+".next", c.next, 0600)
			if c.staged != nil {
				os.WriteFile(journalPathFor(d)+".tmp", c.staged, 0600)
			}
			defer func() {
				if _, e := os.Stat(journalPathFor(d) + ".tmp"); !os.IsNotExist(e) {
					t.Fatal("abandoned staging copy left behind", e)
				}
			}()
			i, e := Open(d, cfg, s)
			if e != nil {
				t.Fatal(e)
			}
			defer i.Close()
			if pAbsent(i) != c.pruned {
				t.Fatal("erase state after recovery", pAbsent(i))
			}
			if _, e := os.Stat(commitPathFor(d) + ".next"); !os.IsNotExist(e) {
				t.Fatal("pending commit left behind", e)
			}
		})
	}
}

// Finding 3: after an archive-only write (backup restore), a journal miss is not proof of absence.
func TestArchiveOnlyWriteStopsAbsenceInference(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "a"})
	i.Close()
	if e = MarkArchiveOnlyWrites(d); e != nil {
		t.Fatal(e)
	}
	restored := archive.Record{Project: "p", SessionID: "s", MessageID: "restored", Text: "from backup"}
	if e = s.Put(restored); e != nil {
		t.Fatal(e)
	}
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	s.SetAvailable(false)
	c := restored
	c.Text = "conflicting replay"
	if _, e = i.Accept(archive.IdentityKey(c), c, u); e == nil {
		t.Fatal("a journal miss was taken as archive absence after a restore")
	}
	if _, e = i.RecordState(archive.IdentityKey(restored), "p"); e == nil {
		t.Fatal("receipt guessed during outage after a restore")
	}
	// Positive journal evidence still answers.
	if rc, e := i.Accept(archive.IdentityKey(archive.Record{Project: "p", SessionID: "s", MessageID: "a"}), archive.Record{Project: "p", SessionID: "s", MessageID: "a"}, u); e != nil || !rc.Duplicate {
		t.Fatal(rc, e)
	}
}

// Finding 4: the journal bytes a reclaim writes are inside its budget reservation, made before the write.
func TestReclaimReservationCoversJournalGrowth(t *testing.T) {
	root := t.TempDir()
	d := filepath.Join(root, "wal")
	cfg := config.Default()
	cfg.FreeHeadroom = 0
	s := archive.NewMemStore()
	i, e := Open(d, config.NewAccountant(cfg), s)
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	fail := false
	sample := func() (budget.Sample, error) {
		if fail {
			return budget.Sample{}, errors.New("synthetic measurement failure")
		}
		return budget.LocalSample(root, cfg.LiveCapBytes)
	}
	l, e := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: cfg.LiveCapBytes}, sample)
	if e != nil {
		t.Fatal(e)
	}
	defer l.Close()
	if e = i.SetBudget(l); e != nil {
		t.Fatal(e)
	}
	u := config.Usage{FreeBytes: 1 << 40}
	for n := 0; n < 20; n++ {
		r := archive.Record{Project: "p", SessionID: "s", MessageID: string(rune('a' + n)), Text: strings.Repeat("x", 64)}
		if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
			t.Fatal(e)
		}
	}
	if _, e = i.Drain(); e != nil {
		t.Fatal(e)
	}
	// Keep the maintenance reservation pending after the writes, to read what it reserved: once the
	// journal exists the reservation was already taken, so the measurement for Finish fails.
	journalBefore := int64(0) // no journal before the first reclaim
	l.SetSampler(func() (budget.Sample, error) {
		if _, err := os.Stat(commitPathFor(d)); err == nil {
			fail = true
		}
		return sample()
	})
	if _, e = i.ReclaimWithUsage(nil, u); e == nil {
		t.Fatal("expected the synthetic Finish failure")
	}
	p := l.Snapshot().Pending
	if len(p) != 1 || p[0].Evidence.Kind != "maintenance" {
		t.Fatal("pending", p)
	}
	jst, e := os.Stat(journalPathFor(d))
	if e != nil {
		t.Fatal(e)
	}
	cst, _ := os.Stat(commitPathFor(d))
	if grown := jst.Size() + cst.Size() - journalBefore; p[0].Bytes < grown {
		t.Fatalf("reservation %d bytes does not cover journal growth %d", p[0].Bytes, grown)
	}
}

// Finding 5: a project purge never lowers the lifetime counter, including after restart and a retry.
func TestPurgeKeepsLifetimeTraffic(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "a"}, archive.Record{Project: "q", SessionID: "s", MessageID: "b"})
	for _, r := range []archive.Record{{Project: "p", SessionID: "s", MessageID: "live"}, {Project: "q", SessionID: "s", MessageID: "live"}} {
		if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
			t.Fatal(e)
		}
	}
	before, e := i.Progress()
	if e != nil || before.LifetimeRecords != 4 {
		t.Fatal(before, e)
	}
	check := func(step string) {
		t.Helper()
		p, e := i.Progress()
		if e != nil || p.LifetimeRecords != before.LifetimeRecords || p.LifetimeBytes != before.LifetimeBytes {
			t.Fatalf("%s: %+v %v (want %d records, %d bytes)", step, p, e, before.LifetimeRecords, before.LifetimeBytes)
		}
	}
	if e = i.PruneJournal("p"); e != nil {
		t.Fatal(e)
	}
	check("after the journal erase, before the WAL compaction")
	if e = i.PruneJournal("p"); e != nil { // a retry after a failed compaction
		t.Fatal(e)
	}
	check("after a retried erase")
	if _, e = i.CompactWithUsage(func(r archive.Record) bool { return r.Project != "p" }, u); e != nil {
		t.Fatal(e)
	}
	check("after the WAL compaction")
	i.Close()
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	check("after restart")
}

// Round 2, finding 8: a retried reclaim pass whose journal append was already committed adds nothing
// to the journal and needs no new growth.
func TestJournalAppendSkipsCommittedEntries(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "a"})
	var again []journalEntry
	for _, k := range i.journal.order {
		again = append(again, i.journal.entries[k])
	}
	before, _ := os.ReadFile(journalPathFor(d))
	if g, e := i.journal.appendGrowth(i.journal.uncommitted(again)); e != nil || g != 0 {
		t.Fatal("growth for already committed entries", g, e)
	}
	if e = i.journal.append(i.journal.uncommitted(again)); e != nil {
		t.Fatal(e)
	}
	if after, _ := os.ReadFile(journalPathFor(d)); len(after) != len(before) {
		t.Fatal("committed entries appended twice", len(before), len(after))
	}
}

// Round 2, finding 7: a prune interrupted after its reservation (here: the measurement for Finish fails)
// leaves a "journal" intent that a retry, or the next start, finishes instead of stranding the ledger.
func TestInterruptedPruneReleasesItsLedgerIntent(t *testing.T) {
	for _, recovery := range []string{"retry", "restart"} {
		t.Run(recovery, func(t *testing.T) {
			root := t.TempDir()
			d := filepath.Join(root, "wal")
			cfg := config.Default()
			cfg.FreeHeadroom = 0
			s := archive.NewMemStore()
			i, e := Open(d, config.NewAccountant(cfg), s)
			if e != nil {
				t.Fatal(e)
			}
			fail := false
			sample := func() (budget.Sample, error) {
				if fail {
					return budget.Sample{}, errors.New("synthetic measurement failure")
				}
				return budget.LocalSample(root, cfg.LiveCapBytes)
			}
			l, e := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: cfg.LiveCapBytes}, sample)
			if e != nil {
				t.Fatal(e)
			}
			if e = i.SetBudget(l); e != nil {
				t.Fatal(e)
			}
			u := config.Usage{FreeBytes: 1 << 40}
			acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "a"}, archive.Record{Project: "q", SessionID: "s", MessageID: "b"})
			// The prune's Reserve measures once; the Finish after the rewrite then fails.
			reserveSeen := false
			l.SetSampler(func() (budget.Sample, error) {
				if reserveSeen {
					return budget.Sample{}, errors.New("synthetic measurement failure")
				}
				reserveSeen = true
				return sample()
			})
			if e = i.PruneJournal("p"); e == nil {
				t.Fatal("expected the synthetic Finish failure")
			}
			if p := l.Snapshot().Pending; len(p) != 1 || p[0].Evidence.Kind != "journal" {
				t.Fatal("pending", p)
			}
			l.SetSampler(sample)
			if recovery == "retry" {
				if e = i.PruneJournal("p"); e != nil {
					t.Fatal("retry", e)
				}
			} else {
				// A real restart: both the intake and the ledger are closed and reopened from disk.
				i.Close()
				l.Close()
				if l, e = budget.Open(filepath.Join(root, "budget.bin"), sample); e != nil {
					t.Fatal(e)
				}
				if i, e = Open(d, config.NewAccountant(cfg), s); e != nil {
					t.Fatal(e)
				}
				if p := l.Snapshot().Pending; len(p) != 1 || p[0].Evidence.Kind != "journal" {
					t.Fatal("intent not durable across the restart", p)
				}
				if e = i.SetBudget(l); e != nil {
					t.Fatal("restart", e)
				}
			}
			defer i.Close()
			defer l.Close()
			if p := l.Snapshot().Pending; len(p) != 0 {
				t.Fatal("journal intent stranded", p)
			}
		})
	}
}

// Round 3, finding 2: a staging copy left by a journal creation that never committed (no journal yet)
// is discarded on open as well.
func TestJournalStagingDiscardedWithoutJournal(t *testing.T) {
	d, s, cfg, _ := journalFixture(t)
	if err := os.MkdirAll(filepath.Dir(journalPathFor(d)), 0700); err != nil {
		t.Fatal(err)
	}
	os.WriteFile(journalPathFor(d)+".tmp", []byte("staged"), 0600)
	os.WriteFile(commitPathFor(d)+".tmp", []byte("staged"), 0600)
	// Round 4, finding 2: a first prune's pending commit for a journal that never appeared.
	os.WriteFile(commitPathFor(d)+".next", []byte(`{"length":7,"sha256":"0000000000000000000000000000000000000000000000000000000000000000"}`), 0600)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	for _, p := range []string{journalPathFor(d) + ".tmp", commitPathFor(d) + ".tmp", commitPathFor(d) + ".next"} {
		if _, e := os.Stat(p); !os.IsNotExist(e) {
			t.Fatal("staging left", p, e)
		}
	}
}

// Round 3, finding 3: a measurement failure at Finish after a successful WAL flip leaves the
// maintenance intent pending. The running intake reconciles it on the next reclaim pass (which has
// nothing left to select) or the next capture, instead of refusing every later reservation.
func TestMaintenanceIntentAfterFlipIsReconciled(t *testing.T) {
	for _, next := range []string{"reclaim", "capture", "drain", "broken-journal"} {
		t.Run(next, func(t *testing.T) {
			root := t.TempDir()
			d := filepath.Join(root, "wal")
			cfg := config.Default()
			cfg.FreeHeadroom = 0
			s := archive.NewMemStore()
			i, e := Open(d, config.NewAccountant(cfg), s)
			if e != nil {
				t.Fatal(e)
			}
			defer i.Close()
			sample := func() (budget.Sample, error) { return budget.LocalSample(root, cfg.LiveCapBytes) }
			l, e := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: cfg.LiveCapBytes}, sample)
			if e != nil {
				t.Fatal(e)
			}
			defer l.Close()
			if e = i.SetBudget(l); e != nil {
				t.Fatal(e)
			}
			u := config.Usage{FreeBytes: 1 << 40}
			for _, id := range []string{"a", "b"} {
				r := archive.Record{Project: "p", SessionID: "s", MessageID: id}
				if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
					t.Fatal(e)
				}
			}
			if _, e = i.Drain(); e != nil {
				t.Fatal(e)
			}
			// Round 4, finding 3: a record accepted but not drained before the reclaim stays in the WAL;
			// the next drain must not be blocked by the stranded intent.
			late := archive.Record{Project: "p", SessionID: "s", MessageID: "late"}
			if next == "drain" {
				if _, e = i.Accept(archive.IdentityKey(late), late, u); e != nil {
					t.Fatal(e)
				}
			}
			// After the pass has journalled its receipts the compaction resumes the intent (one
			// measurement); the next one, the Finish after the flip, fails.
			after := 0
			l.SetSampler(func() (budget.Sample, error) {
				if st, err := os.Stat(journalPathFor(d)); err == nil && st.Size() > 200 {
					if after++; after > 1 {
						return budget.Sample{}, errors.New("synthetic measurement failure")
					}
				}
				return sample()
			})
			if _, e = i.Reclaim(); e == nil {
				t.Fatal("expected the synthetic Finish failure")
			}
			if n, _ := i.AcceptedCount(); (next == "drain") != (n == 1) || n > 1 {
				t.Fatal("fixture: the flip did not happen", n, e)
			}
			if p := l.Snapshot().Pending; len(p) != 1 || p[0].Evidence.Kind != "maintenance" {
				t.Fatal("fixture: pending", p)
			}
			l.SetSampler(sample)
			if next == "broken-journal" {
				// Round 4, finding 4: while the journal is broken (an append whose outcome is
				// unresolved) the intent is held until a reopen settles the journal.
				i.journal.broken = errJournal("synthetic unresolved append")
				if e = i.ReconcileMaintenance(); e == nil {
					t.Fatal("intent released while the journal is broken")
				}
				if p := l.Snapshot().Pending; len(p) != 1 {
					t.Fatal("intent released while the journal is broken", p)
				}
				return
			}
			if next == "drain" {
				if n, e := i.Drain(); e != nil || n != 1 {
					t.Fatal("drain blocked behind the stranded intent", n, e)
				}
			} else if next == "reclaim" {
				if _, e = i.Reclaim(); e != nil {
					t.Fatal(e)
				}
			} else {
				r := archive.Record{Project: "p", SessionID: "s", MessageID: "c"}
				if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
					t.Fatal("capture refused behind the stranded intent", e)
				}
			}
			if p := l.Snapshot().Pending; len(p) != 0 && !(next == "capture" && p[0].Evidence.Kind == "ingest") {
				t.Fatal("maintenance intent stranded", p)
			}
		})
	}
}

// Round 3, finding 1: reclaim clamps the watermark down before the WAL flip. A crash in between leaves
// the old WAL whose frames above the clamped watermark were all reclaimed, so they are in the receipt
// journal with their sequence and payload hash. Open restores the watermark over them, so the drain
// (and metadata intake) is not held behind records that are already committed.
func TestWatermarkRepairedAfterCrashBeforeFlip(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	recs := []archive.Record{{Project: "p", SessionID: "s", MessageID: "a"}, {Project: "p", SessionID: "s", MessageID: "b"}}
	for _, r := range recs {
		if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
			t.Fatal(e)
		}
	}
	if _, e = i.Drain(); e != nil {
		t.Fatal(e)
	}
	committed := i.committed
	i.Close()
	before := copyDir(t, d)
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	if res, e := i.Reclaim(); e != nil || res.Dropped != 2 {
		t.Fatal(res, e)
	}
	i.Close()
	// The crash state: the old WAL generation, the clamped watermark, the committed journal and marker.
	restoreDir(t, d, before)
	if e = writeWatermark(filepath.Join(d, "committed.seq"), 0); e != nil {
		t.Fatal(e)
	}
	if e = publishReclaimedMarker(d); e != nil {
		t.Fatal(e)
	}
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	if i.committed != committed {
		t.Fatal("watermark not restored from the journal", i.committed, committed)
	}
	// Not proven by the journal: a frame above the watermark that was never reclaimed stays undrained.
	r := archive.Record{Project: "p", SessionID: "s", MessageID: "c"}
	if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
		t.Fatal(e)
	}
	if n, e := i.Drain(); e != nil || n != 1 {
		t.Fatal("drain after repair", n, e)
	}
}

func copyDir(t *testing.T, dir string) map[string][]byte {
	t.Helper()
	out := map[string][]byte{}
	filepath.WalkDir(dir, func(p string, de os.DirEntry, err error) error {
		if err != nil {
			t.Fatal(err)
		}
		if de.Type().IsRegular() {
			b, err := os.ReadFile(p)
			if err != nil {
				t.Fatal(err)
			}
			out[p] = b
		}
		return nil
	})
	return out
}

func restoreDir(t *testing.T, dir string, files map[string][]byte) {
	t.Helper()
	if err := os.RemoveAll(dir); err != nil {
		t.Fatal(err)
	}
	for p, b := range files {
		if err := os.MkdirAll(filepath.Dir(p), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, b, 0600); err != nil {
			t.Fatal(err)
		}
	}
}

// Round 4, finding 1: a compaction that fails with the old generation intact repairs the watermark
// before the identity index is rebuilt, so already archived records are not charged again as pending
// projection debt.
func TestFailedFlipLeavesNoFalseProjectionDebt(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	r := archive.Record{Project: "p", SessionID: "s", MessageID: "big", Text: strings.Repeat("x", 4<<10)}
	if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
		t.Fatal(e)
	}
	if _, e = i.Drain(); e != nil {
		t.Fatal(e)
	}
	committed := i.committed
	orig := compactWAL
	compactWAL = func(dir string, keep func(string, []byte) bool, b wal.MaintenanceBudget) (wal.CompactResult, error) {
		return wal.CompactResult{}, errors.New("synthetic compaction failure")
	}
	defer func() { compactWAL = orig }()
	if _, e = i.Reclaim(); e == nil {
		t.Fatal("expected the synthetic compaction failure")
	}
	if i.committed != committed {
		t.Fatal("watermark not repaired", i.committed, committed)
	}
	if i.pendingArchiveBytes != 0 || len(i.pendingArchive) != 0 {
		t.Fatal("false projection debt after the failed flip", i.pendingArchiveBytes, len(i.pendingArchive))
	}
}

// Round 4, finding 5: the size check runs before capture stamps the consent epoch, so it must already
// count the largest epoch. At the boundary where the unstamped receipt fits exactly, the record is
// refused up front instead of failing after a durable reservation.
func TestReceiptFitsCountsTheStampedConsentEpoch(t *testing.T) {
	fits := func(id string, epoch int64) bool {
		r := reclaimedEntry(archive.Record{Project: "p", SessionID: "s", MessageID: id, ConsentEpoch: epoch}, ^uint64(0), 1<<62,
			func() *time.Time { w := time.Date(9999, 12, 31, 23, 59, 59, 999999999, time.UTC); return &w }())
		_, err := journalFrame(r)
		return err == nil
	}
	n := journalMaxFrame - 400
	for fits(strings.Repeat("m", n+1), 0) {
		n++
	}
	id := strings.Repeat("m", n) // the largest id whose unstamped receipt fits
	if fits(id, 1<<40) {
		t.Skip("fixture: stamping does not grow the frame at this boundary")
	}
	if err := ReceiptFits(archive.Record{Project: "p", SessionID: "s", MessageID: id}, nil); err == nil {
		t.Fatal("an unstamped record passed whose stamped receipt does not fit")
	}
}

// Round 5, finding 1: after a restart the journal directory is synced before the commit is relied on.
// If that sync fails, Open fails and nothing (no reconciliation, no reclaim) relies on the commit.
func TestJournalOpenRequiresDurableDirectory(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "a"})
	i.Close()
	orig := syncDir
	syncDir = func(string) error { return errors.New("synthetic directory sync failure") }
	_, e = Open(d, cfg, s)
	syncDir = orig
	if e == nil {
		t.Fatal("journal opened without a durable directory")
	}
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	i.Close()
}

// Round 5, finding 1: a failed first journal creation leaves the journal broken, so the reclaim's
// maintenance intent is held until a reopen.
func TestFailedJournalCreationHoldsTheIntent(t *testing.T) {
	root := t.TempDir()
	d := filepath.Join(root, "wal")
	cfg := config.Default()
	cfg.FreeHeadroom = 0
	i, e := Open(d, config.NewAccountant(cfg), archive.NewMemStore())
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	l, e := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: cfg.LiveCapBytes}, func() (budget.Sample, error) { return budget.LocalSample(root, cfg.LiveCapBytes) })
	if e != nil {
		t.Fatal(e)
	}
	defer l.Close()
	if e = i.SetBudget(l); e != nil {
		t.Fatal(e)
	}
	u := config.Usage{FreeBytes: 1 << 40}
	r := archive.Record{Project: "p", SessionID: "s", MessageID: "a"}
	if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
		t.Fatal(e)
	}
	if _, e = i.Drain(); e != nil {
		t.Fatal(e)
	}
	orig := syncDir
	syncDir = func(string) error { return errors.New("synthetic directory sync failure") }
	_, e = i.Reclaim()
	syncDir = orig
	if e == nil {
		t.Fatal("expected the synthetic creation failure")
	}
	if p := l.Snapshot().Pending; len(p) != 1 || p[0].Evidence.Kind != "maintenance" {
		t.Fatal("fixture: pending", p)
	}
	if e = i.ReconcileMaintenance(); e == nil || len(l.Snapshot().Pending) != 1 {
		t.Fatal("intent released after a failed journal creation", e, l.Snapshot().Pending)
	}
}

// T44 S1 (review round 2, finding 3): before the intake has ever reclaimed, the archive-only witness
// still makes a restored identity authoritative: a conflicting replay is a conflict with the archive
// up and is refused with it down.
func TestArchiveOnlyWitnessBeforeFirstReclaim(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	if e := MarkArchiveOnlyWrites(d); e != nil {
		t.Fatal(e)
	}
	restored := archive.Record{Project: "p", SessionID: "s", MessageID: "restored", Text: "from backup"}
	if e := s.Put(restored); e != nil {
		t.Fatal(e)
	}
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	c := restored
	c.Text = "conflicting replay"
	if _, e = i.Accept(archive.IdentityKey(c), c, u); !errors.Is(e, wal.ErrKeyConflict) {
		t.Fatal("conflicting replay of a restored identity not refused as a conflict:", e)
	}
	if rc, e := i.Accept(archive.IdentityKey(restored), restored, u); e != nil || !rc.Duplicate {
		t.Fatal("identical replay of a restored identity:", rc, e)
	}
	s.SetAvailable(false)
	if _, e = i.Accept(archive.IdentityKey(c), c, u); e == nil {
		t.Fatal("a restored identity was accepted while the archive was down")
	}
	fresh := archive.Record{Project: "p", SessionID: "s", MessageID: "new"}
	if _, e = i.Accept(archive.IdentityKey(fresh), fresh, u); e == nil {
		t.Fatal("an unknown identity was accepted without the archive after a restore")
	}
}

// T44 S5 (review round 2, finding 4): a restore from an older backup retires the journal entries of
// restored projects that the backup does not hold (records lost with the database), keeps the ones
// it restores unchanged, leaves other projects alone, and never lowers lifetime traffic: neither at
// once nor after the retired identity is accepted again with a smaller payload and reclaimed.
func TestRetireForRestoreKeepsLifetimeTraffic(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	backed := archive.Record{Project: "p", SessionID: "s", MessageID: "backed", Text: "in the backup"}
	lost := archive.Record{Project: "p", SessionID: "s", MessageID: "lost", Text: strings.Repeat("after the backup ", 64)}
	other := archive.Record{Project: "q", SessionID: "s", MessageID: "other", Text: "other project"}
	acceptDrainReclaim(t, i, u, backed, lost, other)
	before, e := i.Progress()
	if e != nil {
		t.Fatal(e)
	}
	i.Close()
	// The database is lost and the backup (holding only backed) restored.
	s.Purge("p", "")
	if e = MarkArchiveOnlyWrites(d); e != nil {
		t.Fatal(e)
	}
	k, sum := ReceiptDigest(backed)
	if ids, e := JournalIdentities(d, map[string]bool{"p": true}); e != nil || len(ids) != 2 || !ids[k] || !ids[archive.IdentityKey(lost)] {
		t.Fatal("journal identities of p", ids, e)
	}
	n, e := RetireForRestore(d, map[string]bool{"p": true}, map[string]string{k: sum})
	if e != nil || n != 1 {
		t.Fatal("retired", n, e)
	}
	if n, e = RetireForRestore(d, map[string]bool{"p": true}, map[string]string{k: sum}); e != nil || n != 0 {
		t.Fatal("a repeated reconciliation changed the journal", n, e)
	}
	if e = s.Put(backed); e != nil {
		t.Fatal(e)
	}
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	check := func(step string) {
		t.Helper()
		p, e := i.Progress()
		if e != nil || p.LifetimeRecords < before.LifetimeRecords || p.LifetimeBytes < before.LifetimeBytes {
			t.Fatalf("%s: %+v %v (at least %d records, %d bytes)", step, p, e, before.LifetimeRecords, before.LifetimeBytes)
		}
	}
	check("after the reconciliation")
	// With the archive down, the retired identity is no longer reported committed.
	s.SetAvailable(false)
	if _, e = i.Accept(archive.IdentityKey(lost), lost, u); e == nil {
		t.Fatal("a retired journal entry still deduplicated during an outage")
	}
	if rc, e := i.Accept(archive.IdentityKey(other), other, u); e != nil || !rc.Duplicate {
		t.Fatal("another project's entry was retired", rc, e)
	}
	s.SetAvailable(true)
	smaller := lost
	smaller.Text = "small"
	acceptDrainReclaim(t, i, u, smaller)
	check("after the lost identity is accepted again, smaller, and reclaimed")
}

// T44 review round 2: an interrupted rewrite's staging copy is removed before a retry is admitted.
func TestRestoreJournalBytesCountsLeftoversWithoutRemoving(t *testing.T) {
	// T44 review round 3: nothing is removed before admission, and what an interrupted attempt left
	// (journal staging, pending commit, the marker) comes off the allowance instead of being charged twice.
	d := filepath.Join(t.TempDir(), "wal")
	write := func(path string, n int) {
		if err := os.WriteFile(path, make([]byte, n), 0600); err != nil {
			t.Fatal(err)
		}
	}
	staged := journalPathFor(d) + ".tmp"
	write(staged, 100)
	write(archiveOnlyPathFor(d), 3)
	write(archiveOnlyPathFor(d)+".tmp", 3)
	growth, leftover, err := RestoreJournalBytes(d)
	if err != nil || growth != 0 || leftover != 6 {
		t.Fatal("without a journal only the marker is a leftover", growth, leftover, err)
	}
	write(journalPathFor(d), 1000)
	write(commitPathFor(d)+".next", 50)
	growth, leftover, err = RestoreJournalBytes(d)
	if err != nil || growth != 1000+2*journalCommitBytes || leftover != 156 {
		t.Fatal(growth, leftover, err)
	}
	if _, err := os.Stat(staged); err != nil {
		t.Fatal("staging removed before admission", err)
	}
}
