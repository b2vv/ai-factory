package api_test

import (
	"errors"
	"net/http"
	"path/filepath"
	"testing"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/registry"
)

// C5 (agenda 2026-11-30): the metadata (archive-source-v2) capture path must recover from a backend
// outage without a process restart, as the legacy ingest path does since T29. An outage hits either
// the source store (MongoDB) or the budget sampler between Reserve and Finish. While it lasts capture
// fails closed; once the backend is back and one background drain cycle has run, the next capture
// of a different record succeeds, the record accepted during the outage is published, and no
// budget liability is left.
// putFailStore keeps answering availability and lookups but refuses writes while down: a source
// outage that starts after admission (admission reads a cached inventory, so this happens in practice).
type putFailStore struct {
	*archive.MemStore
	down bool
}

func (s *putFailStore) PutEnvelope(e archive.Envelope) error {
	if s.down {
		return archive.ErrUnavailable
	}
	return s.MemStore.PutEnvelope(e)
}

func TestMetadataCaptureRecoversAfterBackendOutageWithoutRestart(t *testing.T) {
	for _, outage := range []string{"source", "sampler"} {
		t.Run(outage, func(t *testing.T) {
			source := &putFailStore{MemStore: archive.NewMemStore()}
			ts, srv, i, ctl := captureServer(t, source, nil)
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
			down, calls, failFrom := false, 0, 0
			sample := func() (budget.Sample, error) {
				calls++
				if outage == "sampler" && down && calls >= failFrom {
					return budget.Sample{}, errors.New("synthetic sampler outage")
				}
				return budget.LocalSample(root, 1<<30)
			}
			l, err := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: 1 << 30}, sample)
			if err != nil {
				t.Fatal(err)
			}
			if err := ctl.AttachBudget(l); err != nil {
				t.Fatal(err)
			}
			if err := i.SetBudget(l); err != nil {
				t.Fatal(err)
			}
			if err := ctl.WithArchiveTransaction(op, "p", func(tx *control.ArchiveTransaction) error {
				return tx.FinishMigration(func(control.ArchiveState) error { return nil })
			}); err != nil {
				t.Fatal(err)
			}
			capture := func(id string) (int, map[string]any) {
				body := map[string]any{"project": "p", "provider": "synthetic", "source_instance": "i", "messages": []map[string]any{{"session_id": "s", "message_id": id, "text": "synthetic " + id}}}
				return do(t, http.MethodPost, ts.URL+"/v1/capture", opHdr(), body)
			}
			if code, resp := capture("before"); code != 200 {
				t.Fatal("baseline capture", code, resp)
			}

			down, failFrom = true, calls+2 // sampler: Reserve samples fine, Finish hits the outage
			source.down = outage == "source"
			if code, resp := capture("during"); code == 200 {
				t.Fatal("capture must fail closed during the outage", resp)
			}
			// The outage must land between Reserve and Finish, or this test proves nothing.
			if p := l.Snapshot().Pending; len(p) != 1 || p[0].Evidence.Kind != "archive-source-v2" {
				t.Fatal("outage did not leave an unfinished metadata operation", p)
			}
			if code, resp := capture("still-down"); code == 200 {
				t.Fatal("capture must stay refused while the backend is down", resp)
			}

			down = false
			source.down = false
			// The background drain worker (cmd/factory drainWorkerProjects, every 2-30 s) runs the archive
			// recovery, which also releases an intent that was reserved in the ledger but never persisted in
			// control (the sampler case: persistPhase fails after Reserve). One cycle stands in for it here.
			if _, err := srv.DrainOnce(); err != nil {
				t.Fatal("drain cycle after the outage", err)
			}
			if code, resp := capture("after"); code != 200 {
				t.Fatal("capture did not recover without a restart", code, resp)
			}
			if _, err := srv.DrainOnce(); err != nil {
				t.Fatal("drain after recovery", err)
			}
			if p := l.Snapshot().Pending; len(p) != 0 {
				t.Fatal("budget liability left after recovery", p)
			}
			for _, id := range []string{"before", "after"} {
				if _, found, err := source.LookupEnvelope(archive.Record{Project: "p", SourceInstance: "i", SessionID: "s", MessageID: id}); err != nil || !found {
					t.Fatal("record missing after recovery", id, found, err)
				}
			}
			// The record refused during the outage is published if and only if its acceptance became durable;
			// a producer retry of it must then succeed as a duplicate, not conflict.
			if code, resp := capture("during"); code != 200 {
				t.Fatal("retry of the outage record", code, resp)
			}
		})
	}
}
