package ingest

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/wal"
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// T43 S1: the receipt journal keeps the identity and lifecycle state of every record a reclaim drops
// from the WAL, so receipts and dedup still resolve while the archive (MongoDB) is down.

const journalSecret = "synthetic-secret-message-text"

func journalFixture(t *testing.T) (string, *archive.MemStore, *config.Accountant, config.Usage) {
	t.Helper()
	return t.TempDir(), archive.NewMemStore(), config.NewAccountant(config.Default()), config.Usage{FreeBytes: 1 << 40}
}

func acceptDrainReclaim(t *testing.T, i *Ingestor, u config.Usage, recs ...archive.Record) {
	t.Helper()
	for _, r := range recs {
		if _, e := i.Accept(archive.IdentityKey(r), r, u); e != nil {
			t.Fatal(e)
		}
	}
	if _, e := i.Drain(); e != nil {
		t.Fatal(e)
	}
	if res, e := i.Reclaim(); e != nil || res.Dropped != len(recs) {
		t.Fatal("reclaim", res, e)
	}
}

func TestReceiptJournalHoldsIdentityAndStateOnly(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	r := archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "inst", SessionID: "sess", MessageID: "msg", Text: journalSecret}
	acceptDrainReclaim(t, i, u, r)
	raw, e := os.ReadFile(journalPathFor(d))
	if e != nil {
		t.Fatal(e)
	}
	for _, want := range []string{"inst", "sess", "msg", "archive_committed"} {
		if !bytes.Contains(raw, []byte(want)) {
			t.Fatalf("journal lacks %q", want)
		}
	}
	if bytes.Contains(raw, []byte(journalSecret)) {
		t.Fatal("journal holds message text")
	}
}

func TestReceiptJournalAnswersDuringArchiveOutage(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	r := archive.Record{Project: "p", Provider: "synthetic", SessionID: "s", MessageID: "m", Text: journalSecret}
	key := archive.IdentityKey(r)
	acceptDrainReclaim(t, i, u, r)
	i.Close()
	if i, e = Open(d, cfg, s); e != nil { // the journal is durable across restart
		t.Fatal(e)
	}
	defer i.Close()
	s.SetAvailable(false)
	st, e := i.RecordState(key, "p")
	if e != nil || st.State != "archive_committed" || !st.FromJournal {
		t.Fatal("receipt during outage", st, e)
	}
	if st, e = i.RecordState(key, "other"); e != nil || st.State != "not_found" {
		t.Fatal("foreign project must read not_found", st, e)
	}
	if rc, e := i.Accept(key, r, u); e != nil || !rc.Duplicate {
		t.Fatal("identical replay must dedup from the journal", rc, e)
	}
	c := r
	c.Text = "different"
	if _, e := i.Accept(key, c, u); !errors.Is(e, wal.ErrKeyConflict) {
		t.Fatal("conflicting replay must be rejected from the journal", e)
	}
	n := archive.Record{Project: "p", Provider: "synthetic", SessionID: "s", MessageID: "new"}
	if _, e := i.Accept(archive.IdentityKey(n), n, u); e != nil {
		t.Fatal("a never-reclaimed identity must be accepted: the journal is complete", e)
	}
	gate, ok := i.JournalRecord(key, "p")
	if !ok || gate.Provider != "synthetic" || gate.SessionID != "s" || gate.Text != "" {
		t.Fatal("gate record", gate, ok)
	}
	if _, ok := i.JournalRecord(key, "other"); ok {
		t.Fatal("foreign project gate record")
	}
	// With the archive back, the archive stays authoritative (alpha behaviour).
	s.SetAvailable(true)
	if st, e = i.RecordState(key, "p"); e != nil || st.State != "archive_committed" || st.FromJournal {
		t.Fatal("archive-up receipt", st, e)
	}
}

func TestReceiptJournalAfterLegacyReclaimStillFailsClosed(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	r := archive.Record{Project: "p", SessionID: "s", MessageID: "old"}
	acceptDrainReclaim(t, i, u, r)
	i.Close()
	// An alpha reclaim left the marker but no journal: those receipts keep the archive fallback.
	if e = removeJournal(d); e != nil {
		t.Fatal(e)
	}
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	s.SetAvailable(false)
	if _, e = i.RecordState(archive.IdentityKey(r), "p"); e == nil {
		t.Fatal("a pre-journal receipt must not be guessed during an outage")
	}
	n := archive.Record{Project: "p", SessionID: "s", MessageID: "new"}
	if _, e = i.Accept(archive.IdentityKey(n), n, u); e == nil {
		t.Fatal("dedup must fail closed when the journal does not cover every reclaim")
	}
}

func TestReceiptJournalRecoversTornTail(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	a := archive.Record{Project: "p", SessionID: "s", MessageID: "a"}
	acceptDrainReclaim(t, i, u, a)
	i.Close()
	path := journalPathFor(d)
	f, e := os.OpenFile(path, os.O_WRONLY|os.O_APPEND, 0600)
	if e != nil {
		t.Fatal(e)
	}
	f.Write([]byte{0, 0, 1, 0, '{', '"'}) // a frame cut off by a crash
	f.Close()
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal("torn tail must recover", e)
	}
	b := archive.Record{Project: "p", SessionID: "s", MessageID: "b"}
	acceptDrainReclaim(t, i, u, b)
	i.Close()
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal("append after a recovered tail", e)
	}
	defer i.Close()
	s.SetAvailable(false)
	for _, r := range []archive.Record{a, b} {
		if st, e := i.RecordState(archive.IdentityKey(r), "p"); e != nil || st.State != "archive_committed" {
			t.Fatal(r.MessageID, st, e)
		}
	}
}

func TestReceiptJournalInteriorCorruptionRefusesOpen(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "a"})
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "b"})
	i.Close()
	path := journalPathFor(d)
	raw, e := os.ReadFile(path)
	if e != nil {
		t.Fatal(e)
	}
	at := bytes.Index(raw, []byte(`"a"`))
	if at < 0 {
		t.Fatal("entry a not found")
	}
	raw[at+1] = 'z' // the first entry is followed by a second one: not a torn tail
	if e = os.WriteFile(path, raw, 0600); e != nil {
		t.Fatal(e)
	}
	if _, e = Open(d, cfg, s); e == nil || !strings.Contains(e.Error(), "receipt journal") {
		t.Fatal("interior corruption must refuse Open", e)
	}
}

func TestReceiptJournalPruneProject(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	p := archive.Record{Project: "p", SessionID: "s", MessageID: "gone"}
	q := archive.Record{Project: "q", SessionID: "s", MessageID: "kept"}
	acceptDrainReclaim(t, i, u, p, q)
	if e = i.PruneJournal("p"); e != nil {
		t.Fatal(e)
	}
	i.Close()
	raw, _ := os.ReadFile(journalPathFor(d))
	if bytes.Contains(raw, []byte("gone")) {
		t.Fatal("pruned identity still on disk")
	}
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	s.SetAvailable(false)
	if st, e := i.RecordState(archive.IdentityKey(p), "p"); e != nil || st.State != "not_found" {
		t.Fatal("pruned receipt", st, e)
	}
	if st, e := i.RecordState(archive.IdentityKey(q), "q"); e != nil || st.State != "archive_committed" {
		t.Fatal("other project's receipt", st, e)
	}
}

// removeJournal simulates a state from before the journal existed (an alpha reclaim): no journal and
// no commit file.
func removeJournal(walDir string) error {
	if err := os.Remove(journalPathFor(walDir)); err != nil {
		return err
	}
	return os.Remove(commitPathFor(walDir))
}

// T43 S4 (owner answer C): the receipt journal sits inside the storage state root, so the shared
// ledger's local inventory charges it.
func TestReceiptJournalIsChargedToTheBudget(t *testing.T) {
	root := t.TempDir()
	d := filepath.Join(root, "ingest", "wal")
	_, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "m"})
	i.Close()
	st, e := os.Stat(journalPathFor(d))
	if e != nil {
		t.Fatal(e)
	}
	total := func() int64 {
		smp, e := budget.LocalSample(root, 1<<40)
		if e != nil {
			t.Fatal(e)
		}
		var n int64
		for _, v := range smp.Components {
			n += v
		}
		return n
	}
	with := total()
	if e = os.Remove(journalPathFor(d)); e != nil {
		t.Fatal(e)
	}
	if got := with - total(); got != st.Size() {
		t.Fatalf("journal charged %d bytes, file is %d", got, st.Size())
	}
}
