package api_test

import (
	"net/http"
	"reflect"
	"strings"
	"testing"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
)

// T43 S7 round 3, finding 7: a record whose identity is too large for a receipt-journal frame is
// refused before durable acceptance on both capture paths, so reclaim never meets it.
func TestCaptureRefusesIdentityTooLargeForReceipt(t *testing.T) {
	for _, path := range []string{"legacy", "metadata"} {
		t.Run(path, func(t *testing.T) {
			ts, _, ing, ctl := reclaimServer(t, archive.NewMemStore(), 8<<20, 0.5)
			if path == "metadata" {
				metadataProject(t, ctl, ing)
			}
			huge := strings.Repeat("m", 1<<20+1)
			if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody(huge, "synthetic")); code != 400 {
				t.Fatal("oversized identity accepted", code, b)
			}
			if n, _ := ing.AcceptedCount(); n != 0 {
				t.Fatal("oversized identity reached the WAL", n)
			}
			if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("ordinary", "synthetic")); code != 200 {
				t.Fatal("ordinary capture refused", code, b)
			}
		})
	}
}

// Round 4, finding 6: a record that could not fit even an empty WAL under the half-cap rule is refused
// with 413 on both paths and does not set the reclaim trigger (reclaim cannot help it).
func TestCaptureRefusesRecordThatNeverFitsTheWAL(t *testing.T) {
	for _, path := range []string{"legacy", "metadata"} {
		t.Run(path, func(t *testing.T) {
			ts, _, ing, ctl := reclaimServer(t, archive.NewMemStore(), 64<<10, 0.5)
			var ledger *budget.Ledger
			if path == "metadata" {
				ledger = metadataProject(t, ctl, ing)
			}
			var before budget.State
			if ledger != nil {
				before = ledger.Snapshot()
			}
			if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("big", strings.Repeat("x", 40<<10))); code != 413 {
				t.Fatal("never-fitting record not refused as too large", code, b)
			}
			if ing.WALFull() {
				t.Fatal("a never-fitting record set the reclaim trigger")
			}
			// Round 5, finding 2: the refusal comes before any metadata reservation is persisted.
			if path == "metadata" {
				if op, _, err := pendingOperation(t, ctl); err != nil || op != nil {
					t.Fatal("a never-fitting record left a source reservation", op, err)
				}
				// Round 6, finding 3: the shared ledger is untouched (no reserve-then-cancel).
				if after := ledger.Snapshot(); !reflect.DeepEqual(before, after) {
					t.Fatal("the refusal changed the shared ledger", before, after)
				}
			}
		})
	}
}
