//go:build integration

package workflow

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"net/url"
	"strings"
	"testing"

	"github.com/jackc/pgx/v5"
)

// T44 review round 2: RollbackApplied releases nothing on a mixed schema. The reviewed pre-rollback
// layout reports false, the committed rollback true, and anything in between is refused.
func TestRollbackAppliedRefusesMixedLayouts(t *testing.T) {
	s, dsn := isolatedArchiveSchema(t)
	ctx := context.Background()
	if done, err := s.RollbackApplied(ctx); err != nil || done {
		t.Fatal("reviewed layout", done, err)
	}
	if _, err := s.pool.Exec(ctx, `ALTER TABLE workflow_tasks RENAME TO workflow_tasks_aside`); err != nil {
		t.Fatal(err)
	}
	if _, err := s.RollbackApplied(ctx); err == nil {
		t.Fatal("migration rows without workflow_tasks accepted as a reviewed layout")
	}
	if _, err := s.pool.Exec(ctx, `ALTER TABLE workflow_tasks_aside RENAME TO workflow_tasks`); err != nil {
		t.Fatal(err)
	}
	if _, err := s.pool.Exec(ctx, `DROP TABLE document_index`); err != nil {
		t.Fatal(err)
	}
	if _, err := s.RollbackApplied(ctx); err == nil {
		t.Fatal("a partial derived index accepted as a reviewed layout")
	}
	// Identity follows the search path, not only the DSN text.
	id, err := s.DestinationIdentity(ctx)
	if err != nil || id == "" {
		t.Fatal(id, err)
	}
	u, err := url.Parse(dsn)
	if err != nil {
		t.Fatal(err)
	}
	q := u.Query()
	q.Set("search_path", "public")
	u.RawQuery = q.Encode()
	other, err := OpenPostgresForMaintenance(ctx, u.String())
	if err == nil {
		defer other.Close()
		if o, err := other.DestinationIdentity(ctx); err == nil && o == id {
			t.Fatal("another search path gave the same destination identity")
		}
	}
}

// T44 review round 3: a maintenance pool is pinned to the destination its first connection
// resolved to. A later connection resolving elsewhere is refused.
func TestMaintenancePoolPinsDestination(t *testing.T) {
	_, dsn := isolatedArchiveSchema(t)
	ctx := context.Background()
	p, err := OpenPostgresForMaintenance(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer p.Close()
	id, err := p.DestinationIdentity(ctx)
	if err != nil || !strings.Contains(id, `"`) {
		t.Fatal(id, err)
	}
	// Simulate a route change: the pin no longer matches what new connections resolve to.
	p.pinMu.Lock()
	p.pinned = `["elsewhere"]`
	p.pinMu.Unlock()
	if _, err := p.DestinationIdentity(ctx); !errors.Is(err, ErrDestinationMoved) {
		t.Fatal("identity accepted against another pinned destination", err)
	}
	p.pool.Reset()
	if err := p.pool.Ping(ctx); err == nil || !strings.Contains(err.Error(), "another PostgreSQL destination") {
		t.Fatal("a new connection to another destination was accepted", err)
	}
}

// T44 review round 5, R5-2: an offline maintenance store uses one physical connection for its
// lifetime. Once it is gone, the next operation fails instead of opening another connection (which
// a route change could send to another server with the same fingerprint), and nothing is written.
// A pooled maintenance store, by contrast, reconnects and writes.
func TestSingleConnectionStoreRefusesReconnect(t *testing.T) {
	admin, dsn := isolatedArchiveSchema(t)
	ctx := context.Background()
	single, err := OpenPostgresSingle(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer single.Close()
	if _, err = single.DestinationIdentity(ctx); err != nil {
		t.Fatal(err)
	}
	if err = single.Claim(ctx, "0123456789abcdef0123456789abcdef", "op"); err != nil {
		t.Fatal("claim over the one connection", err)
	}
	single.pool.Reset() // the one physical connection closes, as a network failure would close it
	if err = single.Claim(ctx, "fedcba9876543210fedcba9876543210", "op"); !errors.Is(err, ErrReconnected) {
		t.Fatal("a single-connection store opened a second connection", err)
	}
	if _, err = single.Provisioned(ctx); !errors.Is(err, ErrReconnected) {
		t.Fatal("a read reconnected", err)
	}
	var claims int
	if err = admin.pool.QueryRow(ctx, `SELECT count(*) FROM `+claimTable).Scan(&claims); err != nil || claims != 1 {
		t.Fatal("a claim was written after the connection was lost", claims, err)
	}
	pooled, err := OpenPostgresForMaintenance(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer pooled.Close()
	pooled.pool.Reset()
	if err = pooled.Claim(ctx, "fedcba9876543210fedcba9876543210", "op"); err != nil {
		t.Fatal("the pooled store is expected to reconnect", err)
	}
}

// T44 review round 5, R5-9: claims need a role that can keep them. Before an operation reserves
// anything, a claim table of another shape, or a role that could not create or use the table, is
// refused.
func TestClaimAccessCheck(t *testing.T) {
	s, _ := isolatedArchiveSchema(t)
	ctx := context.Background()
	if err := s.CheckClaimAccess(ctx); err != nil {
		t.Fatal("the schema owner may create the claim table", err)
	}
	if _, err := s.pool.Exec(ctx, `CREATE TABLE `+claimTable+` (key text PRIMARY KEY)`); err != nil {
		t.Fatal(err)
	}
	if err := s.CheckClaimAccess(ctx); err == nil || !strings.Contains(err.Error(), "shape") {
		t.Fatal("a claim table of an earlier shape was accepted", err)
	}
	if _, err := s.pool.Exec(ctx, `DROP TABLE `+claimTable); err != nil {
		t.Fatal(err)
	}
	if err := s.Claim(ctx, "0123456789abcdef0123456789abcdef", "op"); err != nil {
		t.Fatal(err)
	}
	if err := s.CheckClaimAccess(ctx); err != nil {
		t.Fatal("the reviewed claim table was refused", err)
	}
}

// T44 review rounds 4 and 5: an application role opens a maintenance pool (factory start-up uses one
// for accounting), and its fingerprint does not depend on the control-function privilege: granting it
// leaves the destination identity, and so every intent key, unchanged (R5-9). A role without CREATE on
// its schema is refused claims before anything is reserved. Round 6: the fixture never changes a
// PUBLIC grant and uses a role of its own, uniquely named, dropped afterwards (R6-5); a role with only
// USAGE and the four table privileges on an administrator-created claim table claims, reads and
// removes claims through a single-connection store, with no CREATE on the schema (R6-3).
func TestMaintenancePoolWithoutControlPrivilege(t *testing.T) {
	_, dsn := isolatedArchiveSchema(t)
	ctx := context.Background()
	admin, err := OpenPostgres(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	// Cleanups run last-in first-out: the pool closes after the SQL cleanup registered below.
	t.Cleanup(admin.Close)
	var suffix [8]byte
	if _, err = rand.Read(suffix[:]); err != nil {
		t.Fatal(err)
	}
	role := "t44_limited_" + hex.EncodeToString(suffix[:])
	if _, err = admin.pool.Exec(ctx, `CREATE ROLE `+role+` LOGIN PASSWORD 'limited'`); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		for _, q := range []string{`DROP OWNED BY ` + role, `DROP ROLE ` + role} {
			if _, err := admin.pool.Exec(context.Background(), q); err != nil {
				t.Error("fixture cleanup", q, err)
			}
		}
	})
	u, err := url.Parse(dsn)
	if err != nil {
		t.Fatal(err)
	}
	u.User = url.UserPassword(role, "limited")
	q := u.Query()
	q.Set("search_path", "public")
	u.RawQuery = q.Encode()
	identity := func() string {
		p, err := OpenPostgresForMaintenance(ctx, u.String())
		if err != nil {
			t.Fatal("maintenance pool refused for an application role", err)
		}
		defer p.Close()
		id, err := p.DestinationIdentity(ctx)
		if err != nil || id == "" {
			t.Fatal(id, err)
		}
		return id
	}
	without := identity()
	// A grant to the fixture's own role only; DROP OWNED in the cleanup revokes it.
	if _, err = admin.pool.Exec(ctx, `GRANT EXECUTE ON FUNCTION pg_control_system() TO `+role); err != nil {
		t.Fatal(err)
	}
	if with := identity(); with != without {
		t.Fatal("granting a privilege changed the destination identity", without, with)
	}
	// Claim access is checked in the fixture's own schema, where no claim table exists (the shared
	// public schema may hold one from other suites): the role may use the schema but not create in it.
	isolated, err := url.Parse(dsn)
	if err != nil {
		t.Fatal(err)
	}
	schema := isolated.Query().Get("search_path")
	if _, err = admin.pool.Exec(ctx, `GRANT USAGE ON SCHEMA `+pgx.Identifier{schema}.Sanitize()+` TO `+role); err != nil {
		t.Fatal(err)
	}
	isolated.User = url.UserPassword(role, "limited")
	limited, err := OpenPostgresForMaintenance(ctx, isolated.String())
	if err != nil {
		t.Fatal(err)
	}
	defer limited.Close()
	if err = limited.CheckClaimAccess(ctx); err == nil || !strings.Contains(err.Error(), "CREATE") {
		t.Fatal("a role that cannot create the claim table was admitted", err)
	}
	if _, err = admin.pool.Exec(ctx, `CREATE TABLE `+claimTable+` (nonce text PRIMARY KEY, op text NOT NULL)`); err != nil {
		t.Fatal(err)
	}
	if err = limited.CheckClaimAccess(ctx); err == nil || !strings.Contains(err.Error(), "lacks") {
		t.Fatal("a role without privileges on the claim table was admitted", err)
	}
	// R6-3: the documented least-privilege path. The table exists, so Claim issues no DDL.
	if _, err = admin.pool.Exec(ctx, `GRANT SELECT, INSERT, UPDATE, DELETE ON `+claimTable+` TO `+role); err != nil {
		t.Fatal(err)
	}
	single, err := OpenPostgresSingle(ctx, isolated.String())
	if err != nil {
		t.Fatal(err)
	}
	defer single.Close()
	if err = single.CheckClaimAccess(ctx); err != nil {
		t.Fatal("the documented grants were refused", err)
	}
	const nonce = "0123456789abcdef0123456789abcdef"
	if err = single.Claim(ctx, nonce, "op"); err != nil {
		t.Fatal("a role with DML on the administrator-created claim table could not claim", err)
	}
	if err = single.Claim(ctx, nonce, "op"); err != nil {
		t.Fatal("an idempotent re-claim failed", err)
	}
	if held, err := single.Claimed(ctx, nonce, "op"); err != nil || !held {
		t.Fatal("claim lookup", held, err)
	}
	if err = single.DeleteClaim(ctx, nonce, "op"); err != nil {
		t.Fatal("claim removal", err)
	}
	if held, err := single.Claimed(ctx, nonce, "op"); err != nil || held {
		t.Fatal("claim not removed", held, err)
	}
}

// T44 review round 6, R6-2 and R6-1: settling an attempt removes its own claim only; a claim of
// another nonce for the same operation (another state's pending attempt) stays. A re-claim is
// idempotent and a nonce held by another operation is refused.
func TestClaimsAreRemovedByNonce(t *testing.T) {
	s, _ := isolatedArchiveSchema(t)
	ctx := context.Background()
	const mine, theirs = "0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210"
	for _, n := range []string{mine, mine, theirs} {
		if err := s.Claim(ctx, n, "op"); err != nil {
			t.Fatal(err)
		}
	}
	if err := s.Claim(ctx, mine, "other-op"); err == nil {
		t.Fatal("a nonce held by another operation was claimed")
	}
	if err := s.DeleteClaim(ctx, mine, "op"); err != nil {
		t.Fatal(err)
	}
	if held, err := s.Claimed(ctx, theirs, "op"); err != nil || !held {
		t.Fatal("settling one attempt removed another attempt's claim", held, err)
	}
	var n int
	if err := s.pool.QueryRow(ctx, `SELECT count(*) FROM `+claimTable).Scan(&n); err != nil || n != 1 {
		t.Fatal("claim rows", n, err)
	}
	// T44 review round 7: a precreated table can acknowledge a DELETE that removes nothing (here a rule).
	// A retry credits the claims it removes, so the deletion reports the claim it did not remove.
	if _, err := s.pool.Exec(ctx, `CREATE RULE keep_claims AS ON DELETE TO `+claimTable+` DO INSTEAD NOTHING`); err != nil {
		t.Fatal(err)
	}
	if err := s.DeleteClaim(ctx, theirs, "op"); !errors.Is(err, ErrClaimNotRemoved) {
		t.Fatal("a claim the DELETE did not remove was reported removed", err)
	}
}

// T44 review round 6, R6-4: a single-connection (maintenance) store records the backend session its
// connection reached and runs every statement in a transaction that first re-reads it. A transaction
// that reaches another session (as a transaction-pooling proxy can arrange on the same client socket)
// fails with ErrBackendMoved before its own statements, for every maintenance operation, and writes
// nothing; a statement outside the checked helper is refused outright. Once a claim is required, every
// transaction proves it in the same transaction.
func TestSingleConnectionStoreChecksBackend(t *testing.T) {
	admin, dsn := isolatedArchiveSchema(t)
	ctx := context.Background()
	single, err := OpenPostgresSingle(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer single.Close()
	if single.backend == "" {
		t.Fatal("the backend identity was not recorded at connect")
	}
	const nonce = "0123456789abcdef0123456789abcdef"
	if err = single.Claim(ctx, nonce, "op"); err != nil {
		t.Fatal(err)
	}
	// No statement reaches the connection outside the checked helper, whatever the method.
	if err = single.pool.QueryRow(ctx, `SELECT 1`).Scan(new(int)); !errors.Is(err, ErrUncheckedStatement) {
		t.Fatal("an unchecked statement reached the maintenance connection", err)
	}
	if _, err = single.pool.Exec(ctx, `DELETE FROM `+claimTable); !errors.Is(err, ErrUncheckedStatement) {
		t.Fatal("an unchecked write reached the maintenance connection", err)
	}
	if _, _, err = single.Get("p", "task"); !errors.Is(err, ErrUncheckedStatement) {
		t.Fatal("a method outside the maintenance path reached the connection unchecked", err)
	}
	accept := func(map[string][]Task) error { return nil }
	acceptIndex := func([]DerivedIndexRecord, []DerivedDocumentRecord) error { return nil }
	operations := map[string]func() error{
		"destination identity": func() error { _, e := single.DestinationIdentity(ctx); return e },
		"provisioned":          func() error { _, e := single.Provisioned(ctx); return e },
		"claim access":         func() error { return single.CheckClaimAccess(ctx) },
		"claim":                func() error { return single.Claim(ctx, "fedcba9876543210fedcba9876543210", "op") },
		"claimed":              func() error { _, e := single.Claimed(ctx, nonce, "op"); return e },
		"delete claim":         func() error { return single.DeleteClaim(ctx, nonce, "op") },
		"wal position":         func() error { _, e := single.WALPosition(ctx); return e },
		"inventory":            func() error { _, e := single.Inventory(ctx, 1<<40, nil); return e },
		"logical bytes":        func() error { _, e := single.LogicalBytes(ctx, 1<<40); return e },
		"archive index proof":  func() error { _, e := single.ProveArchiveIndex(ctx, "k", "p"); return e },
		"snapshot":             func() error { _, e := single.Snapshot("p"); return e },
		"replace":              func() error { return single.Replace("p", []Task{{ID: "t", Version: 1}}) },
		"invalidate derived":   func() error { return single.InvalidateDerived("p") },
		"migrate":              func() error { return single.Migrate(ctx) },
		"rollback applied":     func() error { _, e := single.RollbackApplied(ctx); return e },
		"rollback":             func() error { return single.RollbackInitialClaimed(ctx, nonce, "op", accept, acceptIndex) },
	}
	recorded := single.backend
	single.pinMu.Lock()
	single.backend = recorded + "-elsewhere"
	single.pinMu.Unlock()
	for name, op := range operations {
		if err := op(); !errors.Is(err, ErrBackendMoved) {
			t.Fatal("a transaction on another backend session was not refused:", name, err)
		}
	}
	var claims, tasks int
	if err = admin.pool.QueryRow(ctx, `SELECT count(*) FROM `+claimTable).Scan(&claims); err != nil || claims != 1 {
		t.Fatal("a refused transaction wrote a claim", claims, err)
	}
	if err = admin.pool.QueryRow(ctx, `SELECT count(*) FROM workflow_tasks`).Scan(&tasks); err != nil || tasks != 0 {
		t.Fatal("a refused transaction wrote rows", tasks, err)
	}
	if done, err := admin.RollbackApplied(ctx); err != nil || done {
		t.Fatal("a refused rollback changed the layout", done, err)
	}
	single.pinMu.Lock()
	single.backend = recorded
	single.pinMu.Unlock()
	// A required claim is proved inside every transaction: without it, reads and writes refuse.
	single.RequireClaim("fedcba9876543210fedcba9876543210", "op")
	if _, err = single.Snapshot("p"); !errors.Is(err, ErrClaimMissing) {
		t.Fatal("a read ran without the required claim", err)
	}
	if err = single.Replace("p", []Task{{ID: "t", Version: 1}}); !errors.Is(err, ErrClaimMissing) {
		t.Fatal("a write ran without the required claim", err)
	}
	if err = single.Migrate(ctx); !errors.Is(err, ErrClaimMissing) {
		t.Fatal("a migration ran without the required claim", err)
	}
	single.RequireClaim(nonce, "op")
	if err = single.Replace("p", []Task{{ID: "t", Version: 1}}); err != nil {
		t.Fatal("a write under the required claim", err)
	}
	if tasks, err := single.Snapshot("p"); err != nil || len(tasks) != 1 {
		t.Fatal("a read under the required claim", tasks, err)
	}
}
