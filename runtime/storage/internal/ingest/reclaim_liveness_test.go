package ingest

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/wal"
	"fmt"
	"strings"
	"testing"
	"time"
)

// T43 S5 finding: a WAL filled to the cap with committed records must stay reclaimable. Before the fix a
// pass selected at most 128 records but staged every other record next to the old generation, so once
// the WAL was more than about half full the compaction peak exceeded the cap and reclaim refused
// forever (seen when capture outran the worker, and after any archive outage that fills the WAL).
func TestFullWALOfCommittedRecordsIsReclaimable(t *testing.T) {
	cfg := config.Default()
	cfg.WALBytes = 96 << 10
	acct := config.NewAccountant(cfg)
	s := archive.NewMemStore()
	i, e := Open(t.TempDir(), acct, s)
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	u := config.Usage{FreeBytes: 1 << 40}
	accepted := 0
	for n := 0; ; n++ {
		r := archive.Record{Project: "p", SessionID: "s", MessageID: fmt.Sprint(n), Text: "synthetic sustained capture text"}
		if _, e := i.Accept(archive.IdentityKey(r), r, u); e != nil {
			break // the WAL is full
		}
		accepted++
	}
	if accepted < 100 { // round 3: admission fills half the cap
		t.Fatal("fixture did not fill the WAL", accepted)
	}
	if _, e = i.Drain(); e != nil {
		t.Fatal(e)
	}
	dropped := 0
	for pass := 0; pass < 40 && dropped < accepted; pass++ { // round 3: a pass may compact what it has selected
		out, e := i.ReclaimWithUsage(nil, u)
		if e != nil {
			t.Fatalf("pass %d: %v", pass, e)
		}
		dropped += out.Dropped
	}
	if dropped != accepted {
		t.Fatalf("reclaimed %d of %d committed records", dropped, accepted)
	}
	r := archive.Record{Project: "p", SessionID: "s", MessageID: "after"}
	if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
		t.Fatal("capture after reclaim", e)
	}
}

// walCapFor returns the WAL cap whose admissible space (cap minus the reclaim headroom) is exactly
// usable, so the exact-fit admission tests keep pinning byte-exact accounting (T43).
func walCapFor(usable int64) int64 {
	for c := usable; ; c++ {
		if AdmissibleWALBytes(c) == usable && (c-reclaimHeadroom(c))%2 == 0 {
			return c
		}
	}
}

func TestWALCapForMatchesHeadroom(t *testing.T) {
	for _, usable := range []int64{100, 5000, 1 << 20} {
		if c := walCapFor(usable); AdmissibleWALBytes(c) != usable {
			t.Fatal(usable, c)
		}
	}
}

// slowStore answers lookups slowly, like a loaded MongoDB.
type slowStore struct {
	*archive.MemStore
	delay time.Duration
}

func (s slowStore) Lookup(r archive.Record) (archive.Record, bool, error) {
	time.Sleep(s.delay)
	return s.MemStore.Lookup(r)
}

// T43 S7 finding 6: with slow archive lookups a full WAL must still be reclaimed completely; a pass
// may not skip records it scanned but had no time to verify.
func TestFullWALIsReclaimableWithSlowArchive(t *testing.T) {
	cfg := config.Default()
	cfg.WALBytes = 48 << 10
	mem := archive.NewMemStore()
	i, e := Open(t.TempDir(), config.NewAccountant(cfg), slowStore{mem, 0})
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	u := config.Usage{FreeBytes: 1 << 40}
	accepted := 0
	for n := 0; ; n++ {
		r := archive.Record{Project: "p", SessionID: "s", MessageID: fmt.Sprint(n), Text: "synthetic sustained capture text"}
		if _, e := i.Accept(archive.IdentityKey(r), r, u); e != nil {
			break
		}
		accepted++
	}
	if _, e = i.Drain(); e != nil {
		t.Fatal(e)
	}
	i.store = slowStore{mem, 40 * time.Millisecond}
	dropped := 0
	for pass := 0; pass < 40 && dropped < accepted; pass++ {
		out, e := i.ReclaimWithUsage(nil, u)
		if e != nil {
			t.Fatalf("pass %d: %v", pass, e)
		}
		dropped += out.Dropped
	}
	if dropped != accepted {
		t.Fatalf("reclaimed %d of %d committed records with a slow archive", dropped, accepted)
	}
}

// T43 S7 round 3, finding 4: records reclaim must keep (here one large record withheld by policy) are
// staged beside the old generation. However large the retained set, a full WAL must still compact:
// the WAL is never filled past the point where a full rewrite of what it holds fits the cap.
func TestRetainedRecordDoesNotPinFullWAL(t *testing.T) {
	cfg := config.Default()
	cfg.WALBytes = 96 << 10
	acct := config.NewAccountant(cfg)
	i, e := Open(t.TempDir(), acct, archive.NewMemStore())
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	u := config.Usage{FreeBytes: 1 << 40}
	big := archive.Record{Project: "withheld", SessionID: "s", MessageID: "big", Text: strings.Repeat("w", 8<<10)}
	if _, e = i.Accept(archive.IdentityKey(big), big, u); e != nil {
		t.Fatal(e)
	}
	for n := 0; ; n++ {
		r := archive.Record{Project: "p", SessionID: "s", MessageID: fmt.Sprint(n), Text: "synthetic sustained capture text"}
		if _, e := i.Accept(archive.IdentityKey(r), r, u); e != nil {
			break // the WAL is full
		}
	}
	keep := func(r archive.Record) bool { return r.Project != "withheld" }
	if _, e = i.DrainGated(keep); e != nil {
		t.Fatal(e)
	}
	dropped := 0
	for pass := 0; pass < 40 && dropped == 0; pass++ {
		out, e := i.ReclaimWithUsage(keep, u)
		if e != nil {
			t.Fatalf("pass %d: %v", pass, e)
		}
		dropped += out.Dropped
	}
	if dropped == 0 {
		t.Fatal("a retained record pinned the full WAL")
	}
	r := archive.Record{Project: "p", SessionID: "s", MessageID: "after"}
	if _, e = i.Accept(archive.IdentityKey(r), r, u); e != nil {
		t.Fatal("capture after reclaim", e)
	}
}

// T43 S7 round 6, finding 1: the metadata size precheck never refuses a record whose real envelope
// fits, and whatever it refuses really cannot fit.
func TestEnvelopeNeverFitsIsALowerBound(t *testing.T) {
	cfg := config.Default()
	cfg.WALBytes = 64 << 10
	i, e := Open(t.TempDir(), config.NewAccountant(cfg), archive.NewMemStore())
	if e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	gen := strings.Repeat("g", 64)
	captured := time.Date(2026, 12, 1, 10, 11, 12, 123456789, time.UTC)
	realCost := func(r archive.Record) int64 {
		raw, err := archive.EncodeEnvelope(archive.Envelope{Version: 2, Record: r, Metadata: archive.Metadata{Generation: gen, Ordinal: 1, CapturedAt: &captured}})
		if err != nil {
			t.Fatal(err)
		}
		return wal.RecordCost(archive.IdentityKey(r), raw)
	}
	for n := 30000; n < 33000; n += 7 {
		r := archive.Record{Project: "p", SessionID: "s", MessageID: "m", ConsentEpoch: 1, Text: strings.Repeat("x", n)}
		fits := !neverFits(realCost(r), cfg.WALBytes)
		if i.EnvelopeNeverFits(r, nil, gen) && fits {
			t.Fatalf("text %d: refused although the real envelope fits", n)
		}
	}
}
