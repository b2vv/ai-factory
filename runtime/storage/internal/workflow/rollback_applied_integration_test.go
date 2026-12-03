//go:build integration

package workflow

import (
	"context"
	"net/url"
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
