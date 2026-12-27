package ingest

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/wal"
	"encoding/json"
	"fmt"
	"testing"
)

// T43 S2: the lifetime counter (records and WAL bytes ever accepted) is the receipt journal's reclaimed
// part plus the live WAL prefix, so it keeps counting traffic after a reclaim drops WAL frames.
func TestLifetimeCounterSurvivesReclaimAndRestart(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	var want int64
	var recs []archive.Record
	for n := 0; n < 4; n++ {
		r := archive.Record{Project: "p", SessionID: "s", MessageID: fmt.Sprint(n), Text: "synthetic"}
		payload, _ := json.Marshal(r)
		want += wal.RecordCost(archive.IdentityKey(r), payload)
		recs = append(recs, r)
	}
	check := func(step string, records int64) Progress {
		t.Helper()
		p, e := i.Progress()
		if e != nil || p.LifetimeRecords != records || p.LifetimeBytes != want || p.LifetimeFrom != "wal_start" {
			t.Fatalf("%s: %+v %v (want %d records, %d bytes)", step, p, e, records, want)
		}
		return p
	}
	acceptDrainReclaim(t, i, u, recs[0], recs[1])
	for _, r := range recs[2:] {
		if _, e := i.Accept(archive.IdentityKey(r), r, u); e != nil {
			t.Fatal(e)
		}
	}
	if p := check("after reclaim", 4); p.Accepted != 2 {
		t.Fatal("live prefix should hold only the unreclaimed records", p.Accepted)
	}
	// A crash after the journal append but before compaction leaves a record in both places.
	live, _, e := wal.Accepted(d)
	if e != nil || len(live) != 2 {
		t.Fatal(live, e)
	}
	sum, _ := recordSHA256(recs[2])
	if e = i.journal.append([]journalEntry{{Kind: "reclaimed", Project: "p", SessionID: "s", MessageID: "2", State: "archive_committed",
		Seq: live[0].Seq, Bytes: wal.RecordCost(live[0].Key, live[0].Payload), PayloadSHA256: sum}}); e != nil {
		t.Fatal(e)
	}
	check("journal and WAL overlap", 4)
	i.Close()
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	check("after restart", 4)
	// A duplicate replay is not new traffic.
	if rc, e := i.Accept(archive.IdentityKey(recs[0]), recs[0], u); e != nil || !rc.Duplicate {
		t.Fatal(rc, e)
	}
	check("after duplicate", 4)
}

func TestLifetimeCounterStartsAtJournalAfterAlphaReclaim(t *testing.T) {
	d, s, cfg, u := journalFixture(t)
	i, e := Open(d, cfg, s)
	if e != nil {
		t.Fatal(e)
	}
	acceptDrainReclaim(t, i, u, archive.Record{Project: "p", SessionID: "s", MessageID: "old"})
	i.Close()
	if e = removeJournal(d); e != nil {
		t.Fatal(e)
	}
	if i, e = Open(d, cfg, s); e != nil {
		t.Fatal(e)
	}
	defer i.Close()
	p, e := i.Progress()
	if e != nil || p.LifetimeRecords != 0 || p.LifetimeFrom != "journal_start" {
		t.Fatalf("%+v %v", p, e)
	}
}
