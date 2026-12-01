package api_test

import (
	"errors"
	"net/http"
	"net/url"
	"path/filepath"
	"sync/atomic"
	"testing"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/registry"
)

// Tests for T43 S7 review round 1, finding 2: outage dedup at the production capture entry points.

func captureBody(id, text string) map[string]any {
	return map[string]any{"project": "p", "provider": "synthetic", "source_instance": "i", "messages": []map[string]any{{"session_id": "s", "message_id": id, "seq": 1, "kind": "message", "role": "user", "text": text}}}
}

// Legacy path: once the archive is down the cached capacity measurement may be unavailable too. A
// replay that the receipt journal proves to be a duplicate or a conflict needs no capacity; only a
// new record is refused.
func TestLegacyReplayResolvesWithoutCapacityMeasurement(t *testing.T) {
	store := archive.NewMemStore()
	var down atomic.Bool
	ts, srv, ing, ctl := captureServer(t, store, func() (config.Usage, error) {
		if down.Load() {
			return config.Usage{}, errors.New("synthetic: no fresh capacity measurement")
		}
		return config.Usage{FreeBytes: 1 << 40}, nil
	})
	op := registry.Principal{ID: "op", Kind: registry.Operator}
	ctl.MintProject(op, "p", "p")
	ctl.SetConsent(op, "p", "synthetic", "capture", true)
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("m", "synthetic")); code != 200 {
		t.Fatal(code, b)
	}
	if _, err := srv.DrainOnce(); err != nil {
		t.Fatal(err)
	}
	if res, err := ing.Reclaim(); err != nil || res.Dropped != 1 {
		t.Fatal(res, err)
	}
	store.SetAvailable(false)
	down.Store(true)
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("m", "synthetic")); code != 200 || b["accepted"] != float64(1) {
		t.Fatal("proven duplicate refused during the outage", code, b)
	}
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("m", "different")); code != 409 {
		t.Fatal("proven conflict not reported", code, b)
	}
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("new", "synthetic")); code != 503 {
		t.Fatal("a new record must still need a capacity measurement", code, b)
	}
}

// Metadata path: a replay of a reclaimed record resolves from the journal while the source is down,
// including the source-event-time conflict check.
func TestMetadataReplayResolvesFromJournalDuringSourceOutage(t *testing.T) {
	store := archive.NewMemStore()
	ts, srv, ing, ctl := captureServer(t, store, nil)
	op := registry.Principal{Kind: registry.Operator}
	if err := ctl.MintProject(op, "p", "fixture"); err != nil {
		t.Fatal(err)
	}
	if _, err := ctl.SetConsent(op, "p", "synthetic", "capture", true); err != nil {
		t.Fatal(err)
	}
	if err := ctl.BeginArchiveMigration(op, "p", "g"); err != nil {
		t.Fatal(err)
	}
	root := t.TempDir()
	l, err := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: 1 << 30}, func() (budget.Sample, error) { return budget.LocalSample(root, 1<<30) })
	if err != nil {
		t.Fatal(err)
	}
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
	withTime := func(text, at string) map[string]any {
		b := captureBody("m", text)
		b["messages"].([]map[string]any)[0]["source_event_time"] = at
		return b
	}
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), withTime("synthetic", "2026-12-01T10:00:00Z")); code != 200 {
		t.Fatal(code, b)
	}
	if _, err = srv.DrainOnce(); err != nil {
		t.Fatal(err)
	}
	if res, err := ing.Reclaim(); err != nil || res.Dropped != 1 {
		t.Fatal("reclaim", res, err)
	}
	store.SetAvailable(false)
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), withTime("synthetic", "2026-12-01T10:00:00Z")); code != 200 || b["accepted"] != float64(1) {
		t.Fatal("metadata replay refused during the outage", code, b)
	}
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), withTime("synthetic", "2026-12-01T11:00:00Z")); code != 409 {
		t.Fatal("source event time conflict not detected", code, b)
	}
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), withTime("different", "2026-12-01T10:00:00Z")); code != 409 {
		t.Fatal("content conflict not detected", code, b)
	}
}

// flakyStore answers the first lookup and fails the ones after it: the archive goes down between the
// receipt state read and the record fetch.
type flakyStore struct {
	*archive.MemStore
	calls, failFrom atomic.Int64
}

func (s *flakyStore) Lookup(r archive.Record) (archive.Record, bool, error) {
	n := s.calls.Add(1)
	if from := s.failFrom.Load(); from > 0 && n >= from {
		return archive.Record{}, false, archive.ErrUnavailable
	}
	return s.MemStore.Lookup(r)
}

func TestReceiptSurvivesArchiveFailingMidRequest(t *testing.T) {
	store := &flakyStore{MemStore: archive.NewMemStore()}
	ts, srv, ing, ctl := captureServer(t, store, nil)
	op := registry.Principal{ID: "op", Kind: registry.Operator}
	ctl.MintProject(op, "p", "p")
	ctl.SetConsent(op, "p", "synthetic", "capture", true)
	_, grant := do(t, http.MethodPost, ts.URL+"/v1/grants", opHdr(), map[string]any{"principal_id": "a", "kind": "agent", "projects": []string{"p"}, "ops": []string{"archive.query"}, "secret": "synthetic"})
	epoch := itoa(int64(grant["epoch"].(float64)))
	if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), captureBody("m", "synthetic")); code != 200 {
		t.Fatal(code, b)
	}
	if _, err := srv.DrainOnce(); err != nil {
		t.Fatal(err)
	}
	if res, err := ing.Reclaim(); err != nil || res.Dropped != 1 {
		t.Fatal(res, err)
	}
	key := archive.IdentityKey(archive.Record{Project: "p", SourceInstance: "i", SessionID: "s", MessageID: "m"})
	store.failFrom.Store(store.calls.Load() + 2) // the state read succeeds, the record fetch fails
	code, b := agentQuery(t, ts.URL, "/v1/ingest/"+url.PathEscape(key)+"?project=p", "a", epoch, "synthetic")
	if code != 200 || b["state"] != "archive_committed" || b["index_state"] != "unavailable" {
		t.Fatal("receipt failed when the archive went down mid-request", code, b)
	}
}
