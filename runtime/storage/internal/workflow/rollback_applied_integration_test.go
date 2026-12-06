//go:build integration

package workflow

import (
	"context"
	"errors"
	"net/url"
	"strings"
	"testing"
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
// resolved to, and the identity names the cluster. A later connection resolving elsewhere is refused.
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
	var system string
	if err := p.pool.QueryRow(ctx, `SELECT system_identifier::text FROM pg_control_system()`).Scan(&system); err != nil || !strings.Contains(id, system) {
		t.Fatal("identity lacks the cluster system identifier", id, system, err)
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

// T44 review round 4: an application role without EXECUTE on pg_control_system() still opens a
// maintenance pool (factory start-up uses one for accounting); its fingerprint has an empty
// system identifier instead of failing.
func TestMaintenancePoolWithoutControlPrivilege(t *testing.T) {
	_, dsn := isolatedArchiveSchema(t)
	ctx := context.Background()
	admin, err := OpenPostgres(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer admin.Close()
	role := "t44_limited_role"
	for _, q := range []string{
		`DROP ROLE IF EXISTS ` + role,
		`CREATE ROLE ` + role + ` LOGIN PASSWORD 'limited'`,
		`REVOKE EXECUTE ON FUNCTION pg_control_system() FROM PUBLIC`,
	} {
		if _, err := admin.pool.Exec(ctx, q); err != nil {
			t.Fatal(q, err)
		}
	}
	t.Cleanup(func() {
		admin.pool.Exec(context.Background(), `GRANT EXECUTE ON FUNCTION pg_control_system() TO PUBLIC`)
		admin.pool.Exec(context.Background(), `DROP ROLE IF EXISTS `+role)
	})
	u, err := url.Parse(dsn)
	if err != nil {
		t.Fatal(err)
	}
	u.User = url.UserPassword(role, "limited")
	q := u.Query()
	q.Set("search_path", "public")
	u.RawQuery = q.Encode()
	p, err := OpenPostgresForMaintenance(ctx, u.String())
	if err != nil {
		t.Fatal("maintenance pool refused for a role without the control-function privilege", err)
	}
	defer p.Close()
	if id, err := p.DestinationIdentity(ctx); err != nil || id == "" {
		t.Fatal(id, err)
	}
}
