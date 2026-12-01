package ingest

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/config"
	"encoding/binary"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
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
		journal, commit, next []byte
		pruned                bool
	}{
		"crash before the journal rename": {oldJournal, oldCommit, newCommit, false},
		"crash before the commit rename":  {newJournal, oldCommit, newCommit, true},
	} {
		t.Run(name, func(t *testing.T) {
			os.WriteFile(journalPathFor(d), c.journal, 0600)
			os.WriteFile(commitPathFor(d), c.commit, 0600)
			os.WriteFile(commitPathFor(d)+".next", c.next, 0600)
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
				i.Close()
				if i, e = Open(d, config.NewAccountant(cfg), s); e != nil {
					t.Fatal(e)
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
