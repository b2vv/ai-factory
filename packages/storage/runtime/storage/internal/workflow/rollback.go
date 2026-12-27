package workflow

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/jackc/pgx/v5"
)

// RollbackInitial applies only the reviewed inverse of 0001_workflow.sql. The
// trusted maintenance coordinator must hold current control authority and verify
// the locked actual rows. There is no generic arbitrary-SQL/down-migration path.
func (s *PGStore) RollbackInitial(ctx context.Context, verify func(map[string][]Task) error) error {
	return s.RollbackInitialWithIndex(ctx, verify, nil)
}
func (s *PGStore) RollbackInitialWithIndex(ctx context.Context, verify func(map[string][]Task) error, verifyIndex func([]DerivedIndexRecord, []DerivedDocumentRecord) error) error {
	return s.RollbackInitialClaimed(ctx, "", "", verify, verifyIndex)
}

// ErrCommitUncertain wraps a failed COMMIT of the down migration: it may or may not have committed.
// Every other error of RollbackInitialClaimed means the transaction did not commit.
var ErrCommitUncertain = errors.New("workflow: the rollback commit was not acknowledged; it may have committed")

// RollbackInitialClaimed is RollbackInitialWithIndex that, when nonce is not empty, first locks claim
// nonce of operation op inside the down transaction and aborts without it (ErrClaimMissing): the down
// migration runs only on the destination that carries the claim its attempt committed before it, so a
// routing change to another deployment, even a copy with the same layout, cannot take it (T44 review
// round 5, R5-3).
func (s *PGStore) RollbackInitialClaimed(ctx context.Context, nonce, op string, verify func(map[string][]Task) error, verifyIndex func([]DerivedIndexRecord, []DerivedDocumentRecord) error) error {
	if verify == nil {
		return fmt.Errorf("workflow: rollback verification required")
	}
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	e := s.inTx(ctx, pgx.TxOptions{IsoLevel: pgx.Serializable}, func(tx pgx.Tx) error {
		return s.rollbackIn(ctx, tx, nonce, op, verify, verifyIndex)
	})
	var commit commitError
	if errors.As(e, &commit) {
		return fmt.Errorf("%w: %v", ErrCommitUncertain, commit.error)
	}
	return e
}

// rollbackIn is the down transaction of RollbackInitialClaimed; inTx commits it.
func (s *PGStore) rollbackIn(ctx context.Context, tx pgx.Tx, nonce, op string, verify func(map[string][]Task) error, verifyIndex func([]DerivedIndexRecord, []DerivedDocumentRecord) error) error {
	var e error
	if nonce != "" {
		if e = verifyClaimIn(ctx, tx, nonce, op); e != nil {
			return e
		}
	}
	if _, e = tx.Exec(ctx, `LOCK TABLE schema_migrations IN ACCESS EXCLUSIVE MODE`); e != nil {
		return e
	}
	rows, e := tx.Query(ctx, `SELECT name FROM schema_migrations ORDER BY name`)
	if e != nil {
		return e
	}
	names := []string{}
	for rows.Next() {
		var n string
		if e = rows.Scan(&n); e != nil {
			rows.Close()
			return e
		}
		names = append(names, n)
	}
	rows.Close()
	if e = rows.Err(); e != nil {
		return e
	}
	withIndex := len(names) == 2 && names[0] == "0001_workflow.sql" && names[1] == "0002_derived_index.sql"
	if !withIndex && (len(names) != 1 || names[0] != "0001_workflow.sql") {
		return fmt.Errorf("workflow: rollback supports reviewed workflow and derived-index migrations only; refusing unknown state")
	}
	if withIndex {
		if e = verifyDerivedIndex(ctx, tx, verifyIndex); e != nil {
			return e
		}
	}
	if _, e = tx.Exec(ctx, `LOCK TABLE workflow_tasks IN ACCESS EXCLUSIVE MODE`); e != nil {
		return e
	}
	columns, e := tx.Query(ctx, `SELECT attname,format_type(atttypid,atttypmod),attnotnull FROM pg_attribute WHERE attrelid='workflow_tasks'::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum`)
	if e != nil {
		return e
	}
	expected := [][2]string{{"project", "text"}, {"id", "text"}, {"version", "bigint"}, {"fields", "jsonb"}}
	position := 0
	for columns.Next() {
		var name, kind string
		var required bool
		if e = columns.Scan(&name, &kind, &required); e != nil {
			columns.Close()
			return e
		}
		if position >= len(expected) || expected[position] != [2]string{name, kind} || !required {
			columns.Close()
			return fmt.Errorf("workflow: table shape differs from reviewed migration")
		}
		position++
	}
	columns.Close()
	if e = columns.Err(); e != nil {
		return e
	}
	if position != len(expected) {
		return fmt.Errorf("workflow: unexpected table shape")
	}
	rows, e = tx.Query(ctx, `SELECT project,id,version,fields FROM workflow_tasks ORDER BY project,id`)
	if e != nil {
		return e
	}
	data := map[string][]Task{}
	used := 0
	for rows.Next() {
		var project string
		var t Task
		var raw []byte
		if e = rows.Scan(&project, &t.ID, &t.Version, &raw); e != nil {
			rows.Close()
			return e
		}
		used += len(project) + len(t.ID) + len(raw) + 32
		if used > MaxSnapshotBytes*4 {
			rows.Close()
			return fmt.Errorf("workflow: rollback verification bound exceeded")
		}
		if e = json.Unmarshal(raw, &t.Fields); e != nil {
			rows.Close()
			return e
		}
		data[project] = append(data[project], t)
	}
	rows.Close()
	if e = rows.Err(); e != nil {
		return e
	}
	if e = verify(data); e != nil {
		return e
	}
	if withIndex {
		down, e := migrationFS.ReadFile("migrations/down/0002_derived_index.sql")
		if e != nil {
			return e
		}
		if _, e = tx.Exec(ctx, string(down)); e != nil {
			return e
		}
		if _, e = tx.Exec(ctx, `DELETE FROM schema_migrations WHERE name='0002_derived_index.sql'`); e != nil {
			return e
		}
	}
	sql, e := migrationFS.ReadFile("migrations/down/0001_workflow.sql")
	if e != nil {
		return e
	}
	if _, e = tx.Exec(ctx, string(sql)); e != nil {
		return e
	}
	if _, e = tx.Exec(ctx, `DELETE FROM schema_migrations WHERE name='0001_workflow.sql'`); e != nil {
		return e
	}
	return nil
}

// RollbackApplied reports whether the reviewed rollback has already committed (true) or the reviewed
// pre-rollback layout is fully in place (false): the migration rows are exactly 0001, or 0001 and
// 0002, workflow_tasks exists, and the three derived-index tables exist exactly when 0002 is
// recorded. Committed means no migration rows and none of those tables. Anything else is refused, so
// a retry never releases a rollback intent on a mixed schema (T44 S2, review round 2). Read-only.
//
// On a store that requires a claim (RequireClaim), the layout and the claim are read in the same
// transaction, so the proof that a committed layout is this rollback's result comes from one backend
// session (T44 review round 6, R6-4).
func (s *PGStore) RollbackApplied(ctx context.Context) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var done bool
	e := s.inTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly}, func(tx pgx.Tx) error {
		var e error
		done, e = rollbackAppliedIn(ctx, tx)
		return e
	})
	return done, e
}

func rollbackAppliedIn(ctx context.Context, tx pgx.Tx) (bool, error) {
	exists := func(table string) (bool, error) {
		var name *string
		e := tx.QueryRow(ctx, `SELECT to_regclass($1)::text`, table).Scan(&name)
		return name != nil, e
	}
	ok, e := exists("schema_migrations")
	if e != nil {
		return false, e
	}
	if !ok {
		return false, fmt.Errorf("workflow: migration table missing; refusing unknown state")
	}
	rows, e := tx.Query(ctx, `SELECT name FROM schema_migrations ORDER BY name`)
	if e != nil {
		return false, e
	}
	names, e := pgx.CollectRows(rows, pgx.RowTo[string])
	if e != nil {
		return false, e
	}
	present := map[string]bool{}
	for _, table := range []string{"workflow_tasks", "archive_index", "document_index", "derived_index_version"} {
		if present[table], e = exists(table); e != nil {
			return false, e
		}
	}
	index := present["archive_index"] && present["document_index"] && present["derived_index_version"]
	noIndex := !present["archive_index"] && !present["document_index"] && !present["derived_index_version"]
	switch {
	case len(names) == 0 && !present["workflow_tasks"] && noIndex:
		return true, nil
	case len(names) == 1 && names[0] == "0001_workflow.sql" && present["workflow_tasks"] && noIndex:
		return false, nil
	case len(names) == 2 && names[0] == "0001_workflow.sql" && names[1] == "0002_derived_index.sql" && present["workflow_tasks"] && index:
		return false, nil
	}
	return false, fmt.Errorf("workflow: migration rows and tables are not a reviewed layout; refusing unknown state")
}
