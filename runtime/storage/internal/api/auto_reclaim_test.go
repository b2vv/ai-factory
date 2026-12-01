package api_test

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"

	"aifactory.local/storage/internal/api"
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/ingest"
	"aifactory.local/storage/internal/registry"
)

// reclaimServer is captureServer with a small WAL cap and the automatic reclaim threshold set.
func reclaimServer(t *testing.T, store archive.Store, walBytes int64, fraction float64) (*httptest.Server, *api.Server, *ingest.Ingestor, *control.Durable) {
	t.Helper()
	return reclaimServerIn(t, t.TempDir(), store, walBytes, fraction)
}

// reclaimServerIn is reclaimServer with a known state root; the control state is in d/ctl.
func reclaimServerIn(t *testing.T, d string, store archive.Store, walBytes int64, fraction float64) (*httptest.Server, *api.Server, *ingest.Ingestor, *control.Durable) {
	t.Helper()
	ictl, err := control.Initialize(filepath.Join(d, "ctl"))
	if err != nil {
		t.Fatal(err)
	}
	ictl.Close()
	ctl, err := control.Open(filepath.Join(d, "ctl"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ctl.Close() })
	c := config.Default()
	c.CaptureEnabled = true
	c.WALBytes = walBytes
	c.ReclaimAtFraction = fraction
	i, err := ingest.Open(filepath.Join(d, "ing"), config.NewAccountant(c), store)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { i.Close() })
	srv := api.New(ctl, c, "op", opSecret)
	srv.SetIngestor(i)
	srv.SetAvailability(store.Available, nil)
	srv.SetUsageMeter(func() (config.Usage, error) { return config.Usage{FreeBytes: 1 << 40}, nil })
	ts := httptest.NewServer(srv.Handler())
	t.Cleanup(ts.Close)
	op := registry.Principal{ID: "op", Kind: registry.Operator}
	ctl.MintProject(op, "p", "p")
	ctl.SetConsent(op, "p", "synthetic", "capture", true)
	return ts, srv, i, ctl
}

func captureN(t *testing.T, ts *httptest.Server, from, n int) {
	t.Helper()
	for k := from; k < from+n; k++ {
		body := map[string]any{"project": "p", "provider": "synthetic", "source_instance": "i", "messages": []map[string]any{{"session_id": "s", "message_id": fmt.Sprint(k), "seq": k, "kind": "message", "role": "user", "text": "synthetic text"}}}
		if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), body); code != 200 {
			t.Fatal("capture", k, code, b)
		}
	}
}

// T43 S3: ReclaimOnce reclaims only above the threshold, keeps records not yet committed and records
// withheld by policy, and does nothing when the threshold is 0 (the rollback switch).
func TestReclaimOnceThresholdAndPreservation(t *testing.T) {
	store := archive.NewMemStore()
	ts, srv, ing, ctl := reclaimServer(t, store, 1<<20, 0.5)
	captureN(t, ts, 0, 3)
	if _, err := srv.DrainOnce(); err != nil {
		t.Fatal(err)
	}
	if n, err := srv.ReclaimOnce(); err != nil || n != 0 {
		t.Fatal("below the threshold nothing is reclaimed", n, err)
	}

	ts, srv, ing, ctl = reclaimServer(t, store, 1<<20, 0.0001)
	captureN(t, ts, 0, 2)
	if _, err := srv.DrainOnce(); err != nil {
		t.Fatal(err)
	}
	// Accepted but not yet drained (capture drains inline, so accept directly): must stay.
	pending := archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "i", SessionID: "s", MessageID: "pending"}
	if _, err := ing.Accept(archive.IdentityKey(pending), pending, config.Usage{FreeBytes: 1 << 40}); err != nil {
		t.Fatal(err)
	}
	if n, err := srv.ReclaimOnce(); err != nil || n != 2 {
		t.Fatal("above the threshold the committed records are reclaimed", n, err)
	}
	if n, _ := ing.AcceptedCount(); n != 1 {
		t.Fatal("the uncommitted record must stay in the WAL", n)
	}
	if _, err := srv.DrainOnce(); err != nil {
		t.Fatal(err)
	}
	ctl.SetConsent(registry.Principal{ID: "op", Kind: registry.Operator}, "p", "synthetic", "capture", false)
	if n, err := srv.ReclaimOnce(); err != nil || n != 0 {
		t.Fatal("a record withheld by policy must stay", n, err)
	}

	ts, srv, ing, _ = reclaimServer(t, store, 1<<20, 0)
	captureN(t, ts, 0, 2)
	srv.DrainOnce()
	if n, err := srv.ReclaimOnce(); err != nil || n != 0 {
		t.Fatal("threshold 0 turns automatic reclaim off", n, err)
	}
	if n, _ := ing.AcceptedCount(); n != 2 {
		t.Fatal("reclaim ran while off", n)
	}
}

// T43 S7 finding 6: threshold 1.0 is reachable. Admission keeps a reclaim headroom, so a full WAL never
// reaches the raw cap; the threshold is measured against the admissible ceiling instead.
func TestReclaimOnceFullThresholdIsReachable(t *testing.T) {
	ts, srv, _, _ := reclaimServer(t, archive.NewMemStore(), 32<<10, 1)
	for k := 0; ; k++ {
		body := map[string]any{"project": "p", "provider": "synthetic", "source_instance": "i", "messages": []map[string]any{{"session_id": "s", "message_id": fmt.Sprint(k), "seq": k, "kind": "message", "role": "user", "text": "synthetic text"}}}
		if code, _ := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), body); code != 200 {
			break
		}
		if k > 10000 {
			t.Fatal("WAL never filled")
		}
	}
	n := 0
	for pass := 0; pass < 40 && n == 0; pass++ { // a pass may only extend the selection
		dropped, err := srv.ReclaimOnce()
		if err != nil {
			t.Fatal(err)
		}
		n += dropped
	}
	if n == 0 {
		t.Fatal("a full WAL must trigger reclaim at threshold 1")
	}
	// Round 3: a pass compacts what it has selected once the rewrite fits, so the WAL may shrink in
	// several steps; after the first one capture must be admitted again.
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), map[string]any{"project": "p", "provider": "synthetic", "source_instance": "i", "messages": []map[string]any{{"session_id": "s", "message_id": "after", "seq": 1, "kind": "message", "role": "user", "text": "synthetic text"}}}); code != 200 {
		t.Fatal("capture after reclaim", code, b)
	}
}
