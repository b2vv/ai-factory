package api_test

import (
	"fmt"
	"net/http"
	"path/filepath"
	"testing"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/ingest"
	"aifactory.local/storage/internal/registry"
)

// Tests for T43 S7 review round 2, findings 5 and 6: the metadata (v2 envelope) capture path.

// metadataProject switches project p to metadata capture with a shared ledger on both sides.
func metadataProject(t *testing.T, ctl *control.Durable, ing *ingest.Ingestor) *budget.Ledger {
	t.Helper()
	return metadataProjectAt(t, ctl, ing, t.TempDir())
}

// metadataProjectAt is metadataProject with the shared ledger at root/budget.bin.
func metadataProjectAt(t *testing.T, ctl *control.Durable, ing *ingest.Ingestor, root string) *budget.Ledger {
	t.Helper()
	op := registry.Principal{Kind: registry.Operator}
	if err := ctl.BeginArchiveMigration(op, "p", "g"); err != nil {
		t.Fatal(err)
	}
	l, err := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: 1 << 30}, func() (budget.Sample, error) { return budget.LocalSample(root, 1<<30) })
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { l.Close() })
	if err = ctl.AttachBudget(l); err != nil {
		t.Fatal(err)
	}
	if err = ing.SetBudget(l); err != nil {
		t.Fatal(err)
	}
	if err = ctl.WithArchiveTransaction(op, "p", func(tx *control.ArchiveTransaction) error {
		return tx.FinishMigration(func(control.ArchiveState) error { return nil })
	}); err != nil {
		t.Fatal(err)
	}
	return l
}

// Finding 6: a metadata capture refused because the WAL is full sets the full flag, so the worker
// reclaims whatever its threshold, and capture resumes afterwards.
func TestMetadataWALFullTriggersReclaim(t *testing.T) {
	ts, srv, ing, ctl := reclaimServer(t, archive.NewMemStore(), 32<<10, 1)
	metadataProject(t, ctl, ing)
	k := 0
	for ; ; k++ {
		if code, _ := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody(fmt.Sprint(k), "synthetic")); code != 200 {
			break
		}
		if k > 10000 {
			t.Fatal("WAL never filled")
		}
	}
	if !ing.WALFull() {
		t.Fatal("a metadata refusal on a full WAL did not set the full flag")
	}
	n := 0
	for pass := 0; pass < 40 && n == 0; pass++ {
		dropped, err := srv.ReclaimOnce()
		if err != nil {
			t.Fatal(err)
		}
		n += dropped
	}
	if n == 0 {
		t.Fatal("the full flag did not trigger reclaim")
	}
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody(fmt.Sprint(k), "synthetic")); code != 200 {
		t.Fatal("capture did not resume after reclaim", code, b)
	}
}

// Finding 5: while the source is down, an earlier capture can leave a metadata transaction that
// needs the source to recover. A replay that the receipt journal proves is still answered (duplicate
// 200, conflict 409); a new record still fails.
func TestMetadataJournalReplayDespitePendingRecovery(t *testing.T) {
	store := &putFailStore{MemStore: archive.NewMemStore()}
	ts, srv, ing, ctl := captureServer(t, store, nil)
	op := registry.Principal{Kind: registry.Operator}
	ctl.MintProject(op, "p", "fixture")
	ctl.SetConsent(op, "p", "synthetic", "capture", true)
	metadataProject(t, ctl, ing)
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("m", "synthetic")); code != 200 {
		t.Fatal(code, b)
	}
	if _, err := srv.DrainOnce(); err != nil {
		t.Fatal(err)
	}
	if res, err := ing.Reclaim(); err != nil || res.Dropped != 1 {
		t.Fatal("reclaim", res, err)
	}
	// The source accepts the lookup but loses the write: the capture leaves a transaction that
	// only the source can settle. Then the source goes down.
	store.down = true
	if code, _ := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("new", "synthetic")); code == 200 {
		t.Fatal("a capture whose source write failed was reported as accepted")
	}
	store.SetAvailable(false)
	if op, _, _ := pendingOperation(t, ctl); op == nil {
		t.Fatal("fixture: no pending metadata transaction")
	}
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("m", "synthetic")); code != 200 || b["accepted"] != float64(1) {
		t.Fatal("journal-proven replay refused behind the pending recovery", code, b)
	}
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("m", "different")); code != 409 {
		t.Fatal("journal-proven conflict not reported", code, b)
	}
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("new2", "synthetic")); code == 200 {
		t.Fatal("a new record was accepted behind the pending recovery", code, b)
	}
}

func pendingOperation(t *testing.T, ctl *control.Durable) (op *control.ArchiveOperation, phase string, err error) {
	t.Helper()
	err = ctl.WithArchiveTransaction(registry.Principal{Kind: registry.Operator}, "p", func(tx *control.ArchiveTransaction) error {
		op, phase, err = tx.RecoveryOperation()
		return err
	})
	return op, phase, err
}
