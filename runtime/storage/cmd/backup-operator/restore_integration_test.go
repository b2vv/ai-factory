//go:build integration

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/backup"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/budgetenv"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/ingest"
	"aifactory.local/storage/internal/logical"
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
	var created bytes.Buffer
	if err = run(args(state, secretFile("pg-source", sourcePG), "source", "create"), &created); err != nil {
		t.Fatal("create", err)
	}
	if strings.Contains(created.String(), "warning") || strings.Contains(created.String(), "not_restorable_projects") {
		t.Fatal("create warned about a restorable backup", created.String())
	}

	// Create names the projects that make a restore refuse the backup (archive metadata active), and
	// only them; the backup is still published.
	metaState, metaProject := filepath.Join(dir, "metadata"), project+"-metadata"
	md, err := control.InitializeBudgeted(metaState, cfg)
	if err != nil {
		t.Fatal(err)
	}
	for _, id := range []string{project, metaProject} {
		if err = md.MintProject(op, id, "synthetic"); err != nil {
			t.Fatal(err)
		}
	}
	if err = md.BeginArchiveMigration(op, metaProject, "0123456789abcdef0123456789abcdef"); err != nil {
		t.Fatal(err)
	}
	md.Close()
	created.Reset()
	// The flag package keeps the last value of a repeated flag.
	if err = run(append(args(metaState, secretFile("pg-metadata", sourcePG), "source", "create"), "-name", "metadata.backup", "-projects", project+","+metaProject), &created); err != nil {
		t.Fatal("create with archive metadata active", err)
	}
	var report struct {
		Status, Warning string
		Refused         []string `json:"not_restorable_projects"`
	}
	if err = json.Unmarshal(created.Bytes(), &report); err != nil || report.Status != "published" || report.Warning == "" || len(report.Refused) != 1 || report.Refused[0] != metaProject {
		t.Fatalf("create did not name the project a restore refuses: %s (%v)", created.String(), err)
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
	claimHeld := func(target, collection, nonce, key string) bool {
		conn, err := pgx.Connect(ctx, target)
		if err != nil {
			t.Fatal(err)
		}
		defer conn.Close(ctx)
		var rows int
		if err = conn.QueryRow(ctx, `SELECT count(*) FROM storage_maintenance_claim WHERE nonce = $1 AND op = $2`, nonce, key).Scan(&rows); err != nil {
			t.Fatal(err)
		}
		docs, err := client.Database(db).Collection("storage_maintenance_claims").CountDocuments(ctx, bson.M{"_id": nonce, "op": key})
		if err != nil {
			t.Fatal(err)
		}
		if (rows == 1) != (docs == 1) {
			t.Fatal("claim", nonce, "is in one destination only", rows, docs)
		}
		return rows == 1
	}
	claimDocs := func(key string) int64 {
		n, err := client.Database(db).Collection("storage_maintenance_claims").CountDocuments(ctx, bson.M{"op": key})
		if err != nil {
			t.Fatal(err)
		}
		return n
	}
	// T44 review round 6, R6-2: settlement removes the settling attempt's claims only. The claims of
	// the earlier nonce stay (billed, inert): they could be another state's live proof.
	if claimRows(pgA, keyA) != 1 || claimDocs(keyA) != 1 || !claimHeld(pgA, "a", stale, keyA) || claimHeld(pgA, "a", nonceN, keyA) {
		t.Fatal("the settled restore removed other claims than its own, or kept its own")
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

	// T44 review round 6, R6-1 and R6-2, through the operator. Each scenario uses its own control state
	// with the project's authority and its own empty destinations.
	authorized := func(name string) string {
		s := filepath.Join(dir, name)
		d, err := control.InitializeBudgeted(s, cfg)
		if err != nil {
			t.Fatal(err)
		}
		defer d.Close()
		if err = d.MintProject(op, project, "synthetic"); err != nil {
			t.Fatal(err)
		}
		if _, err = d.SetConsent(op, project, "synthetic", "capture", true); err != nil {
			t.Fatal(err)
		}
		return s
	}
	destination := func(stateDir, collection, target string) (config.Config, string) {
		c := cfg
		c.MongoEnabled, c.MongoURI, c.MongoDB, c.MongoCollection = true, uri, db, collection
		c.PostgresEnabled, c.PostgresDSN = true, target
		store, err := workflow.OpenPostgresForMaintenance(ctx, target)
		if err != nil {
			t.Fatal(err)
		}
		defer store.Close()
		id, err := store.DestinationIdentity(ctx)
		if err != nil {
			t.Fatal(err)
		}
		key, err := restoreKey(digest, uri, db, collection, target, id)
		if err != nil {
			t.Fatal(err)
		}
		return c, key
	}
	inLedger := func(stateDir string, c config.Config, f func(*budget.Ledger) error) []budget.Intent {
		env, err := budgetenv.OpenOffline(stateDir, &c)
		if err != nil {
			t.Fatal(err)
		}
		defer env.Close()
		if f != nil {
			if err = f(env.Ledger); err != nil {
				t.Fatal(err)
			}
		}
		return env.Ledger.Snapshot().Pending
	}
	// plan is what a restore of the backup into empty destinations of stateDir plans before claims:
	// its rows and the schema and journal allowance (as the operator computes them).
	plan := func(stateDir string) int64 {
		d, err := control.Open(stateDir)
		if err != nil {
			t.Fatal(err)
		}
		defer d.Close()
		f, err := os.Open(filepath.Join(backups, "s.backup"))
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		var planned int64
		if err = backup.ForEachRestored(d, f, time.Now(), func(string) {}, func(r archive.Record) { planned += archive.ReservationBytes(r) }); err != nil {
			t.Fatal(err)
		}
		rows, err := workflow.ReservationBytes(project, []workflow.Task{{ID: "task", Version: 1, Fields: map[string]string{"status": "pending"}}})
		if err != nil {
			t.Fatal(err)
		}
		growth, leftover, err := ingest.RestoreJournalBytes(filepath.Join(stateDir, "ingest", "wal"))
		if err != nil {
			t.Fatal(err)
		}
		allowance := backup.RestoreSchemaAllowance + growth - leftover
		if allowance < 0 {
			allowance = 0
		}
		return planned + rows + allowance
	}
	// atExactCap sets the live cap so that the usage measured now plus a fresh restore's plan (rows,
	// allowance and its two claims) fills it exactly, and reserves that plan, as a fresh attempt
	// admitted at the exact cap leaves its intent.
	atExactCap := func(stateDir string, c config.Config, key string) {
		fresh := plan(stateDir) + 2*logical.ClaimBytes
		inLedger(stateDir, c, func(l *budget.Ledger) error {
			if err := l.Refresh(); err != nil {
				return err
			}
			snap := l.Snapshot()
			var used int64
			for _, v := range snap.Components {
				used += v
			}
			if err := l.Configure(budget.Policy{LiveCap: used + fresh, Headroom: 0, WALCap: snap.Policy.WALCap}); err != nil {
				return err
			}
			return l.Reserve(budget.Evidence{Kind: "restore", KeyHash: key}, fresh)
		})
	}
	archiveClaim := func(collection, nonce, key string) {
		s, err := archive.OpenMongoForBudget(ctx, uri, db, collection)
		if err != nil {
			t.Fatal(err)
		}
		defer s.Close()
		if err = s.Claim(nonce, key); err != nil {
			t.Fatal(err)
		}
	}
	workflowClaim := func(target, nonce, key string) {
		s, err := workflow.OpenPostgresForMaintenance(ctx, target)
		if err != nil {
			t.Fatal(err)
		}
		defer s.Close()
		if err = s.Claim(ctx, nonce, key); err != nil {
			t.Fatal(err)
		}
	}
	stageIn := func(stateDir string, c config.Config, key string, stages ...string) {
		inLedger(stateDir, c, func(l *budget.Ledger) error {
			for _, st := range stages {
				if err := l.Advance(budget.Evidence{Kind: "restore", KeyHash: key}, st); err != nil {
					return err
				}
			}
			return nil
		})
	}
	settled := func(label, stateDir string, c config.Config) {
		if p := inLedger(stateDir, c, nil); len(p) != 0 {
			t.Fatal(label, "intent not finished", p)
		}
	}

	// R6-1 (a): the attempt claimed both destinations and recorded claimed:N at the exact cap, then
	// stopped before the marker or any row. Both claims are already counted in usage; the retry writes
	// no claim, reserves none, and finishes.
	stateE, pgE := authorized("exact-claimed"), schemaDSN(fmt.Sprintf("t44_e_%d", stamp))
	cfgE, keyE := destination(stateE, "e", pgE)
	atExactCap(stateE, cfgE, keyE)
	nE := nonce()
	stageIn(stateE, cfgE, keyE, control.ClaimingStage(nE))
	archiveClaim("e", nE, keyE)
	workflowClaim(pgE, nE, keyE)
	stageIn(stateE, cfgE, keyE, control.ClaimedStage(nE))
	out.Reset()
	if err = run(args(stateE, secretFile("pg-e", pgE), "e", "restore"), &out); err != nil {
		t.Fatal("a claimed retry at the exact cap was refused", err, out.String())
	}
	settled("claimed retry at the exact cap", stateE, cfgE)
	if claimHeld(pgE, "e", nE, keyE) {
		t.Fatal("the settled restore kept its claims")
	}

	// R6-1 (b): the attempt recorded claiming:N and claimed the archive only, at the exact cap. The retry
	// credits the claim it finds, removes it, claims both destinations under a new nonce, and finishes
	// (round 7: a nonce is never published by two admissions).
	stateF, pgF := authorized("exact-claiming"), schemaDSN(fmt.Sprintf("t44_f_%d", stamp))
	cfgF, keyF := destination(stateF, "f", pgF)
	atExactCap(stateF, cfgF, keyF)
	nF := nonce()
	stageIn(stateF, cfgF, keyF, control.ClaimingStage(nF))
	archiveClaim("f", nF, keyF)
	out.Reset()
	if err = run(args(stateF, secretFile("pg-f", pgF), "f", "restore"), &out); err != nil {
		t.Fatal("a claiming retry with one claim present at the exact cap was refused", err, out.String())
	}
	settled("claiming retry at the exact cap", stateF, cfgF)
	if claimRows(pgF, keyF) != 0 || claimDocs(keyF) != 0 {
		t.Fatal("the settled restore left claims of its attempt")
	}

	// Round 7: the attempt recorded claiming:N and wrote claim N into both destinations, then stopped
	// before claimed:N. Its retry must not carry N forward: N could also sit on destinations the
	// interrupted attempt reached, so it must never become the proof of the retry. The retry removes N
	// here, claims under a new nonce and finishes; at the exact cap both found claims are credited.
	stateH, pgH := authorized("claiming-both"), schemaDSN(fmt.Sprintf("t44_h_%d", stamp))
	cfgH, keyH := destination(stateH, "h", pgH)
	atExactCap(stateH, cfgH, keyH)
	nH := nonce()
	stageIn(stateH, cfgH, keyH, control.ClaimingStage(nH))
	archiveClaim("h", nH, keyH)
	workflowClaim(pgH, nH, keyH)
	out.Reset()
	if err = run(args(stateH, secretFile("pg-h", pgH), "h", "restore"), &out); err != nil {
		t.Fatal("a claiming retry with both claims present at the exact cap was refused", err, out.String())
	}
	settled("claiming retry with both claims", stateH, cfgH)
	if claimHeld(pgH, "h", nH, keyH) || claimRows(pgH, keyH) != 0 || claimDocs(keyH) != 0 {
		t.Fatal("the retry kept the interrupted attempt's nonce or its own claims")
	}

	// R6-2: state G1's restore holds claim N in both destinations (claimed:N) and stopped before any
	// row. A restore of the same backup into the same destinations from state G2 finds them empty and
	// finishes with its own nonce; its cleanup must leave N. Once the destinations are emptied again,
	// G1's retry still proves N and finishes.
	stateG1, stateG2, pgG := authorized("g1"), authorized("g2"), schemaDSN(fmt.Sprintf("t44_g_%d", stamp))
	cfgG, keyG := destination(stateG1, "g", pgG)
	inLedger(stateG1, cfgG, func(l *budget.Ledger) error {
		return l.Reserve(budget.Evidence{Kind: "restore", KeyHash: keyG}, 8<<20)
	})
	nG := nonce()
	stageIn(stateG1, cfgG, keyG, control.ClaimingStage(nG))
	archiveClaim("g", nG, keyG)
	workflowClaim(pgG, nG, keyG)
	stageIn(stateG1, cfgG, keyG, control.ClaimedStage(nG))
	out.Reset()
	if err = run(args(stateG2, secretFile("pg-g2", pgG), "g", "restore"), &out); err != nil {
		t.Fatal("the second state's restore", err, out.String())
	}
	settled("second state's restore", stateG2, cfgG)
	if !claimHeld(pgG, "g", nG, keyG) || claimRows(pgG, keyG) != 1 || claimDocs(keyG) != 1 {
		t.Fatal("another state's settlement removed this state's live claim, or kept its own")
	}
	if err = client.Database(db).Collection("g").Drop(ctx); err != nil {
		t.Fatal(err)
	}
	conn, err := pgx.Connect(ctx, pgG)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = conn.Exec(ctx, `DELETE FROM workflow_tasks`); err != nil {
		t.Fatal(err)
	}
	conn.Close(ctx)
	out.Reset()
	if err = run(args(stateG1, secretFile("pg-g1", pgG), "g", "restore"), &out); err != nil {
		t.Fatal("the first state's claimed retry lost its proof", err, out.String())
	}
	settled("first state's retry", stateG1, cfgG)
	if claimRows(pgG, keyG) != 0 || claimDocs(keyG) != 0 {
		t.Fatal("the settled restore kept its claims")
	}
}
