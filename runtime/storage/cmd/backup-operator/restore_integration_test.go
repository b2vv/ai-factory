//go:build integration

package main

import (
	"bytes"
	"context"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/budgetenv"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/registry"
	"aifactory.local/storage/internal/workflow"
	"github.com/jackc/pgx/v5"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

// T44 S4 (review round 2, findings 1 and 2) on real databases:
//   - a valid snapshot refused by the preflight (here: the project has no current authority) leaves an
//     unprovisioned Mongo collection and PostgreSQL schema exactly as they were, and writes no
//     archive-only marker;
//   - a partial restore into target A cannot be resumed or finished by a rerun into target B; the
//     rerun into A (emptied) finishes it.
func TestRestorePreflightAndDestinationBinding(t *testing.T) {
	dsn, uri := os.Getenv("PG_DSN"), os.Getenv("MONGO_URI")
	if dsn == "" || uri == "" {
		t.Skip("BLOCKED: real PG and Mongo required")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	stamp := time.Now().UnixNano()
	dir := t.TempDir()
	secretFile := func(name, value string) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte(value), 0600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	schemaDSN := func(schema string) string {
		admin, err := pgx.Connect(ctx, dsn)
		if err != nil {
			t.Fatal(err)
		}
		quoted := pgx.Identifier{schema}.Sanitize()
		if _, err = admin.Exec(ctx, "CREATE SCHEMA "+quoted); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() {
			admin.Exec(context.Background(), "DROP SCHEMA "+quoted+" CASCADE")
			admin.Close(context.Background())
		})
		u, err := url.Parse(dsn)
		if err != nil {
			t.Fatal(err)
		}
		q := u.Query()
		q.Set("search_path", schema)
		u.RawQuery = q.Encode()
		return u.String()
	}
	client, err := mongo.Connect(ctx, options.Client().ApplyURI(uri))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { client.Disconnect(context.Background()) }) // runs after the drop below
	db := fmt.Sprintf("t44_%d", stamp)
	t.Cleanup(func() {
		if err := client.Database(db).Drop(context.Background()); err != nil {
			t.Error("drop test database", err)
		}
	})
	collections := func() []string {
		names, err := client.Database(db).ListCollectionNames(ctx, bson.M{})
		if err != nil {
			t.Fatal(err)
		}
		return names
	}
	tables := func(target string) int {
		conn, err := pgx.Connect(ctx, target)
		if err != nil {
			t.Fatal(err)
		}
		defer conn.Close(ctx)
		var n int
		if err = conn.QueryRow(ctx, `SELECT count(*) FROM pg_tables WHERE schemaname = current_schema()`).Scan(&n); err != nil {
			t.Fatal(err)
		}
		return n
	}

	// Source: a project with records and a task, backed up by the operator itself.
	project := fmt.Sprintf("t44-%d", stamp)
	sourcePG := schemaDSN(fmt.Sprintf("t44_source_%d", stamp))
	pg, err := workflow.OpenPostgres(ctx, sourcePG)
	if err != nil {
		t.Fatal(err)
	}
	defer pg.Close()
	source, err := archive.OpenMongo(ctx, uri, db, "source")
	if err != nil {
		t.Fatal(err)
	}
	defer source.Close()
	state := filepath.Join(dir, "control")
	cfg := config.Default()
	cfg.FreeHeadroom = 0
	d, err := control.InitializeBudgeted(state, cfg)
	if err != nil {
		t.Fatal(err)
	}
	op := registry.Principal{ID: "op", Kind: registry.Operator}
	if err = d.MintProject(op, project, "synthetic"); err != nil {
		t.Fatal(err)
	}
	if _, err = d.SetConsent(op, project, "synthetic", "capture", true); err != nil {
		t.Fatal(err)
	}
	d.Close()
	for n := 1; n <= 3; n++ {
		if err = source.Put(archive.Record{Project: project, Provider: "synthetic", SourceInstance: "fixture", SessionID: "s", MessageID: fmt.Sprint(n), Seq: n, Text: "synthetic", ConsentEpoch: 1}); err != nil {
			t.Fatal(err)
		}
	}
	if err = pg.CAS(project, workflow.Task{ID: "task", Version: 1, Fields: map[string]string{"status": "pending"}}, 0); err != nil {
		t.Fatal(err)
	}
	backups, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil || os.Chmod(backups, 0700) != nil {
		t.Fatal(err)
	}
	mongoFile := secretFile("mongo", uri)
	args := func(stateDir, pgFile, collection, mode string) []string {
		return []string{"-mode", mode, "-state", stateDir, "-directory", backups, "-name", "s.backup", "-exclusive-window", "-free-headroom", "0",
			"-mongo-uri-file", mongoFile, "-pg-dsn-file", pgFile, "-mongo-db", db, "-mongo-collection", collection, "-projects", project}
	}
	if err = run(args(state, secretFile("pg-source", sourcePG), "source", "create"), &bytes.Buffer{}); err != nil {
		t.Fatal("create", err)
	}

	// Finding 1: refused preflight on unprovisioned targets writes nothing at all.
	stranger := filepath.Join(dir, "stranger")
	sd, err := control.InitializeBudgeted(stranger, cfg) // no authority for the project
	if err != nil {
		t.Fatal(err)
	}
	sd.Close()
	emptyPG := schemaDSN(fmt.Sprintf("t44_empty_%d", stamp))
	var out bytes.Buffer
	err = run(args(stranger, secretFile("pg-empty", emptyPG), "unprovisioned", "restore"), &out)
	if err == nil || !strings.Contains(out.String(), "refused_before_any_database_write") {
		t.Fatalf("restore without authority: %v %s", err, out.String())
	}
	for _, c := range collections() {
		if c == "unprovisioned" {
			t.Fatal("refused restore created the Mongo collection or its indexes")
		}
	}
	if n := tables(emptyPG); n != 0 {
		t.Fatal("refused restore applied migrations:", n, "tables")
	}
	if _, err = os.Stat(filepath.Join(stranger, "ingest", "wal.archive-only")); !os.IsNotExist(err) {
		t.Fatal("refused restore wrote the archive-only marker", err)
	}

	// Finding 2: a pending restore into A is bound to A.
	pgA, pgB := schemaDSN(fmt.Sprintf("t44_a_%d", stamp)), schemaDSN(fmt.Sprintf("t44_b_%d", stamp))
	raw, err := os.ReadFile(filepath.Join(backups, "s.backup"))
	if err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(filepath.Join(backups, "s.backup"))
	if err != nil {
		t.Fatal(err)
	}
	digest, err := fileDigest(f)
	f.Close()
	if err != nil || len(raw) == 0 {
		t.Fatal(err)
	}
	pgAStore, err := workflow.OpenPostgresForMaintenance(ctx, pgA)
	if err != nil {
		t.Fatal(err)
	}
	destA, err := pgAStore.DestinationIdentity(ctx)
	pgAStore.Close()
	if err != nil {
		t.Fatal(err)
	}
	keyA, err := restoreKey(digest, uri, db, "a", pgA, destA)
	if err != nil {
		t.Fatal(err)
	}
	envCfg := cfg
	envCfg.MongoEnabled, envCfg.MongoURI, envCfg.MongoDB, envCfg.MongoCollection = true, uri, db, "a"
	envCfg.PostgresEnabled, envCfg.PostgresDSN = true, pgA
	env, err := budgetenv.OpenOffline(state, &envCfg)
	if err != nil {
		t.Fatal(err)
	}
	// As a partial restore into A leaves it: the plan (rows plus the schema allowance) fits 8 MiB.
	if err = env.Ledger.Reserve(budget.Evidence{Kind: "restore", KeyHash: keyA}, 8<<20); err != nil {
		t.Fatal(err)
	}
	env.Close()
	out.Reset()
	if err = run(args(state, secretFile("pg-b", pgB), "b", "restore"), &out); err == nil {
		t.Fatal("a rerun into other databases resumed the restore of A", out.String())
	}
	// Only the PostgreSQL destination differs (review round 2): still another operation.
	out.Reset()
	if err = run(args(state, secretFile("pg-b2", pgB), "a", "restore"), &out); err == nil {
		t.Fatal("a rerun into another PostgreSQL schema resumed the restore of A", out.String())
	}
	for _, name := range collections() {
		if name == "b" {
			t.Fatal("refused rerun wrote target B")
		}
	}
	if n := tables(pgB); n != 0 {
		t.Fatal("refused rerun migrated target B")
	}
	// T44 review rounds 4 and 5: once the restore records that attempt N claimed its destinations
	// (stage claimed:N), a retry must find claim N in both. A deployment without it (here A before any
	// claim, as another deployment behind the same endpoint would be) is refused before anything is
	// written.
	nonce := func() string {
		n, err := control.NewClaimNonce()
		if err != nil {
			t.Fatal(err)
		}
		return n
	}
	advance := func(key, stage string) {
		env, err := budgetenv.OpenOffline(state, &envCfg)
		if err != nil {
			t.Fatal(err)
		}
		defer env.Close()
		if err = env.Ledger.Advance(budget.Evidence{Kind: "restore", KeyHash: key}, stage); err != nil {
			t.Fatal(err)
		}
	}
	nonceN := nonce()
	advance(keyA, control.ClaimedStage(nonceN))
	out.Reset()
	if err = run(args(state, secretFile("pg-a-unclaimed", pgA), "a", "restore"), &out); err == nil || !strings.Contains(err.Error(), "claim") {
		t.Fatal("a claimed restore resumed on a deployment without its claim", err, out.String())
	}
	claimA, err := workflow.OpenPostgresForMaintenance(ctx, pgA)
	if err != nil {
		t.Fatal(err)
	}
	defer claimA.Close()
	archiveA, err := archive.OpenMongoForBudget(ctx, uri, db, "a")
	if err != nil {
		t.Fatal(err)
	}
	defer archiveA.Close()
	// R5-4: claims of an earlier attempt of the same restore (another nonce) prove nothing for this one.
	stale := nonce()
	if err = claimA.Claim(ctx, stale, keyA); err != nil {
		t.Fatal(err)
	}
	if err = archiveA.Claim(stale, keyA); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if err = run(args(state, secretFile("pg-a-stale", pgA), "a", "restore"), &out); err == nil || !strings.Contains(err.Error(), "claim") {
		t.Fatal("an earlier attempt's claims satisfied this attempt", err, out.String())
	}
	if err = claimA.Claim(ctx, nonceN, keyA); err != nil {
		t.Fatal(err)
	}
	if err = archiveA.Claim(nonceN, keyA); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if err = run(args(state, secretFile("pg-a", pgA), "a", "restore"), &out); err != nil {
		t.Fatal("rerun into A", err, out.String())
	}
	claimRows := func(target, key string) int {
		conn, err := pgx.Connect(ctx, target)
		if err != nil {
			t.Fatal(err)
		}
		defer conn.Close(ctx)
		var n int
		if err = conn.QueryRow(ctx, `SELECT count(*) FROM storage_maintenance_claim WHERE op = $1`, key).Scan(&n); err != nil {
			t.Fatal(err)
		}
		return n
	}
	claimDocs := func(key string) int64 {
		n, err := client.Database(db).Collection("storage_maintenance_claims").CountDocuments(ctx, bson.M{"op": key})
		if err != nil {
			t.Fatal(err)
		}
		return n
	}
	if claimRows(pgA, keyA) != 0 || claimDocs(keyA) != 0 {
		t.Fatal("the settled restore left claims of its attempts")
	}
	env, err = budgetenv.OpenOffline(state, &envCfg)
	if err != nil {
		t.Fatal(err)
	}
	if p := env.Ledger.Snapshot().Pending; len(p) != 0 {
		t.Fatal("restore intent for A not finished", p)
	}
	env.Close()

	// R5-3: an attempt interrupted after its first claim and before the claimed stage (stage
	// claiming:M, claim M left in one destination) wrote nothing but that claim. Its retry is admitted
	// again from scratch (emptiness and capacity) with a new nonce, settles, and removes every claim.
	pgC := schemaDSN(fmt.Sprintf("t44_c_%d", stamp))
	pgCStore, err := workflow.OpenPostgresForMaintenance(ctx, pgC)
	if err != nil {
		t.Fatal(err)
	}
	destC, err := pgCStore.DestinationIdentity(ctx)
	if err != nil {
		t.Fatal(err)
	}
	keyC, err := restoreKey(digest, uri, db, "c", pgC, destC)
	if err != nil {
		t.Fatal(err)
	}
	envCfg.MongoCollection, envCfg.PostgresDSN = "c", pgC
	if env, err = budgetenv.OpenOffline(state, &envCfg); err != nil {
		t.Fatal(err)
	}
	if err = env.Ledger.Reserve(budget.Evidence{Kind: "restore", KeyHash: keyC}, 8<<20); err != nil {
		t.Fatal(err)
	}
	env.Close()
	nonceM := nonce()
	advance(keyC, control.ClaimingStage(nonceM))
	if err = pgCStore.Claim(ctx, nonceM, keyC); err != nil {
		t.Fatal(err)
	}
	pgCStore.Close()
	out.Reset()
	if err = run(args(state, secretFile("pg-c", pgC), "c", "restore"), &out); err != nil {
		t.Fatal("a pre-claimed interruption did not restart and settle", err, out.String())
	}
	if claimRows(pgC, keyC) != 0 || claimDocs(keyC) != 0 {
		t.Fatal("the settled restore left claims of its attempts")
	}
	if env, err = budgetenv.OpenOffline(state, &envCfg); err != nil {
		t.Fatal(err)
	}
	defer env.Close()
	if p := env.Ledger.Snapshot().Pending; len(p) != 0 {
		t.Fatal("restore intent for C not finished", p)
	}
}
