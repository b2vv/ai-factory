package ingest

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/config"
	"fmt"
	"testing"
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
	if accepted < 200 {
		t.Fatal("fixture did not fill the WAL", accepted)
	}
	if _, e = i.Drain(); e != nil {
		t.Fatal(e)
	}
	dropped := 0
	for pass := 0; pass < 20 && dropped == 0; pass++ {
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
		if c-reclaimHeadroom(c) == usable {
			return c
		}
	}
}

func TestWALCapForMatchesHeadroom(t *testing.T) {
	for _, usable := range []int64{100, 5000, 1 << 20} {
		if c := walCapFor(usable); c-reclaimHeadroom(c) != usable {
			t.Fatal(usable, c)
		}
	}
}
