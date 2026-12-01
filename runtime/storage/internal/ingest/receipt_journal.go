package ingest

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"

	"aifactory.local/storage/internal/archive"
)

// The receipt journal (T43) keeps the identity and lifecycle state of every record a reclaim drops
// from the WAL: identity tuple, provider, consent epoch, state, WAL seq, WAL cost and the SHA-256 of
// the record JSON. It never holds message text or payload bytes. Receipts and dedup consult it only
// when the archive lookup fails, so an archive outage no longer blocks them after a reclaim.
//
// Layout: the magic, then frames of [4-byte big-endian length][JSON body][SHA-256 over magic,
// length and body]. The first frame is the header and names the coverage: "complete" when the
// journal existed before any reclaim, "after_legacy_reclaim" when an earlier (alpha) reclaim dropped
// records it never saw; those keep the alpha archive-only fallback.
//
// Appends are written then fsynced before the WAL evidence they replace is dropped. A torn final
// frame (crash during an append) is truncated on open; any other damage refuses open (fail closed).
// Pruning rewrites the file through tmp, fsync, rename and a directory fsync.

// The journal lives NEXT TO the WAL directory, not inside it: the WAL maintenance cap measures every
// file in the WAL directory (wal.ManagedBytes), and an append-only journal there would eventually
// block reclaim itself. Beside the WAL it is still charged to the storage budget (owner answer C).
func journalPathFor(walDir string) string { return filepath.Clean(walDir) + ".receipts" }

const (
	journalMaxFrame    = 1 << 20
	coverageComplete   = "complete"
	coverageAfterAlpha = "after_legacy_reclaim"
)

var journalMagic = []byte("AIFRJ1\n")

type journalEntry struct {
	Kind           string `json:"kind"`
	Coverage       string `json:"coverage,omitempty"`
	Project        string `json:"project,omitempty"`
	Provider       string `json:"provider,omitempty"`
	SourceInstance string `json:"source_instance,omitempty"`
	SessionID      string `json:"session_id,omitempty"`
	MessageID      string `json:"message_id,omitempty"`
	ConsentEpoch   int64  `json:"consent_epoch,omitempty"`
	State          string `json:"state,omitempty"`
	Seq            uint64 `json:"seq,omitempty"`
	Bytes          int64  `json:"bytes,omitempty"`
	PayloadSHA256  string `json:"payload_sha256,omitempty"`
}

func (e journalEntry) identity() archive.Record {
	return archive.Record{Project: e.Project, Provider: e.Provider, SourceInstance: e.SourceInstance, SessionID: e.SessionID, MessageID: e.MessageID, ConsentEpoch: e.ConsentEpoch}
}

type receiptJournal struct {
	path     string
	dir      string
	coverage string
	entries  map[string]journalEntry
	order    []string
	f        *os.File
	broken   error
}

func errJournal(format string, a ...any) error {
	return fmt.Errorf("ingest: receipt journal: "+format, a...)
}

func journalFrame(e journalEntry) ([]byte, error) {
	body, err := json.Marshal(e)
	if err != nil {
		return nil, err
	}
	var n [4]byte
	binary.BigEndian.PutUint32(n[:], uint32(len(body)))
	h := sha256.New()
	h.Write(journalMagic)
	h.Write(n[:])
	h.Write(body)
	out := append(append(n[:], body...), h.Sum(nil)...)
	return out, nil
}

// openReceiptJournal opens or creates the journal in dir. hasReclaimed tells a new journal whether
// an earlier reclaim already dropped records it cannot know.
func openReceiptJournal(dir string, hasReclaimed bool) (*receiptJournal, error) {
	path := journalPathFor(dir)
	j := &receiptJournal{path: path, dir: filepath.Dir(path), entries: map[string]journalEntry{}}
	raw, err := os.ReadFile(j.path)
	if os.IsNotExist(err) {
		coverage := coverageComplete
		if hasReclaimed {
			coverage = coverageAfterAlpha
		}
		header, e := journalFrame(journalEntry{Kind: "header", Coverage: coverage})
		if e != nil {
			return nil, e
		}
		if e = j.replace(append(append([]byte{}, journalMagic...), header...)); e != nil {
			return nil, e
		}
		j.coverage = coverage
	} else if err != nil {
		return nil, err
	} else {
		good, e := j.load(raw)
		if e != nil {
			return nil, e
		}
		if good < len(raw) {
			if e = truncateSync(j.path, int64(good)); e != nil {
				return nil, e
			}
		}
	}
	f, err := os.OpenFile(j.path, os.O_WRONLY|os.O_APPEND, 0600)
	if err != nil {
		return nil, err
	}
	j.f = f
	return j, nil
}

// load replays raw and returns the length of its intact prefix.
func (j *receiptJournal) load(raw []byte) (int, error) {
	if !bytes.HasPrefix(raw, journalMagic) {
		return 0, errJournal("bad magic")
	}
	off := len(journalMagic)
	first := true
	for off < len(raw) {
		rest := len(raw) - off
		if rest < 4 {
			break // torn length prefix at the tail
		}
		n := int(binary.BigEndian.Uint32(raw[off : off+4]))
		end := off + 4 + n + sha256.Size
		if n > journalMaxFrame {
			return 0, errJournal("frame at %d too large", off)
		}
		if end > len(raw) {
			break // torn final frame
		}
		h := sha256.New()
		h.Write(journalMagic)
		h.Write(raw[off : off+4+n])
		if !bytes.Equal(h.Sum(nil), raw[off+4+n:end]) {
			if end == len(raw) {
				break // the last frame was cut mid-write
			}
			return 0, errJournal("checksum mismatch at %d", off)
		}
		var e journalEntry
		if err := json.Unmarshal(raw[off+4:off+4+n], &e); err != nil {
			return 0, errJournal("undecodable frame at %d", off)
		}
		switch {
		case first && e.Kind == "header" && (e.Coverage == coverageComplete || e.Coverage == coverageAfterAlpha):
			j.coverage = e.Coverage
		case !first && e.Kind == "reclaimed":
			j.put(e)
		default:
			return 0, errJournal("unexpected frame %q at %d", e.Kind, off)
		}
		first = false
		off = end
	}
	if first {
		return 0, errJournal("missing header")
	}
	return off, nil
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

func (j *receiptJournal) complete() bool { return j.coverage == coverageComplete }

// append makes every entry durable before it returns. After a failed write the journal refuses
// further appends, so a partial frame can only ever be the torn tail that open truncates.
func (j *receiptJournal) append(entries []journalEntry) error {
	if j.broken != nil {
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
	for _, e := range entries {
		j.put(e)
	}
	return nil
}

// prune removes every entry of project by rewriting the journal atomically.
func (j *receiptJournal) prune(project string) error {
	if j.broken != nil {
		return j.broken
	}
	header, err := journalFrame(journalEntry{Kind: "header", Coverage: j.coverage})
	if err != nil {
		return err
	}
	buf := append(append([]byte{}, journalMagic...), header...)
	keep := map[string]journalEntry{}
	var order []string
	for _, k := range j.order {
		e := j.entries[k]
		if e.Project == project {
			continue
		}
		fr, err := journalFrame(e)
		if err != nil {
			return err
		}
		buf = append(buf, fr...)
		keep[k] = e
		order = append(order, k)
	}
	if len(order) == len(j.order) {
		return nil
	}
	j.f.Close()
	if err := j.replace(buf); err != nil {
		j.broken = errJournal("prune failed: %v", err)
		return j.broken
	}
	f, err := os.OpenFile(j.path, os.O_WRONLY|os.O_APPEND, 0600)
	if err != nil {
		j.broken = errJournal("reopen failed: %v", err)
		return j.broken
	}
	j.f, j.entries, j.order = f, keep, order
	return nil
}

// replace writes content to a temporary file, fsyncs it, renames it over the journal and fsyncs
// the directory.
func (j *receiptJournal) replace(content []byte) error {
	tmp := j.path + ".tmp"
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0600)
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
	if err == nil {
		err = os.Rename(tmp, j.path)
	}
	if err != nil {
		os.Remove(tmp)
		return err
	}
	return syncDir(j.dir)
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

func syncDir(dir string) error {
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

// PruneJournal removes a purged project's receipts from the journal.
func (i *Ingestor) PruneJournal(project string) error {
	i.mu.Lock()
	defer i.mu.Unlock()
	return i.journal.prune(project)
}
