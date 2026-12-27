package api_test

import (
	"bytes"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/wal"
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

// Rounds 7-8: at the exact size boundary of the metadata path, a record whose envelope costs exactly
// the admissible maximum is captured, and one byte more is refused with 413 having written nothing:
// no source reservation, the shared ledger and every control-state file byte for byte unchanged.
// The limit is computed here from the WAL cost rule, not found from the handler's answers; the
// capture time is fixed so the envelope size does not depend on the wall clock.
func TestMetadataSizeBoundaryWritesNothingOnRefusal(t *testing.T) {
	const walCap = 64 << 10
	at := time.Date(2026, 12, 1, 12, 0, 0, 123456789, time.UTC)
	// The admission rule: a cost c can enter an empty WAL iff 2c + headroom <= cap, headroom = cap/32
	// clamped to [256, 4096].
	headroom := int64(walCap / 32)
	maxCost := (int64(walCap) - headroom) / 2
	cost := func(text string) int64 {
		r := archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "i", SessionID: "s", MessageID: "m", Seq: 1, Type: archive.TypeMessage, Role: "user", Text: text, ConsentEpoch: 1}
		raw, err := archive.EncodeEnvelope(archive.Envelope{Version: 2, Record: r, Metadata: archive.Metadata{Generation: "g", Ordinal: 1, CapturedAt: &at}})
		if err != nil {
			t.Fatal(err)
		}
		return wal.RecordCost(archive.IdentityKey(r), raw)
	}
	fit := int(maxCost - cost("")) // each "x" adds one byte to the JSON envelope
	if cost(strings.Repeat("x", fit)) != maxCost {
		t.Fatal("fixture: cost is not linear in the text length")
	}
	snapshot := func(dir string) map[string][]byte {
		files := map[string][]byte{}
		filepath.WalkDir(dir, func(p string, e os.DirEntry, err error) error {
			if err != nil {
				t.Fatal(err)
			}
			if !e.IsDir() && e.Type().IsRegular() {
				b, rerr := os.ReadFile(p)
				if rerr != nil {
					t.Fatal(rerr)
				}
				files[p] = b
			}
			return nil
		})
		return files
	}
	probe := func(n int) int {
		root := t.TempDir()
		ts, _, ing, ctl := reclaimServerIn(t, root, archive.NewMemStore(), walCap, 0.5)
		ctl.SetCaptureClock(func() time.Time { return at })
		metadataProjectAt(t, ctl, ing, root)
		ledgerBefore, err := os.ReadFile(filepath.Join(root, "budget.bin"))
		if err != nil {
			t.Fatal(err)
		}
		ctlBefore := snapshot(filepath.Join(root, "ctl"))
		code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("m", strings.Repeat("x", n)))
		if code == 413 {
			if op, _, err := pendingOperation(t, ctl); err != nil || op != nil {
				t.Fatal("refusal left a source reservation", op, err)
			}
			if after, _ := os.ReadFile(filepath.Join(root, "budget.bin")); !bytes.Equal(ledgerBefore, after) {
				t.Fatal("refusal wrote the shared ledger")
			}
			if after := snapshot(filepath.Join(root, "ctl")); !reflect.DeepEqual(ctlBefore, after) {
				t.Fatal("refusal wrote the control state")
			}
		}
		if code != 200 && code != 413 {
			t.Fatal("unexpected", n, code, b)
		}
		return code
	}
	if code := probe(fit); code != 200 {
		t.Fatal("a record at the exact limit was refused", fit, code)
	}
	if code := probe(fit + 1); code != 413 {
		t.Fatal("a record one byte over the limit was not refused", fit+1, code)
	}
}
