package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"aifactory.local/storage/internal/api"
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/ingest"
	"aifactory.local/storage/internal/registry"
)

// T43 S3, acceptance row 1: under sustained capture the background worker keeps the WAL bounded with no
// explicit maintenance call. Without automatic reclaim this capture volume exceeds the WAL cap and
// capture is refused; with it every record is accepted and the WAL stays under the cap.
// Review round 2, finding 11: the run charges the shared durable ledger, a record withheld by policy
// stays in the WAL throughout, and the only refusal tolerated is WAL backpressure.
func TestWorkerReclaimsUnderSustainedCapture(t *testing.T) {
	const walCap, records = 96 << 10, 600
	d := t.TempDir()
	ictl, err := control.Initialize(filepath.Join(d, "ctl"))
	if err != nil {
		t.Fatal(err)
	}
	ictl.Close()
	ctl, err := control.Open(filepath.Join(d, "ctl"))
	if err != nil {
		t.Fatal(err)
	}
	defer ctl.Close()
	c := config.Default()
	c.CaptureEnabled = true
	c.WALBytes = walCap
	c.ReclaimAtFraction = 0.25
	store := archive.NewMemStore()
	ing, err := ingest.Open(filepath.Join(d, "ing"), config.NewAccountant(c), store)
	if err != nil {
		t.Fatal(err)
	}
	defer ing.Close()
	const secret = "synthetic-operator-secret"
	srv := api.New(ctl, c, "op", secret)
	srv.SetIngestor(ing)
	srv.SetAvailability(store.Available, nil)
	srv.SetUsageMeter(func() (config.Usage, error) { return config.Usage{FreeBytes: 1 << 40}, nil })
	ts := httptest.NewServer(srv.Handler())
	defer ts.Close()
	root := d // round 4, finding 7: the ledger measures the same state root as the WAL and the receipt journal
	ledger, err := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: 1 << 30}, func() (budget.Sample, error) { return budget.LocalSample(root, 1<<30) })
	if err != nil {
		t.Fatal(err)
	}
	defer ledger.Close()
	if err = ctl.AttachBudget(ledger); err != nil {
		t.Fatal(err)
	}
	if err = ing.SetBudget(ledger); err != nil {
		t.Fatal(err)
	}
	op := registry.Principal{ID: "op", Kind: registry.Operator}
	ctl.MintProject(op, "p", "p")
	ctl.SetConsent(op, "p", "synthetic", "capture", true)
	// A record of a project without capture consent is accepted directly and withheld by policy:
	// reclaim must keep it however often it runs.
	ctl.MintProject(op, "q", "q")
	withheld := archive.Record{Project: "q", Provider: "synthetic", SourceInstance: "i", SessionID: "s", MessageID: "withheld"}
	if _, err = ing.Accept(archive.IdentityKey(withheld), withheld, config.Usage{FreeBytes: 1 << 40}); err != nil {
		t.Fatal(err)
	}

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { drainWorkerProjects(ctx, srv, func() int { return 1 }); close(done) }()
	defer func() { cancel(); <-done }()

	deadline := time.Now().Add(90 * time.Second)
	refused := 0
	for k := 0; k < records; k++ {
		body, _ := json.Marshal(map[string]any{"project": "p", "provider": "synthetic", "source_instance": "i", "messages": []map[string]any{
			{"session_id": "s", "message_id": fmt.Sprint(k), "seq": k, "kind": "message", "role": "user", "text": "synthetic sustained capture text"}}})
		for {
			req, _ := http.NewRequest(http.MethodPost, ts.URL+"/v1/capture", bytes.NewReader(body))
			req.Header.Set("X-Operator-Secret", secret)
			resp, err := http.DefaultClient.Do(req)
			if err != nil {
				t.Fatal(err)
			}
			var reply struct {
				Error string `json:"error"`
			}
			json.NewDecoder(resp.Body).Decode(&reply)
			resp.Body.Close()
			if resp.StatusCode == 200 {
				break
			}
			if resp.StatusCode != 503 || !strings.Contains(reply.Error, "WAL bound would be exceeded") {
				t.Fatalf("record %d refused for a reason other than WAL backpressure: %d %q", k, resp.StatusCode, reply.Error)
			}
			refused++
			if time.Now().After(deadline) {
				used, usedErr := ing.MaintenanceBytes()
				n, reclaimErr := srv.ReclaimOnce()
				t.Fatalf("record %d still refused (status %d) after %d refusals: the WAL is not being reclaimed (WAL %d bytes %v; a direct pass dropped %d, error %v)",
					k, resp.StatusCode, refused, used, usedErr, n, reclaimErr)
			}
			time.Sleep(50 * time.Millisecond)
		}
	}
	used, err := ing.MaintenanceBytes()
	if err != nil || used >= walCap {
		t.Fatal("WAL not bounded", used, err)
	}
	p, err := ing.Progress()
	if err != nil || p.LifetimeRecords != records+1 || p.Accepted >= records {
		t.Fatalf("%+v %v", p, err)
	}
	if st, err := ing.RecordState(archive.IdentityKey(withheld), "q"); err != nil || st.State == "not_found" || st.FromJournal {
		t.Fatal("the withheld record was reclaimed", st, err)
	}
	if pending := ledger.Snapshot().Pending; len(pending) != 0 {
		t.Fatal("shared ledger left a liability", pending)
	}
	t.Logf("WAL %d of %d bytes, %d live records, %d transient refusals", used, walCap, p.Accepted, refused)
}
