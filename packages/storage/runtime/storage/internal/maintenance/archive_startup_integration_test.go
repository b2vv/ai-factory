//go:build integration

package maintenance

import (
	"aifactory.local/storage/internal/api"
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budgetenv"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/ingest"
	"aifactory.local/storage/internal/registry"
	"aifactory.local/storage/internal/search"
	"aifactory.local/storage/internal/workflow"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestArchiveStartupMint(t *testing.T) {
	uri := os.Getenv("MONGO_URI")
	if uri == "" || os.Getenv("PG_DSN") == "" {
		t.Skip("isolated real databases required")
	}
	for _, mode := range []string{"fresh", "mixed", "plain"} {
		t.Run(mode, func(t *testing.T) {
			check := func(err error) {
				t.Helper()
				if err != nil {
					t.Fatal(err)
				}
			}
			ctx := context.Background()
			cfg := config.Default()
			cfg.MongoEnabled, cfg.PostgresEnabled, cfg.CaptureEnabled = true, true, true
			cfg.MongoURI, cfg.MongoDB, cfg.MongoCollection = uri, fmt.Sprintf("startup_%d", time.Now().UnixNano()), "archive"
			cfg.PostgresDSN = isolatedDSN(t)
			client, err := mongo.Connect(ctx, options.Client().ApplyURI(uri))
			check(err)
			defer func() {
				client.Database(cfg.MongoDB).Drop(ctx)
				client.Disconnect(ctx)
			}()
			source, err := archive.OpenMongo(ctx, uri, cfg.MongoDB, cfg.MongoCollection)
			check(err)
			defer source.Close()
			pg, err := workflow.OpenPostgres(ctx, cfg.PostgresDSN)
			check(err)
			defer pg.Close()
			state := t.TempDir()
			dir := filepath.Join(state, "ingest", "wal")
			op := registry.Principal{Kind: registry.Operator}
			d, err := control.InitializeBudgeted(state, cfg)
			check(err)
			if mode != "fresh" {
				check(d.MintProject(op, "old", "fixture"))
			}
			check(d.Close())
			var srv *api.Server
			start := func(existing bool) func() {
				t.Helper()
				d, err = control.Open(state)
				check(err)
				env, err := budgetenv.Open(state, &cfg)
				check(err)
				check(env.ServeCached(nil))
				check(d.AttachBudget(env.DetachLedger()))
				if !existing && mode == "fresh" {
					if ready, e := StartArchiveSchema(ctx, d, nil, pg); e != nil || ready {
						t.Fatal("Mongo disabled", ready, e)
					}
					if ready, e := StartArchiveSchema(ctx, d, source, nil); e != nil || ready {
						t.Fatal("PG disabled", ready, e)
					}
					mongoReady, e := source.MetadataSchemaReady()
					check(e)
					pgReady, e := pg.ArchiveMetadataReady(ctx)
					check(e)
					if mongoReady || pgReady {
						t.Fatal("single backend prepared schema")
					}
				}
				ready, err := StartArchiveSchema(ctx, d, source, pg)
				check(err)
				if ready != (mode != "plain") {
					t.Fatal("unexpected schema readiness", ready)
				}
				open := ingest.Open
				if existing {
					open = ingest.OpenExisting
				}
				intake, err := open(dir, config.NewAccountant(cfg), source)
				check(err)
				check(intake.SetBudget(d.Budget()))
				srv = api.New(d, cfg, "op", "fixture")
				srv.SetRecordTimes(ready)
				srv.SetSharedUsageMeter(env.Usage)
				srv.SetIngestor(intake)
				srv.SetAvailability(source.Available, pg.Available)
				check(srv.RecoverArchive())
				index, err := search.Open(ctx, cfg.PostgresDSN)
				check(err)
				srv.SetSearchStore(index)
				check(srv.RecoverIndex())
				return func() {
					index.Close()
					check(intake.Close())
					env.Close()
					check(d.Close())
				}
			}
			call := func(method, path string, body any, want int) map[string]any {
				t.Helper()
				raw, err := json.Marshal(body)
				check(err)
				req := httptest.NewRequest(method, path, bytes.NewReader(raw))
				if method == "POST" {
					req.Header.Set("X-Operator-Secret", "fixture")
				} else {
					req.Header.Set("X-Principal-Id", "reader")
					req.Header.Set("X-Grant-Epoch", "1")
					req.Header.Set("X-Secret", "synthetic-only")
				}
				w := httptest.NewRecorder()
				srv.Handler().ServeHTTP(w, req)
				if w.Code != want {
					t.Fatal(path, w.Code, w.Body.String())
				}
				var result map[string]any
				check(json.Unmarshal(w.Body.Bytes(), &result))
				return result
			}
			if mode == "mixed" {
				// A legacy project can coexist with both metadata schemas.
				check(source.EnsureMetadataSchema())
				check(pg.UpgradeArchiveMetadata(ctx))
			}
			stop := start(false)
			reply := call("POST", "/v1/projects", map[string]string{"UUID": "p"}, 201)
			// Mixed mode captures on the same server that minted the project.
			if mode != "mixed" {
				stop()
			}
			if reply["record_times"] != (mode != "plain") {
				t.Fatal(reply)
			}
			if mode == "plain" {
				mongoReady, e := source.MetadataSchemaReady()
				check(e)
				pgReady, e := pg.ArchiveMetadataReady(ctx)
				check(e)
				if mongoReady || pgReady {
					t.Fatal("legacy schemas upgraded")
				}
				return
			}
			if mode == "fresh" {
				// A restart immediately after the 201 must use the empty existing intake.
				stop = start(true)
			}
			if mode == "mixed" {
				_, active, err := d.ArchiveState("old")
				check(err)
				if active {
					t.Fatal("old project activated")
				}
			}
			_, err = d.SetConsent(op, "p", "synthetic", "capture", true)
			check(err)
			for n := 1; n <= 2; n++ {
				msg := map[string]any{"session_id": "s", "message_id": fmt.Sprint(n), "text": "needle"}
				if n == 2 {
					msg["source_event_time"] = "2026-11-05T10:00:00Z"
				}
				response := call("POST", "/v1/capture", map[string]any{"project": "p", "provider": "synthetic", "source_instance": "i", "messages": []any{msg}}, 200)
				if response["committed"] != float64(1) {
					t.Fatal(response)
				}
			}
			stop()
			stop = start(true)
			defer stop()
			for n := 1; n <= 2; n++ {
				got, found, err := source.LookupEnvelope(archive.Record{Project: "p", SourceInstance: "i", SessionID: "s", MessageID: fmt.Sprint(n)})
				check(err)
				if !found || got.Metadata.Ordinal != int64(n) || got.Metadata.CapturedAt == nil || (got.Metadata.SourceEventTime != nil) != (n == 2) {
					t.Fatal(got)
				}
			}
			grant := call("POST", "/v1/grants", map[string]any{"principal_id": "reader", "kind": "agent", "projects": []string{"p"}, "ops": []string{"archive.query", "search"}, "secret": "synthetic-only"}, 201)
			if grant["epoch"] != float64(1) {
				t.Fatal(grant)
			}
			for n := 0; n < 8; n++ {
				_, err = srv.IndexOnce()
				check(err)
			}
			for field, want := range map[string]int{"conversation_time": 2, "source_event_time": 1} {
				result := call("GET", "/v1/search/query?project=p&q=needle&sort=recent&time_field="+field, nil, 200)
				if hits, ok := result["hits"].([]any); !ok || len(hits) != want {
					t.Fatal(result)
				}
			}
		})
	}
}
