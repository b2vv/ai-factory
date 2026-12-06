package ingest

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"hash"
	"math"
	"os"
	"path/filepath"
	"sort"
	"time"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/wal"
)

// The receipt journal (T43) keeps the identity and lifecycle state of every record a reclaim drops
// from the WAL: identity tuple, provider, consent epoch, source event time, state, WAL seq, WAL cost and
// the SHA-256 of the record JSON. It never holds message text or payload bytes. Receipts and dedup
// consult it only when the archive lookup fails, so an archive outage does not block them after a
// reclaim.
//
// Layout: the magic, then frames of [4-byte big-endian length][JSON body][SHA-256 over magic, length
// and body]. The first frame is the header with the coverage: "complete" when the journal existed
// before any reclaim, "after_legacy_reclaim" when an earlier (alpha) reclaim dropped records it never
// saw. A "totals" frame carries traffic of erased (purged) projects so the lifetime counter never
// decreases.
//
// Commit boundary: a separate commit file holds the length and SHA-256 of the committed prefix. A
// reclaim appends and fsyncs its entries, then replaces the commit file, and only then compacts the
// WAL. On open, the committed prefix must match its hash exactly and parse cleanly, or open refuses;
// bytes past it were never relied on (their WAL frames still exist) and are discarded. Pruning
// writes the new journal and a pending "next" commit first, then renames both; open completes or
// discards an interrupted prune by matching the journal against both commits.
//
// The journal is created lazily by the first reclaim, inside that reclaim's budget reservation.

// The journal lives NEXT TO the WAL directory, not inside it: the WAL maintenance cap measures every
// file in the WAL directory (wal.ManagedBytes), and an append-only journal there would eventually
// block reclaim itself. Beside the WAL it is still charged to the storage budget (owner answer C).
func journalPathFor(walDir string) string { return filepath.Clean(walDir) + ".receipts" }
func commitPathFor(walDir string) string  { return journalPathFor(walDir) + ".commit" }

// archiveOnlyPathFor marks that some archive writes bypassed the intake (backup restore). After
// it, a journal miss no longer proves archive absence.
func archiveOnlyPathFor(walDir string) string { return filepath.Clean(walDir) + ".archive-only" }

const (
	journalMaxFrame    = 1 << 20
	coverageComplete   = "complete"
	coverageAfterAlpha = "after_legacy_reclaim"
	// journalCommitBytes bounds one commit file (and its temporary copy) for reservations.
	journalCommitBytes = 512
)

var journalMagic = []byte("AIFRJ2\n")

type journalEntry struct {
	Kind            string   `json:"kind"`
	Coverage        string   `json:"coverage,omitempty"`
	Project         string   `json:"project,omitempty"`
	Provider        string   `json:"provider,omitempty"`
	SourceInstance  string   `json:"source_instance,omitempty"`
	SessionID       string   `json:"session_id,omitempty"`
	MessageID       string   `json:"message_id,omitempty"`
	ConsentEpoch    int64    `json:"consent_epoch,omitempty"`
	SourceEventTime string   `json:"source_event_time,omitempty"`
	State           string   `json:"state,omitempty"`
	Seq             uint64   `json:"seq,omitempty"`
	Bytes           int64    `json:"bytes,omitempty"`
	PayloadSHA256   string   `json:"payload_sha256,omitempty"`
	ErasedRecords   int64    `json:"erased_records,omitempty"`
	ErasedBytes     int64    `json:"erased_bytes,omitempty"`
	Pending         []string `json:"pending,omitempty"`
}

func (e journalEntry) identity() archive.Record {
	return archive.Record{Project: e.Project, Provider: e.Provider, SourceInstance: e.SourceInstance, SessionID: e.SessionID, MessageID: e.MessageID, ConsentEpoch: e.ConsentEpoch}
}

// eventTime is the source event time the journal recorded, if any.
func (e journalEntry) eventTime() (*time.Time, error) {
	if e.SourceEventTime == "" {
		return nil, nil
	}
	t, err := time.Parse(time.RFC3339Nano, e.SourceEventTime)
	if err != nil {
		return nil, errJournal("bad source event time")
	}
	return &t, nil
}

type journalCommit struct {
	Length int64  `json:"length"`
	SHA256 string `json:"sha256"`
}

type receiptJournal struct {
	path, commitPath, dir string
	exists                bool
	coverage              string
	archiveOnly           bool
	entries               map[string]journalEntry
	order                 []string
	erasedRecords         int64
	erasedBytes           int64
	pending               map[string]bool
	f                     *os.File
	h                     hash.Hash // running SHA-256 of the committed file
	size                  int64
	broken                error
}

func errJournal(format string, a ...any) error {
	return fmt.Errorf("ingest: receipt journal: "+format, a...)
}

func journalFrame(e journalEntry) ([]byte, error) {
	body, err := json.Marshal(e)
	if err != nil {
		return nil, err
	}
	if len(body) > journalMaxFrame {
		return nil, errJournal("frame too large")
	}
	var n [4]byte
	binary.BigEndian.PutUint32(n[:], uint32(len(body)))
	h := sha256.New()
	h.Write(journalMagic)
	h.Write(n[:])
	h.Write(body)
	return append(append(n[:], body...), h.Sum(nil)...), nil
}

// reclaimedEntry is the receipt a reclaim journals for r.
func reclaimedEntry(r archive.Record, seq uint64, cost int64, eventTime *time.Time) journalEntry {
	sum, _ := recordSHA256(r)
	e := journalEntry{Kind: "reclaimed", Project: r.Project, Provider: r.Provider,
		SourceInstance: r.SourceInstance, SessionID: r.SessionID, MessageID: r.MessageID, ConsentEpoch: r.ConsentEpoch,
		State: "archive_committed", Seq: seq, Bytes: cost, PayloadSHA256: sum}
	if eventTime != nil {
		e.SourceEventTime = eventTime.UTC().Format(time.RFC3339Nano)
	}
	return e
}

// ErrReceiptTooLarge refuses a record whose identity is too large for a receipt-journal frame: once
// accepted, reclaim could never journal it and every pass that selected it would fail.
var ErrReceiptTooLarge = errors.New("ingest: record identity too large for a receipt")

// ReceiptFits reports whether r's receipt, with the largest sequence, cost and event time it can
// get, fits one journal frame (T43 S7 round 3, finding 7). It is checked before durable acceptance.
func ReceiptFits(r archive.Record, eventTime *time.Time) error {
	worst := time.Date(9999, 12, 31, 23, 59, 59, 999999999, time.UTC)
	if eventTime == nil {
		eventTime = &worst
	}
	// Capture stamps the consent epoch after this check (T43 S7 round 4, finding 5): assume the
	// largest one, so a record that passes here still fits once stamped.
	r.ConsentEpoch = math.MaxInt64
	if _, err := journalFrame(reclaimedEntry(r, ^uint64(0), 1<<62, eventTime)); err != nil {
		return ErrReceiptTooLarge
	}
	return nil
}

func readCommit(path string) (*journalCommit, error) {
	raw, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var c journalCommit
	if err = json.Unmarshal(raw, &c); err != nil || c.Length < int64(len(journalMagic)) || len(c.SHA256) != 64 {
		return nil, errJournal("unreadable commit file %s", filepath.Base(path))
	}
	return &c, nil
}

func matches(raw []byte, c *journalCommit) bool {
	if c == nil || c.Length > int64(len(raw)) {
		return false
	}
	sum := sha256.Sum256(raw[:c.Length])
	return hex.EncodeToString(sum[:]) == c.SHA256
}

// openReceiptJournal opens the journal beside walDir. hasReclaimed tells a journal that does not
// exist yet whether an earlier reclaim already dropped records it cannot know.
func openReceiptJournal(walDir string, hasReclaimed bool) (*receiptJournal, error) {
	j := &receiptJournal{path: journalPathFor(walDir), commitPath: commitPathFor(walDir), entries: map[string]journalEntry{}, pending: map[string]bool{}}
	j.dir = filepath.Dir(j.path)
	if _, err := os.Stat(archiveOnlyPathFor(walDir)); err == nil {
		j.archiveOnly = true
	} else if !os.IsNotExist(err) {
		return nil, err
	}
	// T43 S7 round 3, finding 2: staging copies are never needed after a restart (an interrupted
	// rewrite resolves to the committed journal below) but they are charged to the budget, so an
	// abandoned one would make a retried prune ask for room it cannot get. Discard them durably.
	if err := discardStaging(j.dir, j.path+".tmp", j.commitPath+".tmp", j.commitPath+".next.tmp", reclaimedMarkerStaging(walDir)); err != nil {
		return nil, err
	}
	j.coverage = coverageComplete
	if hasReclaimed {
		j.coverage = coverageAfterAlpha
	}
	commit, err := readCommit(j.commitPath)
	if err != nil {
		return nil, err
	}
	next, err := readCommit(j.commitPath + ".next")
	if err != nil {
		return nil, err
	}
	raw, err := os.ReadFile(j.path)
	if os.IsNotExist(err) {
		if commit != nil {
			return nil, errJournal("journal missing but its commit file exists")
		}
		// A first prune stopped before its journal rename: its pending commit names a journal that
		// never appeared, so it is abandoned staging too (T43 S7 round 4, finding 2).
		if next != nil {
			if err = discardStaging(j.dir, j.commitPath+".next"); err != nil {
				return nil, err
			}
		}
		// An earlier open may have removed staging here without a durable directory sync; sync before
		// a reservation that depends on that removal is released (T43 S7 round 6, finding 2).
		if err = syncDir(j.dir); err != nil {
			return nil, err
		}
		return j, nil // created by the first reclaim
	}
	if err != nil {
		return nil, err
	}
	chosen := commit
	switch {
	case matches(raw, next):
		// A prune renamed the new journal but not its commit: finish it.
		if err = os.Rename(j.commitPath+".next", j.commitPath); err != nil {
			return nil, err
		}
		if err = syncDir(j.dir); err != nil {
			return nil, err
		}
		chosen = next
	case matches(raw, commit):
		if next != nil {
			if err = os.Remove(j.commitPath + ".next"); err != nil {
				return nil, err
			}
		}
	case commit == nil && next == nil:
		if hasReclaimed {
			return nil, errJournal("commit file missing after a reclaim")
		}
		// Never committed, so nothing relies on it: discard and recreate on the next reclaim.
		if err = os.Remove(j.path); err != nil {
			return nil, err
		}
		return j, syncDir(j.dir)
	default:
		return nil, errJournal("committed prefix damaged or truncated")
	}
	// T43 S7 round 5, finding 1: a commit rename (or a .next removal) whose directory sync failed is
	// visible after a process restart but not yet durable. Make the directory durable before anything
	// relies on this commit: a failure here fails the open, so a reservation that depends on it stays
	// held and no reclaim can drop a WAL frame the journal does not durably cover.
	if err = syncDir(j.dir); err != nil {
		return nil, err
	}
	if err = j.load(raw[:chosen.Length]); err != nil {
		return nil, err
	}
	if chosen.Length < int64(len(raw)) {
		if err = truncateSync(j.path, chosen.Length); err != nil {
			return nil, err
		}
	}
	if err = j.openAppend(raw[:chosen.Length]); err != nil {
		return nil, err
	}
	return j, nil
}

func (j *receiptJournal) openAppend(content []byte) error {
	f, err := os.OpenFile(j.path, os.O_WRONLY|os.O_APPEND, 0600)
	if err != nil {
		return err
	}
	j.f, j.exists, j.size = f, true, int64(len(content))
	j.h = sha256.New()
	j.h.Write(content)
	return nil
}

// load parses a committed prefix strictly: every frame complete and intact, ending exactly at its end.
func (j *receiptJournal) load(raw []byte) error {
	if !bytes.HasPrefix(raw, journalMagic) {
		return errJournal("bad magic")
	}
	off, first := len(journalMagic), true
	for off < len(raw) {
		if len(raw)-off < 4 {
			return errJournal("truncated frame at %d", off)
		}
		n := int(binary.BigEndian.Uint32(raw[off : off+4]))
		end := off + 4 + n + sha256.Size
		if n > journalMaxFrame || end > len(raw) {
			return errJournal("bad frame length at %d", off)
		}
		h := sha256.New()
		h.Write(journalMagic)
		h.Write(raw[off : off+4+n])
		if !bytes.Equal(h.Sum(nil), raw[off+4+n:end]) {
			return errJournal("checksum mismatch at %d", off)
		}
		var e journalEntry
		if err := json.Unmarshal(raw[off+4:off+4+n], &e); err != nil {
			return errJournal("undecodable frame at %d", off)
		}
		switch {
		case first && e.Kind == "header" && (e.Coverage == coverageComplete || e.Coverage == coverageAfterAlpha):
			j.coverage = e.Coverage
		case !first && e.Kind == "reclaimed":
			j.put(e)
		case !first && e.Kind == "totals":
			j.erasedRecords, j.erasedBytes = e.ErasedRecords, e.ErasedBytes
			j.pending = map[string]bool{}
			for _, p := range e.Pending {
				j.pending[p] = true
			}
		default:
			return errJournal("unexpected frame %q at %d", e.Kind, off)
		}
		first = false
		off = end
	}
	if first {
		return errJournal("missing header")
	}
	return nil
}

func (j *receiptJournal) put(e journalEntry) {
	k := archive.IdentityKey(e.identity())
	if _, ok := j.entries[k]; !ok {
		j.order = append(j.order, k)
	}
	j.entries[k] = e
}

func (j *receiptJournal) get(key string) (journalEntry, bool) {
	e, ok := j.entries[key]
	return e, ok
}

// complete reports whether a journal miss proves that the archive cannot hold the identity: every
// reclaim since the journal began is recorded and no archive write bypassed the intake.
func (j *receiptJournal) complete() bool { return j.coverage == coverageComplete && !j.archiveOnly }

func framesBytes(entries []journalEntry) (int64, error) {
	var n int64
	for _, e := range entries {
		fr, err := journalFrame(e)
		if err != nil {
			return 0, err
		}
		n += int64(len(fr))
	}
	return n, nil
}

// uncommitted drops the entries that the journal already holds byte for byte: a reclaim pass retried
// after its append committed but its compaction failed adds no frames and needs no growth again
// (T43 S7 round 2, finding 8). An entry that differs from the committed one is kept.
func (j *receiptJournal) uncommitted(entries []journalEntry) []journalEntry {
	var out []journalEntry
	for _, e := range entries {
		if old, ok := j.entries[archive.IdentityKey(e.identity())]; ok {
			a, errA := journalFrame(old)
			b, errB := journalFrame(e)
			if errA == nil && errB == nil && bytes.Equal(a, b) {
				continue
			}
		}
		out = append(out, e)
	}
	return out
}

// appendGrowth is the most a reclaim append of entries can add (journal creation included).
func (j *receiptJournal) appendGrowth(entries []journalEntry) (int64, error) {
	if len(entries) == 0 && j.exists {
		return 0, nil // append writes nothing, not even the commit file
	}
	n, err := framesBytes(entries)
	if err != nil {
		return 0, err
	}
	if !j.exists {
		header, err := journalFrame(journalEntry{Kind: "header", Coverage: j.coverage})
		if err != nil {
			return 0, err
		}
		// The new journal plus its temporary copy during creation.
		n += 2 * int64(len(journalMagic)+len(header))
	}
	return n + 2*journalCommitBytes, nil
}

// create writes an empty journal (header only) and commits it.
func (j *receiptJournal) create() error {
	if j.broken != nil {
		return j.broken
	}
	if j.exists {
		return nil
	}
	header, err := journalFrame(journalEntry{Kind: "header", Coverage: j.coverage})
	if err != nil {
		return err
	}
	content := append(append([]byte{}, journalMagic...), header...)
	// A failed creation leaves its outcome unresolved until a reopen settles it, like a failed
	// append: mark the journal broken so no reconciliation releases the reclaim intent before then
	// (T43 S7 round 5, finding 1).
	if err = replaceFile(j.path, j.dir, content); err != nil {
		j.broken = errJournal("create failed: %v", err)
		return j.broken
	}
	if err = j.writeCommit(j.commitPath, content); err != nil {
		j.broken = errJournal("create failed: %v", err)
		return j.broken
	}
	if err = j.openAppend(content); err != nil {
		j.broken = errJournal("create failed: %v", err)
		return j.broken
	}
	return nil
}

func (j *receiptJournal) writeCommit(path string, content []byte) error {
	sum := sha256.Sum256(content)
	raw, _ := json.Marshal(journalCommit{Length: int64(len(content)), SHA256: hex.EncodeToString(sum[:])})
	return replaceFile(path, j.dir, raw)
}

// append makes the entries durable and committed before it returns. After a failed write the journal
// refuses further appends; the uncommitted bytes are discarded on the next open.
func (j *receiptJournal) append(entries []journalEntry) error {
	if j.broken != nil {
		return j.broken
	}
	if len(entries) == 0 {
		return nil
	}
	if err := j.create(); err != nil {
		j.broken = errJournal("create failed: %v", err)
		return j.broken
	}
	var buf []byte
	for _, e := range entries {
		fr, err := journalFrame(e)
		if err != nil {
			return err
		}
		buf = append(buf, fr...)
	}
	if _, err := j.f.Write(buf); err != nil {
		j.broken = errJournal("append failed: %v", err)
		return j.broken
	}
	if err := j.f.Sync(); err != nil {
		j.broken = errJournal("sync failed: %v", err)
		return j.broken
	}
	j.h.Write(buf)
	j.size += int64(len(buf))
	sum := j.h.Sum(nil)
	raw, _ := json.Marshal(journalCommit{Length: j.size, SHA256: hex.EncodeToString(sum)})
	if err := replaceFile(j.commitPath, j.dir, raw); err != nil {
		j.broken = errJournal("commit failed: %v", err)
		return j.broken
	}
	for _, e := range entries {
		j.put(e)
	}
	return nil
}

// erase removes project's entries and moves their traffic, plus liveRecords/liveBytes still in the
// WAL for that project, into the erased totals; the project is marked pending so its remaining WAL
// frames are not counted twice before the WAL compaction removes them. A repeated erase of a pending
// project adds no WAL traffic again. reserve is called with the bytes the rewrite needs before any
// write. Nothing is written when nothing changes.
func (j *receiptJournal) erase(project string, liveRecords, liveBytes int64, reserve func(int64) error) error {
	if j.broken != nil {
		return j.broken
	}
	records, bytesTotal := j.erasedRecords, j.erasedBytes
	var keep []journalEntry
	removed := false
	for _, k := range j.order {
		e := j.entries[k]
		if e.Project == project {
			records++
			bytesTotal += e.Bytes
			removed = true
			continue
		}
		keep = append(keep, e)
	}
	wasPending := j.pending[project]
	if !wasPending {
		records += liveRecords
		bytesTotal += liveBytes
	}
	if !removed && (wasPending || liveRecords == 0) {
		return nil
	}
	pending := []string{}
	for p := range j.pending {
		pending = append(pending, p)
	}
	if !wasPending {
		pending = append(pending, project)
	}
	sort.Strings(pending)
	return j.rewrite(records, bytesTotal, pending, keep, reserve)
}

// rewrite replaces the journal with totals, pending projects and keep, crash-safely: the new journal
// and its pending commit are durable before either replaces the current pair. reserve is called with
// the bytes the rewrite needs before any write.
func (j *receiptJournal) rewrite(records, bytesTotal int64, pending []string, keep []journalEntry, reserve func(int64) error) error {
	frames := []journalEntry{{Kind: "header", Coverage: j.coverage}, {Kind: "totals", ErasedRecords: records, ErasedBytes: bytesTotal, Pending: pending}}
	content := append([]byte{}, journalMagic...)
	for _, e := range append(frames, keep...) {
		fr, err := journalFrame(e)
		if err != nil {
			return err
		}
		content = append(content, fr...)
	}
	if err := reserve(int64(len(content)) + 2*journalCommitBytes); err != nil {
		return err
	}
	if j.f != nil {
		j.f.Close()
	}
	// New journal and its pending commit are durable before either replaces the current pair.
	if err := writeSynced(j.path+".tmp", content); err != nil {
		j.broken = errJournal("rewrite failed: %v", err)
		return j.broken
	}
	if err := j.writeCommit(j.commitPath+".next", content); err != nil {
		j.broken = errJournal("rewrite failed: %v", err)
		return j.broken
	}
	if err := os.Rename(j.path+".tmp", j.path); err != nil {
		j.broken = errJournal("rewrite failed: %v", err)
		return j.broken
	}
	if err := syncDir(j.dir); err != nil {
		j.broken = errJournal("rewrite failed: %v", err)
		return j.broken
	}
	if err := os.Rename(j.commitPath+".next", j.commitPath); err != nil {
		j.broken = errJournal("rewrite failed: %v", err)
		return j.broken
	}
	if err := syncDir(j.dir); err != nil {
		j.broken = errJournal("rewrite failed: %v", err)
		return j.broken
	}
	j.entries, j.order = map[string]journalEntry{}, nil
	for _, e := range keep {
		j.put(e)
	}
	j.erasedRecords, j.erasedBytes = records, bytesTotal
	j.pending = map[string]bool{}
	for _, p := range pending {
		j.pending[p] = true
	}
	if err := j.openAppend(content); err != nil {
		j.broken = errJournal("reopen failed: %v", err)
		return j.broken
	}
	return nil
}

// retire drops the entries drop selects and moves their records and bytes into the erased totals, so
// lifetime traffic never decreases (T44 S5). Nothing is written when nothing is dropped.
func (j *receiptJournal) retire(drop func(journalEntry) bool, reserve func(int64) error) (int, error) {
	if j.broken != nil {
		return 0, j.broken
	}
	records, bytesTotal := j.erasedRecords, j.erasedBytes
	var keep []journalEntry
	for _, k := range j.order {
		e := j.entries[k]
		if drop(e) {
			records++
			bytesTotal += e.Bytes
			continue
		}
		keep = append(keep, e)
	}
	retired := len(j.order) - len(keep)
	if retired == 0 {
		return 0, nil
	}
	pending := []string{}
	for p := range j.pending {
		pending = append(pending, p)
	}
	sort.Strings(pending)
	return retired, j.rewrite(records, bytesTotal, pending, keep, reserve)
}

// ReceiptDigest is the identity key and payload digest a receipt-journal entry holds for r.
func ReceiptDigest(r archive.Record) (key, payload string) {
	sum, _ := recordSHA256(r)
	return archive.IdentityKey(r), sum
}

// RestoreJournalBytes returns what a restore's own receipt-journal and marker files need: growth, the
// rewrite bound (JournalRewriteBytes), and leftover, the bytes an earlier attempt already left on
// disk that this restore replaces rather than adds to: the staging copies and pending commit the next
// journal open discards or adopts, and the archive-only marker or its staging copy. The
// caller reserves growth less leftover. It measures and removes nothing, so it runs before admission;
// leftovers are counted once, as existing usage, and an exact retry at the cap still fits the plan
// the first attempt fitted (T44 review round 3, findings 3 and 7).
func RestoreJournalBytes(walDir string) (growth, leftover int64, err error) {
	growth, err = JournalRewriteBytes(walDir)
	if err != nil {
		return 0, 0, err
	}
	// The marker and its staging copy: MarkArchiveOnlyWrites replaces the copy, never adds a second.
	paths := []string{archiveOnlyPathFor(walDir), archiveOnlyPathFor(walDir) + ".tmp"}
	if growth > 0 { // the journal exists, so the restore opens it and staging is discarded then
		path, commit := journalPathFor(walDir), commitPathFor(walDir)
		paths = append(paths, path+".tmp", commit+".tmp", commit+".next", commit+".next.tmp", reclaimedMarkerStaging(walDir))
	}
	for _, p := range paths {
		st, err := os.Stat(p)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return 0, 0, err
		}
		leftover += st.Size()
	}
	return growth, leftover, nil
}

// JournalRewriteBytes bounds the extra bytes retiring entries can need: a staged copy no larger than
// the current journal and two commit files. Zero when there is no journal.
func JournalRewriteBytes(walDir string) (int64, error) {
	st, err := os.Stat(journalPathFor(walDir))
	if os.IsNotExist(err) {
		return 0, nil
	}
	if err != nil {
		return 0, err
	}
	return st.Size() + 2*journalCommitBytes, nil
}

// JournalIdentities returns the identity keys the receipt journal holds for projects (none without a
// journal). The restore keeps only these candidates in memory while it scans a snapshot (T44 review N6).
func JournalIdentities(walDir string, projects map[string]bool) (map[string]bool, error) {
	out := map[string]bool{}
	if _, err := os.Stat(journalPathFor(walDir)); os.IsNotExist(err) {
		return out, nil
	} else if err != nil {
		return nil, err
	}
	j, err := openReceiptJournal(walDir, true)
	if err != nil {
		return nil, err
	}
	defer j.close()
	for k, e := range j.entries {
		if projects[e.Project] {
			out[k] = true
		}
	}
	return out, nil
}

// RetireForRestore reconciles the receipt journal with a backup restore (T44 S5, review round 2,
// finding 4). Every entry of a restored project whose identity the restore does not write with the
// same payload describes a record lost with the database: it is retired and its traffic carried into
// the erased totals. keep maps identity key to payload digest (see ReceiptDigest). Call it offline,
// under the control lock and the restore intent (whose allowance covers JournalRewriteBytes), before
// the restore intent is released.
func RetireForRestore(walDir string, projects map[string]bool, keep map[string]string) (int, error) {
	if _, err := os.Stat(journalPathFor(walDir)); os.IsNotExist(err) {
		return 0, nil
	} else if err != nil {
		return 0, err
	}
	j, err := openReceiptJournal(walDir, true)
	if err != nil {
		return 0, err
	}
	defer j.close()
	return j.retire(func(e journalEntry) bool {
		if !projects[e.Project] {
			return false
		}
		return keep[archive.IdentityKey(e.identity())] != e.PayloadSHA256
	}, func(int64) error { return nil })
}

func discardStaging(dir string, paths ...string) error {
	removed := false
	for _, p := range paths {
		if err := os.Remove(p); err == nil {
			removed = true
		} else if !os.IsNotExist(err) {
			return err
		}
	}
	if removed {
		return syncDir(dir)
	}
	return nil
}

func writeSynced(path string, content []byte) error {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	_, err = f.Write(content)
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		os.Remove(path)
	}
	return err
}

// replaceFile writes content to a temporary file, fsyncs it, renames it over path and fsyncs dir.
func replaceFile(path, dir string, content []byte) error {
	tmp := path + ".tmp"
	if err := writeSynced(tmp, content); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		os.Remove(tmp)
		return err
	}
	return syncDir(dir)
}

func (j *receiptJournal) close() error {
	if j == nil || j.f == nil {
		return nil
	}
	return j.f.Close()
}

func truncateSync(path string, size int64) error {
	f, err := os.OpenFile(path, os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	defer f.Close()
	if err = f.Truncate(size); err != nil {
		return err
	}
	return f.Sync()
}

// syncDir fsyncs a directory; tests replace it to inject a directory-sync failure.
var syncDir = func(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}

func recordSHA256(r archive.Record) (string, [32]byte) {
	b, _ := json.Marshal(r)
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:]), sum
}

func journalSum(e journalEntry) ([32]byte, error) {
	var out [32]byte
	b, err := hex.DecodeString(e.PayloadSHA256)
	if err != nil || len(b) != len(out) {
		return out, errJournal("bad payload hash")
	}
	copy(out[:], b)
	return out, nil
}

// MarkArchiveOnlyWrites records, durably and before the first write, that a writer outside the
// intake (backup restore) is about to put records into the archive. From then on a receipt-journal
// miss is not proof of archive absence, so outage dedup and receipts fail closed for unknown
// identities instead of guessing. walDir is the intake WAL directory of the state being restored.
func MarkArchiveOnlyWrites(walDir string) error {
	path := archiveOnlyPathFor(walDir)
	if _, err := os.Stat(path); err == nil {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	return replaceFile(path, filepath.Dir(path), []byte("v1\n"))
}

// JournalRecord returns the gate fields (identity, provider, consent epoch) the journal holds for a
// reclaimed receipt of project, so a caller can apply the serve gate while the archive is down.
// It never returns message text.
func (i *Ingestor) JournalRecord(key, project string) (archive.Record, bool) {
	i.mu.Lock()
	defer i.mu.Unlock()
	identity, ok := recordIdentity(key)
	if !ok || identity.Project != project || i.journal == nil {
		return archive.Record{}, false
	}
	e, found := i.journal.get(archive.IdentityKey(identity))
	if !found {
		return archive.Record{}, false
	}
	return e.identity(), true
}

// JournalDuplicate answers, from the receipt journal alone, whether r replays a reclaimed record:
// known=false when the journal has no entry for its identity; otherwise duplicate=true for the same
// record (and the same source event time when one is given) and false for a conflicting one.
func (i *Ingestor) JournalDuplicate(r archive.Record, eventTime *time.Time) (known, duplicate bool, err error) {
	i.mu.Lock()
	defer i.mu.Unlock()
	return i.journalDuplicateLocked(r, eventTime)
}

func (i *Ingestor) journalDuplicateLocked(r archive.Record, eventTime *time.Time) (bool, bool, error) {
	e, found := i.journal.get(archive.IdentityKey(r))
	if !found {
		return false, false, nil
	}
	sum, err := journalSum(e)
	if err != nil {
		return true, false, err
	}
	_, want := recordSHA256(r)
	if sum != want {
		return true, false, nil
	}
	stored, err := e.eventTime()
	if err != nil {
		return true, false, err
	}
	if eventTime != nil && stored != nil && !eventTime.Equal(*stored) {
		return true, false, nil
	}
	return true, true, nil
}

// PruneJournal prepares a project purge: it moves the project's reclaimed entries and its traffic
// still in the WAL into the erased totals (so the lifetime counter does not decrease) and removes the
// project's identities from the journal. Call it before the WAL compaction that erases the
// project's frames; a retry after a failed compaction adds nothing twice.
func (i *Ingestor) PruneJournal(project string) error {
	i.mu.Lock()
	defer i.mu.Unlock()
	recs, rep, err := wal.AcceptedWithin(i.dir, i.acct.WALMaintenanceLimit())
	if err != nil {
		return err
	}
	if rep.IsBlocked() {
		return fmt.Errorf("ingest: journal prune refused on BLOCKED WAL")
	}
	var records, bytesTotal int64
	for _, rc := range recs {
		var r archive.Record
		if decodeWALRecord(rc, &r) != nil || r.Project != project {
			continue
		}
		if _, reclaimed := i.journal.get(rc.Key); reclaimed {
			continue
		}
		records++
		bytesTotal += wal.RecordCost(rc.Key, rc.Payload)
	}
	// T43 S7 round 2, finding 7: the intent is named by the project alone, so a retry after an
	// interrupted prune (rewrite done or not, Finish failed) resumes and releases the same intent
	// instead of being refused by the ledger or leaving it stranded. At start-up SetBudget releases
	// it once the journal has opened (and so settled any interrupted rewrite).
	evidence := journalPruneEvidence(project)
	held := false
	if i.budget != nil {
		if p := i.budget.Snapshot().Pending; len(p) == 1 && p[0].Evidence == evidence {
			held = true
		}
	}
	err = i.journal.erase(project, records, bytesTotal, func(growth int64) error {
		if i.budget == nil {
			return nil
		}
		if held {
			return i.budget.Resume(evidence)
		}
		if err := i.budget.Reserve(evidence, growth); err != nil {
			return err
		}
		held = true
		return nil
	})
	if err != nil {
		return err // a reservation stays held until a retry or the next start releases it
	}
	if held {
		return i.budget.Finish()
	}
	return nil
}

func journalPruneEvidence(project string) budget.Evidence {
	sum := sha256.Sum256([]byte("journal-prune:" + project))
	return budget.Evidence{Kind: "journal", KeyHash: hex.EncodeToString(sum[:])}
}

// repairWatermarkLocked restores the drain watermark over frames that the receipt journal proves
// reclaimed (T43 S7 round 3, finding 1). Reclaim clamps the watermark down to the highest retained
// frame before the WAL flip; if the flip does not happen (a crash or a failed compaction), the old
// generation's frames above the clamp are exactly the ones this pass journalled. Each frame is
// accepted as committed only when the journal holds its identity with the same sequence and payload
// hash in state archive_committed; the first frame without that proof stops the repair.
func (i *Ingestor) repairWatermarkLocked() error {
	if !i.hasReclaimed || len(i.journal.entries) == 0 {
		return nil
	}
	recs, rep, err := wal.Accepted(i.dir)
	if err != nil || rep.IsBlocked() {
		return err // a BLOCKED WAL is reported by the drain itself
	}
	to := i.committed
	for _, rc := range recs {
		if rc.Seq <= to {
			continue
		}
		var r archive.Record
		if decodeWALRecord(rc, &r) != nil {
			break
		}
		e, ok := i.journal.get(archive.IdentityKey(r))
		sum, _ := recordSHA256(r)
		if !ok || e.State != "archive_committed" || e.Seq != rc.Seq || e.PayloadSHA256 != sum {
			break
		}
		to = rc.Seq
	}
	if to == i.committed {
		return nil
	}
	if err := writeWatermark(i.wmPath, to); err != nil {
		return err
	}
	i.committed = to
	return nil
}
