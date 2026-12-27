//go:build integration

package maintenance

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/authz"
	"aifactory.local/storage/internal/backup"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/budgetenv"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/documents"
	"aifactory.local/storage/internal/logical"
	"aifactory.local/storage/internal/registry"
	"aifactory.local/storage/internal/search"
	"aifactory.local/storage/internal/workflow"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/jackc/pgx/v5"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func isolatedDSN(t *testing.T) string {
	t.Helper()
	dsn := os.Getenv("PG_DSN")
	if dsn == "" {
		t.Skip("BLOCKED: synthetic PostgreSQL required")
	}
	ctx := context.Background()
	admin, e := pgx.Connect(ctx, dsn)
	if e != nil {
		t.Fatal(e)
	}
	schema := fmt.Sprintf("b5_synthetic_%d", time.Now().UnixNano())
	quoted := pgx.Identifier{schema}.Sanitize()
	if _, e = admin.Exec(ctx, "CREATE SCHEMA "+quoted); e != nil {
		admin.Close(ctx)
		t.Fatal(e)
	}
	t.Cleanup(func() {
		_, e := admin.Exec(context.Background(), "DROP SCHEMA "+quoted+" CASCADE")
		admin.Close(context.Background())
		if e != nil {
			t.Error(e)
		}
	})
	u, e := url.Parse(dsn)
	if e != nil {
		t.Fatal(e)
	}
	q := u.Query()
	q.Set("search_path", schema)
	u.RawQuery = q.Encode()
	return u.String()
}

// T43 S5 enabled this executable round trip; T44 re-enables it with the workflow rollback.
func TestB5ExecutableRefusesUnsafeThenVerifiedRoundTrip(t *testing.T) {
	dsn := isolatedDSN(t)
	ctx := context.Background()
	pg, e := workflow.OpenPostgres(ctx, dsn)
	if e != nil {
		t.Fatal(e)
	}
	defer func() { pg.Close() }()
	dir := t.TempDir()
	state := filepath.Join(dir, "control")
	cfg := config.Default()
	cfg.FreeHeadroom = 0
	d, e := control.InitializeBudgeted(state, cfg) // T43 S7: the rollback charges the shared ledger
	if e != nil {
		t.Fatal(e)
	}
	defer func() { d.Close() }()
	op := registry.Principal{ID: "op", Kind: registry.Operator}
	for _, p := range []string{"a", "b"} {
		if e = d.MintProject(op, p, p); e != nil {
			t.Fatal(e)
		}
	}
	if e = d.IssueGrant(op, registry.Grant{PrincipalID: "agent", Kind: registry.Agent, Projects: map[string]bool{"a": true, "b": true}, Ops: map[registry.Op]bool{registry.OpWorkflowWrite: true}, Secret: "synthetic"}); e != nil {
		t.Fatal(e)
	}
	doc := filepath.Join(dir, "a.md")
	raw, e := workflow.Document([]workflow.Task{{ID: "task", Version: 1, Fields: map[string]string{"status": "pending"}}})
	if e != nil {
		t.Fatal(e)
	}
	if e = os.WriteFile(doc, raw, 0600); e != nil {
		t.Fatal(e)
	}
	receipt, e := workflow.Cutover(d, pg, op, "a", doc, Revision(raw), registry.OwnerPostgres)
	if e != nil {
		t.Fatal(e)
	}
	if e = workflow.New(d.Registry(), pg).Write("a", "task", 1, receipt.NewEpoch, map[string]string{"status": "done"}); e != nil {
		t.Fatal(e)
	}
	mem := archive.NewMemStore()
	var stale bytes.Buffer
	if e = backup.Create(d, op, mem, pg, []string{"a"}, &stale); e != nil {
		t.Fatal(e)
	}
	sources := map[string]Source{"a": {Path: doc, Revision: Revision(raw)}}
	// Even a readable complete export is not an authority transfer.
	tasks, e := pg.Snapshot("a")
	if e != nil {
		t.Fatal(e)
	}
	raw, e = workflow.Document(tasks)
	if e != nil {
		t.Fatal(e)
	}
	if e = os.WriteFile(doc, raw, 0600); e != nil {
		t.Fatal(e)
	}
	sources["a"] = Source{Path: doc, Revision: Revision(raw)}
	if e = RollbackWorkflowV1(ctx, d, pg, op, bytes.NewReader(stale.Bytes()), sources, true); e == nil {
		t.Fatal("PG-owned data dropped after export-only")
	}
	if _, e = workflow.Cutover(d, pg, op, "a", doc, Revision(raw), registry.OwnerMarkdown); e != nil {
		t.Fatal(e)
	}
	d.Close()
	d, e = control.Open(state)
	if e != nil {
		t.Fatal(e)
	}
	tok := authz.Token{PrincipalID: "agent", Kind: registry.Agent, Epoch: 1, Secret: "synthetic"}
	if e = authz.Authorize(d.Registry(), tok, "a", registry.OpWorkflowWrite); e == nil {
		t.Fatal("A grant not revoked")
	}
	if e = authz.Authorize(d.Registry(), tok, "b", registry.OpWorkflowWrite); e != nil {
		t.Fatal("B disrupted", e)
	}
	raw, e = os.ReadFile(doc)
	if e != nil {
		t.Fatal(e)
	}
	sources["a"] = Source{Path: doc, Revision: Revision(raw)}
	idx, e := search.Open(ctx, dsn)
	if e != nil {
		t.Fatal(e)
	}
	defer idx.Close()
	if _, e = d.SetConsent(op, "a", "synthetic", "capture", true); e != nil {
		t.Fatal(e)
	}
	archived := archive.Record{Project: "a", Provider: "synthetic", SourceInstance: "i", SessionID: "s", MessageID: "m", Text: "backed source", ConsentEpoch: 1}
	if e = mem.Put(archived); e != nil {
		t.Fatal(e)
	}
	if e = idx.Put(archived); e != nil {
		t.Fatal(e)
	}
	body := []byte("<!-- factory-document-id: \"doc\" -->\n# Synthetic document\n")
	if e = os.WriteFile(filepath.Join(dir, "source.md"), body, 0600); e != nil {
		t.Fatal(e)
	}
	ledgerRevision, e := documents.Update(dir, "ledger.md", "doc", "source.md", "", false)
	if e != nil {
		t.Fatal(e)
	}
	if e = idx.ReplaceDocuments("a", dir, "ledger.md", ledgerRevision); e != nil {
		t.Fatal(e)
	}
	var good bytes.Buffer
	if e = backup.CreateStream(d, op, mem, pg, []string{"a"}, &good); e != nil {
		t.Fatal(e)
	}
	corruptedIndex := archived
	corruptedIndex.Text = "not in backup"
	if e = idx.Put(corruptedIndex); e != nil {
		t.Fatal(e)
	}
	if e = RollbackWorkflowV1(ctx, d, pg, op, bytes.NewReader(good.Bytes()), sources, true); e == nil {
		t.Fatal("index source mismatch dropped")
	}
	if e = idx.Put(archived); e != nil {
		t.Fatal(e)
	}
	for label, attempt := range map[string]func() error{
		"stale backup":            func() error { return RollbackWorkflowV1(ctx, d, pg, op, bytes.NewReader(stale.Bytes()), sources, true) },
		"missing acknowledgement": func() error { return RollbackWorkflowV1(ctx, d, pg, op, bytes.NewReader(good.Bytes()), sources, false) },
		"corrupt backup":          func() error { return RollbackWorkflowV1(ctx, d, pg, op, bytes.NewReader([]byte(`{}`)), sources, true) },
		"missing source":          func() error { return RollbackWorkflowV1(ctx, d, pg, op, bytes.NewReader(good.Bytes()), nil, true) },
	} {
		if e = attempt(); e == nil {
			t.Fatal("unsafe rollback accepted", label)
		}
		if _, found, e := pg.Get("a", "task"); e != nil || !found {
			t.Fatal("failed gate changed table", label, e)
		}
	}
	conn, e := pgx.Connect(ctx, dsn)
	if e != nil {
		t.Fatal(e)
	}
	defer conn.Close(ctx)
	if _, e = conn.Exec(ctx, `ALTER TABLE workflow_tasks ADD COLUMN unreviewed text`); e != nil {
		t.Fatal(e)
	}
	if e = RollbackWorkflowV1(ctx, d, pg, op, bytes.NewReader(good.Bytes()), sources, true); e == nil {
		t.Fatal("unreviewed table shape dropped")
	}
	if _, e = conn.Exec(ctx, `ALTER TABLE workflow_tasks DROP COLUMN unreviewed`); e != nil {
		t.Fatal(e)
	}
	// The verified rows, to put back before each recovery window below.
	verified, e := pg.Snapshot("a")
	if e != nil || len(verified) == 0 {
		t.Fatal("verified rows", verified, e)
	}
	binary := filepath.Join(dir, "migration-operator")
	if out, e := exec.Command("go", "build", "-o", binary, "../../cmd/migration-operator").CombinedOutput(); e != nil {
		t.Fatalf("build %v %s", e, out)
	}
	sourceJSON, e := json.Marshal(sources)
	if e != nil {
		t.Fatal(e)
	}
	for name, data := range map[string][]byte{"dsn": []byte(dsn), "sources": sourceJSON, "backup": good.Bytes()} {
		if e = os.WriteFile(filepath.Join(dir, name), data, 0600); e != nil {
			t.Fatal(e)
		}
	}
	d.Close()
	args := []string{"-state", state, "-pg-dsn-file", filepath.Join(dir, "dsn"), "-backup-file", filepath.Join(dir, "backup"), "-sources-file", filepath.Join(dir, "sources"), "-to", "0", "-exclusive-window"}
	if e = exec.Command(binary, args...).Run(); e == nil {
		t.Fatal("executable bypassed acknowledgement")
	}
	if out, e := exec.Command(binary, append(args, "-ack-derived-data-removal")...).CombinedOutput(); e != nil {
		t.Fatalf("verified rollback: %v %s", e, out)
	}
	var count int
	if e = conn.QueryRow(ctx, `SELECT count(*) FROM schema_migrations`).Scan(&count); e != nil || count != 0 {
		t.Fatal(count, e)
	}
	var relation *string
	if e = conn.QueryRow(ctx, `SELECT to_regclass('workflow_tasks')::text`).Scan(&relation); e != nil || relation != nil {
		t.Fatal(relation, e)
	}
	// Repeating the command must refuse, never auto-migrate schema up before down.
	if e = exec.Command(binary, append(args, "-ack-derived-data-removal")...).Run(); e == nil {
		t.Fatal("repeated down implicitly migrated")
	}
	// T44 S2, review N5/N3 and rounds 4 and 5 (R5-3, R5-12): the windows of the claim protocol, each
	// arranged on the reviewed pre-rollback layout with the verified rows. The intent is bound to the
	// whole backup file, the sources and the destination; its stage carries the attempt's nonce.
	{
		reset := func() {
			t.Helper()
			s, e := workflow.OpenPostgres(ctx, dsn) // the server's up-migrations, back to schema 2
			if e != nil {
				t.Fatal(e)
			}
			defer s.Close()
			if e = s.Replace("a", verified); e != nil {
				t.Fatal(e)
			}
		}
		reset()
		pg2, e := workflow.OpenPostgresForMaintenance(ctx, dsn)
		if e != nil {
			t.Fatal(e)
		}
		defer pg2.Close()
		destination, e := pg2.DestinationIdentity(ctx)
		if e != nil {
			t.Fatal(e)
		}
		digest, e := readerDigest(bytes.NewReader(good.Bytes()))
		if e != nil {
			t.Fatal(e)
		}
		key, e := rollbackKey(digest, sources, destination)
		if e != nil {
			t.Fatal(e)
		}
		envCfg := config.Default()
		envCfg.FreeHeadroom = 0
		envCfg.PostgresEnabled, envCfg.PostgresDSN = true, dsn
		ledger := func(f func(*budget.Ledger) error) []budget.Intent {
			t.Helper()
			env, e := budgetenv.OpenOffline(state, &envCfg)
			if e != nil {
				t.Fatal(e)
			}
			defer env.Close()
			if f != nil {
				if e = f(env.Ledger); e != nil {
					t.Fatal(e)
				}
			}
			return env.Ledger.Snapshot().Pending
		}
		evidence := budget.Evidence{Kind: "rollback", KeyHash: key}
		stage := func(stages ...string) {
			ledger(func(l *budget.Ledger) error {
				if e := l.Reserve(evidence, logical.ClaimBytes); e != nil {
					return e
				}
				for _, s := range stages {
					if e := l.Advance(evidence, s); e != nil {
						return e
					}
				}
				return nil
			})
		}
		release := func() {
			ledger(func(l *budget.Ledger) error {
				if e := l.Resume(l.Snapshot().Pending[0].Evidence); e != nil {
					return e
				}
				return l.Finish()
			})
		}
		nonce := func() string {
			n, e := control.NewClaimNonce()
			if e != nil {
				t.Fatal(e)
			}
			return n
		}
		claims := func() int {
			var n int
			if e := conn.QueryRow(ctx, `SELECT count(*) FROM storage_maintenance_claim WHERE op = $1`, key).Scan(&n); e != nil {
				t.Fatal(e)
			}
			return n
		}
		rolledBack := func() bool {
			var relation *string
			if e := conn.QueryRow(ctx, `SELECT to_regclass('workflow_tasks')::text`).Scan(&relation); e != nil {
				t.Fatal(e)
			}
			return relation == nil
		}
		accept := func(map[string][]workflow.Task) error { return nil }
		acceptIndex := func([]workflow.DerivedIndexRecord, []workflow.DerivedDocumentRecord) error { return nil }
		operator := func() ([]byte, error) {
			return exec.Command(binary, append(args, "-ack-derived-data-removal")...).CombinedOutput()
		}

		// Round 4: a pending intent that never recorded the claimed stage, on a rolled-back layout. No
		// attempt of this rollback ran the down migration there, so the layout is another deployment's
		// or another rollback's: refused, and the guard stays.
		stage()
		if e = pg2.RollbackInitialWithIndex(ctx, accept, acceptIndex); e != nil {
			t.Fatal("simulated foreign rollback", e)
		}
		if out, e := operator(); e == nil || !strings.Contains(string(out), "claim") {
			t.Fatalf("a rolled-back layout without this rollback's claim settled the intent: %v %s", e, out)
		}
		if p := ledger(nil); len(p) != 1 {
			t.Fatal("the guard was released on an unclaimed destination", p)
		}
		release()

		// (a) Claim N committed, the ledger still at claiming:N: nothing but the claim was written, so
		// the retry is admitted again (pre-down layout, capacity), keeps N, rolls back and settles, and
		// its claim goes. Round 6, R6-1: the attempt was admitted at exactly the live cap, so the claim
		// row it committed is the last byte that fits. The retry reserves no second claim (claim N is
		// already counted in usage) and is not stranded.
		reset()
		var policy budget.Policy
		ledger(func(l *budget.Ledger) error {
			if e := l.Refresh(); e != nil {
				return e
			}
			snap := l.Snapshot()
			policy = snap.Policy
			var used int64
			for _, v := range snap.Components {
				used += v
			}
			return l.Configure(budget.Policy{LiveCap: used + logical.ClaimBytes, Headroom: policy.Headroom, WALCap: policy.WALCap})
		})
		n := nonce()
		stage(control.ClaimingStage(n))
		if e = pg2.Claim(ctx, n, key); e != nil {
			t.Fatal(e)
		}
		if out, e := operator(); e != nil {
			t.Fatalf("retry after a claim without its stage, at the exact cap: %v %s", e, out)
		}
		if p := ledger(nil); len(p) != 0 || !rolledBack() || claims() != 0 {
			t.Fatal("the claiming-stage retry did not settle", p, rolledBack(), claims())
		}
		ledger(func(l *budget.Ledger) error { return l.Configure(policy) })

		// (b) The down migration committed under claim N, but its acknowledgement was lost (the ledger
		// is at claimed:N): the retry finds claim N and the committed layout, and settles.
		reset()
		n = nonce()
		stage(control.ClaimingStage(n))
		if e = pg2.Claim(ctx, n, key); e != nil {
			t.Fatal(e)
		}
		ledger(func(l *budget.Ledger) error { return l.Advance(evidence, control.ClaimedStage(n)) })
		if e = pg2.RollbackInitialClaimed(ctx, n, key, accept, acceptIndex); e != nil {
			t.Fatal("down migration under its claim", e)
		}
		// Round 6, R6-2: a claim of another nonce for the same operation (another state's attempt)
		// is not this attempt's to remove.
		other := nonce()
		if e = pg2.Claim(ctx, other, key); e != nil {
			t.Fatal(e)
		}
		if out, e := operator(); e != nil {
			t.Fatalf("retry after a lost acknowledgement: %v %s", e, out)
		}
		if held, e := pg2.Claimed(ctx, other, key); e != nil || !held {
			t.Fatal("the settlement removed another attempt's claim", held, e)
		}
		if p := ledger(nil); len(p) != 0 || claims() != 1 {
			t.Fatal("rollback intent not settled by the retry, or its claim kept", p, claims())
		}
		if e = pg2.DeleteClaim(ctx, other, key); e != nil {
			t.Fatal(e)
		}

		// (c) The ledger is at claimed:N but the destination is a pre-down copy without claim N (as a
		// copy taken before the claim, or another deployment with the same layout and fingerprint,
		// would be): the retry refuses before the down migration, the down transaction itself refuses
		// without the claim, and the intent stays pending.
		reset()
		n = nonce()
		stage(control.ClaimingStage(n), control.ClaimedStage(n))
		if out, e := operator(); e == nil || !strings.Contains(string(out), "claim") {
			t.Fatalf("a pre-down copy without the claim was rolled back: %v %s", e, out)
		}
		if e = pg2.RollbackInitialClaimed(ctx, n, key, accept, acceptIndex); !errors.Is(e, workflow.ErrClaimMissing) {
			t.Fatal("the down transaction ran without its claim", e)
		}
		if p := ledger(nil); len(p) != 1 || p[0].Evidence.PayloadHash != control.ClaimedStage(n) || rolledBack() {
			t.Fatal("the guard was released, or the layout changed, without the claim", p, rolledBack())
		}
		release()

		// Round 6, R6-2: a first attempt refused by the locked verification releases its intent and
		// removes its own claim only; another attempt's claim for the same operation stays.
		reset()
		other = nonce()
		if e = pg2.Claim(ctx, other, key); e != nil {
			t.Fatal(e)
		}
		if _, e = conn.Exec(ctx, `ALTER TABLE workflow_tasks ADD COLUMN unreviewed text`); e != nil {
			t.Fatal(e)
		}
		if out, e := operator(); e == nil {
			t.Fatalf("an unreviewed table shape was rolled back: %s", out)
		}
		if held, e := pg2.Claimed(ctx, other, key); e != nil || !held {
			t.Fatal("the refusal cleanup removed another attempt's claim", held, e)
		}
		if p := ledger(nil); len(p) != 0 || claims() != 1 || rolledBack() {
			t.Fatal("the refused first attempt kept its intent or its claim, or changed the layout", p, claims(), rolledBack())
		}
		if _, e = conn.Exec(ctx, `ALTER TABLE workflow_tasks DROP COLUMN unreviewed`); e != nil {
			t.Fatal(e)
		}
		if e = pg2.DeleteClaim(ctx, other, key); e != nil {
			t.Fatal(e)
		}

		// T44 review round 3, finding 8: when the rollback did not commit, the retry keeps the intent
		// and runs the fully verified rollback under it. A layout with the reviewed names but another
		// column type is refused by the locked verifier and the intent stays pending.
		reset()
		if _, e = conn.Exec(ctx, `DELETE FROM workflow_tasks`); e != nil {
			t.Fatal(e)
		}
		if _, e = conn.Exec(ctx, `ALTER TABLE workflow_tasks ALTER COLUMN fields TYPE text`); e != nil {
			t.Fatal(e)
		}
		stage()
		if out, e := operator(); e == nil {
			t.Fatalf("retry on a changed column type succeeded: %s", out)
		}
		if p := ledger(nil); len(p) != 1 || p[0].Evidence.Kind != evidence.Kind || p[0].Evidence.KeyHash != evidence.KeyHash || rolledBack() {
			t.Fatal("the guard was released on an unreviewed layout", p)
		}
		if _, e = conn.Exec(ctx, `ALTER TABLE workflow_tasks ALTER COLUMN fields TYPE jsonb USING fields::jsonb`); e != nil {
			t.Fatal(e)
		}
		release()
		if _, e = conn.Exec(ctx, `DELETE FROM storage_maintenance_claim`); e != nil {
			t.Fatal(e)
		}
	}
	pg.Close()
	pg, e = workflow.OpenPostgres(ctx, dsn)
	if e != nil {
		t.Fatal(e)
	}
	d, e = control.Open(state)
	if e != nil {
		t.Fatal(e)
	}
	if _, e = mem.Purge("a", ""); e != nil {
		t.Fatal(e)
	}
	result, e := backup.RestoreFile(d, op, mem, pg, bytes.NewReader(good.Bytes()), time.Now())
	if e != nil || result.Projects != 1 {
		t.Fatal(result, e)
	}
	rebuilt, e := search.Open(ctx, dsn)
	if e != nil {
		t.Fatal(e)
	}
	defer rebuilt.Close()
	restored, found, e := mem.Lookup(archived)
	if e != nil || !found {
		t.Fatal(found, e)
	}
	if e = rebuilt.Put(restored); e != nil {
		t.Fatal(e)
	}
	if e = rebuilt.ReplaceDocuments("a", dir, "ledger.md", ledgerRevision); e != nil {
		t.Fatal(e)
	}
	if ok, e := rebuilt.Matches(archived); e != nil || !ok {
		t.Fatal("index rebuild after rollback", ok, e)
	}
	task, found, e := pg.Get("a", "task")
	if e != nil || !found || task.Version != 2 || task.Fields["status"] != "done" {
		t.Fatal(task, found, e)
	}
	owner, epoch, _ := d.Registry().WorkflowAuthority("a")
	if owner != registry.OwnerMarkdown || epoch != 3 {
		t.Fatal(owner, epoch)
	}
	if e = authz.Authorize(d.Registry(), tok, "a", registry.OpWorkflowWrite); e == nil {
		t.Fatal("restore resurrected workflow grant")
	}
}
