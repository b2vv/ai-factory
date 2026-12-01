package api_test

import (
	"net/http"
	"strings"
	"testing"

	"aifactory.local/storage/internal/archive"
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
