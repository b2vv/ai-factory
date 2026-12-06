//go:build integration

package workflow

import (
	"context"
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

// T44 review rounds 4 and 5: an application role without EXECUTE on pg_control_system() opens a
// maintenance pool (factory start-up uses one for accounting), and its fingerprint does not depend on
// that privilege: granting it later leaves the destination identity, and so every intent key, unchanged
// (R5-9). A role without CREATE on its schema is refused claims before anything is reserved. The
// fixture's cluster-wide changes are undone after the admin pool is used for the last time (R5-12).
func TestMaintenancePoolWithoutControlPrivilege(t *testing.T) {
	_, dsn := isolatedArchiveSchema(t)
	ctx := context.Background()
	admin, err := OpenPostgres(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	// Cleanups run last-in first-out: the pool closes after the SQL cleanup registered below.
	t.Cleanup(admin.Close)
	role := "t44_limited_role"
	t.Cleanup(func() {
		for _, q := range []string{
			`GRANT EXECUTE ON FUNCTION pg_control_system() TO PUBLIC`,
			`DROP OWNED BY ` + role,
			`DROP ROLE IF EXISTS ` + role,
		} {
			if _, err := admin.pool.Exec(context.Background(), q); err != nil {
				t.Error("fixture cleanup", q, err)
			}
		}
	})
	for _, q := range []string{
		`DROP ROLE IF EXISTS ` + role,
		`CREATE ROLE ` + role + ` LOGIN PASSWORD 'limited'`,
		`REVOKE EXECUTE ON FUNCTION pg_control_system() FROM PUBLIC`,
	} {
		if _, err := admin.pool.Exec(ctx, q); err != nil {
			t.Fatal(q, err)
		}
	}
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
			t.Fatal("maintenance pool refused for a role without the control-function privilege", err)
		}
		defer p.Close()
		id, err := p.DestinationIdentity(ctx)
		if err != nil || id == "" {
			t.Fatal(id, err)
		}
		return id
	}
	without := identity()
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
}
