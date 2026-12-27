package api_test

import (
	"net/http"
	"net/url"
	"testing"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/registry"
)

// T43 S1, acceptance row 4: after a reclaim, GET /v1/ingest/{receipt} answers 200 from the receipt
// journal while MongoDB is down (alpha returned 503). A state the live archive would have to confirm
// keeps the 503, and revoked consent still reads as cancelled.
func TestReceiptEndpointAnswersFromJournalDuringArchiveOutage(t *testing.T) {
	store := archive.NewMemStore()
	ts, srv, ing, ctl := captureServer(t, store, nil)
	op := registry.Principal{ID: "op", Kind: registry.Operator}
	ctl.MintProject(op, "p", "p")
	ctl.SetConsent(op, "p", "synthetic", "capture", true)
	_, grant := do(t, http.MethodPost, ts.URL+"/v1/grants", opHdr(), map[string]any{"principal_id": "a", "kind": "agent", "projects": []string{"p"}, "ops": []string{"archive.query"}, "secret": "synthetic"})
	epoch := itoa(int64(grant["epoch"].(float64)))
	capture := func(id string) string {
		body := map[string]any{"project": "p", "provider": "synthetic", "source_instance": "i", "messages": []map[string]any{{"session_id": "s", "message_id": id, "seq": 1, "kind": "message", "role": "user", "text": "synthetic " + id}}}
		if code, b := do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), body); code != 200 {
			t.Fatal("capture", code, b)
		}
		return archive.IdentityKey(archive.Record{Project: "p", SourceInstance: "i", SessionID: "s", MessageID: id})
	}
	read := func(key string) (int, map[string]any) {
		return agentQuery(t, ts.URL, "/v1/ingest/"+url.PathEscape(key)+"?project=p", "a", epoch, "synthetic")
	}
	reclaimed := capture("reclaimed")
	if _, err := srv.DrainOnce(); err != nil {
		t.Fatal(err)
	}
	if res, err := ing.Reclaim(); err != nil || res.Dropped != 1 {
		t.Fatal("reclaim", res, err)
	}
	retained := capture("retained") // drained but still in the WAL: its state needs the live archive
	if _, err := srv.DrainOnce(); err != nil {
		t.Fatal(err)
	}

	store.SetAvailable(false)
	code, b := read(reclaimed)
	if code != 200 || b["state"] != "archive_committed" || b["lifecycle_state"] != "archive_committed" || b["index_state"] != "unavailable" {
		t.Fatal("journalled receipt during outage", code, b)
	}
	if code, b = read(retained); code != 503 {
		t.Fatal("a state that needs the live archive must stay 503", code, b)
	}
	ctl.SetConsent(op, "p", "synthetic", "capture", false)
	if code, b = read(reclaimed); code != 200 || b["lifecycle_state"] != "cancelled" {
		t.Fatal("revocation must still read cancelled during outage", code, b)
	}
}
