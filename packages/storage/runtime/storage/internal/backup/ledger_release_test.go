package backup

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/registry"
	"aifactory.local/storage/internal/workflow"
	"bytes"
	"path/filepath"
	"testing"
	"time"
)

// T43 S5 (found by the Docker run): with the shared ledger attached, a verified restore must release
// its reservation inside the authority callback. WithStableAuthority clears the active-reservation
// flag when the callback returns, so a release attempted after it is refused and the liability sticks.
func TestVerifiedRestoreReleasesItsLedgerReservation(t *testing.T) {
	for _, kind := range []string{"restore-v1", "restore-v2"} {
		t.Run(kind, func(t *testing.T) {
			state := filepath.Join(t.TempDir(), "control")
			cfg := config.Default()
			cfg.FreeHeadroom = 0
			d, e := control.InitializeBudgeted(state, cfg)
			if e != nil {
				t.Fatal(e)
			}
			defer d.Close()
			l, e := budget.Open(filepath.Join(state, "budget.bin"), func() (budget.Sample, error) { return budget.LocalSample(state, cfg.LiveCapBytes) })
			if e != nil {
				t.Fatal(e)
			}
			if e = d.AttachBudget(l); e != nil {
				t.Fatal(e)
			}
			op := registry.Principal{ID: "op", Kind: registry.Operator}
			if e = d.MintProject(op, "p", "synthetic"); e != nil {
				t.Fatal(e)
			}
			if _, e = d.SetConsent(op, "p", "synthetic", "capture", true); e != nil {
				t.Fatal(e)
			}
			source, tasks := archive.NewMemStore(), newSnapshotFake()
			tasks.rows["p"] = []workflow.Task{{ID: "task", Version: 1, Fields: map[string]string{"title": "synthetic"}}}
			if e = source.Put(archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "fixture", SessionID: "s", MessageID: "m", ConsentEpoch: 1, Text: "synthetic"}); e != nil {
				t.Fatal(e)
			}
			var raw bytes.Buffer
			if kind == "restore-v1" {
				e = Create(d, op, source, tasks, []string{"p"}, &raw)
			} else {
				e = CreateStream(d, op, source, tasks, []string{"p"}, &raw)
			}
			if e != nil {
				t.Fatal(e)
			}
			target := archive.NewMemStore()
			if kind == "restore-v1" {
				_, e = Restore(d, op, target, newSnapshotFake(), bytes.NewReader(raw.Bytes()), time.Now())
			} else {
				_, e = RestoreFile(d, op, target, newSnapshotFake(), bytes.NewReader(raw.Bytes()), time.Now())
			}
			if e != nil {
				t.Fatal(e)
			}
			if p := l.Snapshot().Pending; len(p) != 0 {
				t.Fatal("verified restore left its reservation pending", p)
			}
		})
	}
}
