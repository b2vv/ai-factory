package workflow

import (
	"context"
	"errors"
	"fmt"

	"github.com/jackc/pgx/v5"
)

// A maintenance claim is a row in the destination itself, keyed by the random nonce of one attempt of
// a restore or rollback, with the operation's intent key beside it. The attempt writes it before it
// changes anything else there and records the nonce in its ledger stage, so a retry can prove it
// reached the deployment that attempt wrote; a nonce is never reused, so a claim left by an earlier
// attempt proves nothing for a later one (T44 review round 5, R5-3 and R5-4). The logical inventory
// bills every claim row (logical.ClaimBytes) and the operations reserve it; the down migrations leave
// the table.
const claimTable = "storage_maintenance_claim"

// claimShape is the reviewed column list of the claim table.
const claimShape = "nonce:text,op:text"

// ErrClaimMissing is returned when this destination does not carry the claim an operation requires.
var ErrClaimMissing = errors.New("workflow: the destination does not carry this operation's claim; it is not the deployment the interrupted attempt wrote")

// CheckClaimAccess refuses, before an operation reserves anything, a role that could not write, read or
// remove claims: the claim table must exist in the reviewed shape with SELECT, INSERT, UPDATE and DELETE
// privileges, or be absent with CREATE on the schema it would be created in (T44 review round 5, R5-9).
// A table of the earlier unreleased shape (one "key" column) is refused with the instruction to drop it.
// Read-only.
func (s *PGStore) CheckClaimAccess(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var exists bool
	if e := s.pool.QueryRow(ctx, `SELECT to_regclass($1) IS NOT NULL`, claimTable).Scan(&exists); e != nil {
		return e
	}
	if !exists {
		var mayCreate bool
		if e := s.pool.QueryRow(ctx, `SELECT current_schema() IS NOT NULL AND has_schema_privilege(current_schema(), 'CREATE')`).Scan(&mayCreate); e != nil {
			return e
		}
		if !mayCreate {
			return fmt.Errorf("workflow: the role cannot create the maintenance claim table %s in its schema; grant CREATE on the schema or create the table (nonce text PRIMARY KEY, op text NOT NULL) with SELECT, INSERT, UPDATE and DELETE for the role", claimTable)
		}
		return nil
	}
	var shape *string
	if e := s.pool.QueryRow(ctx, `SELECT string_agg(attname || ':' || format_type(atttypid, atttypmod), ',' ORDER BY attnum) FROM pg_attribute WHERE attrelid = to_regclass($1) AND attnum > 0 AND NOT attisdropped`, claimTable).Scan(&shape); e != nil {
		return e
	}
	if shape == nil || *shape != claimShape {
		return fmt.Errorf("workflow: the table %s has another shape than (nonce text, op text); a table left by an earlier build must be dropped before maintenance", claimTable)
	}
	var allowed bool
	if e := s.pool.QueryRow(ctx, `SELECT bool_and(has_table_privilege($1::text, p)) FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE']) AS p`, claimTable).Scan(&allowed); e != nil {
		return e
	}
	if !allowed {
		return fmt.Errorf("workflow: the role lacks SELECT, INSERT, UPDATE or DELETE on the maintenance claim table %s", claimTable)
	}
	return nil
}

// Claim records claim nonce for operation op in this destination, in its own transaction.
func (s *PGStore) Claim(ctx context.Context, nonce, op string) error {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	tx, e := s.pool.Begin(ctx)
	if e != nil {
		return e
	}
	defer tx.Rollback(ctx)
	if _, e = tx.Exec(ctx, `CREATE TABLE IF NOT EXISTS `+claimTable+` (nonce text PRIMARY KEY, op text NOT NULL)`); e != nil {
		return e
	}
	if _, e = tx.Exec(ctx, `INSERT INTO `+claimTable+` (nonce, op) VALUES ($1, $2)`, nonce, op); e != nil {
		return e
	}
	return tx.Commit(ctx)
}

// Claimed reports whether this destination carries claim nonce of operation op. Read-only.
func (s *PGStore) Claimed(ctx context.Context, nonce, op string) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var exists bool
	if e := s.pool.QueryRow(ctx, `SELECT to_regclass($1) IS NOT NULL`, claimTable).Scan(&exists); e != nil || !exists {
		return false, e
	}
	var found bool
	e := s.pool.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM `+claimTable+` WHERE nonce = $1 AND op = $2)`, nonce, op).Scan(&found)
	return found, e
}

// verifyClaimIn locks claim nonce of op inside tx, so the transaction runs only on the destination that
// carries it and the claim cannot go while the transaction runs.
func verifyClaimIn(ctx context.Context, tx pgx.Tx, nonce, op string) error {
	var exists bool
	if e := tx.QueryRow(ctx, `SELECT to_regclass($1) IS NOT NULL`, claimTable).Scan(&exists); e != nil {
		return e
	}
	if !exists {
		return ErrClaimMissing
	}
	var found string
	e := tx.QueryRow(ctx, `SELECT op FROM `+claimTable+` WHERE nonce = $1 FOR UPDATE`, nonce).Scan(&found)
	if errors.Is(e, pgx.ErrNoRows) || (e == nil && found != op) {
		return ErrClaimMissing
	}
	return e
}

// DeleteClaims removes every claim of operation op (all its attempts) once its intent is settled. The
// caller treats a failure as harmless: a leftover claim is billed and its nonce is never reused.
func (s *PGStore) DeleteClaims(ctx context.Context, op string) error {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var exists bool
	if e := s.pool.QueryRow(ctx, `SELECT to_regclass($1) IS NOT NULL`, claimTable).Scan(&exists); e != nil || !exists {
		return e
	}
	_, e := s.pool.Exec(ctx, `DELETE FROM `+claimTable+` WHERE op = $1`, op)
	return e
}
