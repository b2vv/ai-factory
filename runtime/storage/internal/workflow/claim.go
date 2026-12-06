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
	return s.inTx(ctx, pgx.TxOptions{AccessMode: pgx.ReadOnly}, func(tx pgx.Tx) error {
		exists, e := claimTableExists(ctx, tx)
		if e != nil {
			return e
		}
		if !exists {
			var mayCreate bool
			if e := tx.QueryRow(ctx, `SELECT current_schema() IS NOT NULL AND has_schema_privilege(current_schema(), 'CREATE')`).Scan(&mayCreate); e != nil {
				return e
			}
			if !mayCreate {
				return fmt.Errorf("workflow: the role cannot create the maintenance claim table %s in its schema; grant CREATE on the schema or create the table (nonce text PRIMARY KEY, op text NOT NULL) with SELECT, INSERT, UPDATE and DELETE for the role", claimTable)
			}
			return nil
		}
		var shape *string
		if e := tx.QueryRow(ctx, `SELECT string_agg(attname || ':' || format_type(atttypid, atttypmod), ',' ORDER BY attnum) FROM pg_attribute WHERE attrelid = to_regclass($1) AND attnum > 0 AND NOT attisdropped`, claimTable).Scan(&shape); e != nil {
			return e
		}
		if shape == nil || *shape != claimShape {
			return fmt.Errorf("workflow: the table %s has another shape than (nonce text, op text); a table left by an earlier build must be dropped before maintenance", claimTable)
		}
		var allowed bool
		if e := tx.QueryRow(ctx, `SELECT bool_and(has_table_privilege($1::text, p)) FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE']) AS p`, claimTable).Scan(&allowed); e != nil {
			return e
		}
		if !allowed {
			return fmt.Errorf("workflow: the role lacks SELECT, INSERT, UPDATE or DELETE on the maintenance claim table %s", claimTable)
		}
		return nil
	})
}

func claimTableExists(ctx context.Context, q querier) (bool, error) {
	var exists bool
	e := q.QueryRow(ctx, `SELECT to_regclass($1) IS NOT NULL`, claimTable).Scan(&exists)
	return exists, e
}

// Claim records claim nonce for operation op in this destination, in its own transaction. It issues
// DDL only when the table is absent: a role that uses an administrator-created table needs no CREATE
// on the schema (T44 review round 6, R6-3). It is idempotent: a retry of the attempt that recorded
// "claiming:N" writes claim N again only where it is missing (R6-1). A row with this nonce for another
// operation is refused.
func (s *PGStore) Claim(ctx context.Context, nonce, op string) error {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	return s.inTx(ctx, pgx.TxOptions{}, func(tx pgx.Tx) error {
		exists, e := claimTableExists(ctx, tx)
		if e != nil {
			return e
		}
		if !exists {
			if _, e = tx.Exec(ctx, `CREATE TABLE `+claimTable+` (nonce text PRIMARY KEY, op text NOT NULL)`); e != nil {
				return e
			}
		}
		if _, e = tx.Exec(ctx, `INSERT INTO `+claimTable+` (nonce, op) SELECT $1::text, $2::text WHERE NOT EXISTS (SELECT 1 FROM `+claimTable+` WHERE nonce = $1::text)`, nonce, op); e != nil {
			return e
		}
		if e = verifyClaimIn(ctx, tx, nonce, op); e != nil {
			return fmt.Errorf("workflow: claim %s is held by another operation", nonce)
		}
		return nil
	})
}

// Claimed reports whether this destination carries claim nonce of operation op. Read-only.
func (s *PGStore) Claimed(ctx context.Context, nonce, op string) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	found := true
	e := s.inTx(ctx, pgx.TxOptions{AccessMode: pgx.ReadOnly}, func(tx pgx.Tx) error {
		e := readClaimIn(ctx, tx, nonce, op)
		if errors.Is(e, ErrClaimMissing) {
			found = false
			return nil
		}
		return e
	})
	return found && e == nil, e
}

// verifyClaimIn locks claim nonce of op inside tx, so the transaction runs only on the destination that
// carries it and the claim cannot go while the transaction runs.
func verifyClaimIn(ctx context.Context, tx pgx.Tx, nonce, op string) error {
	return claimIn(ctx, tx, nonce, op, ` FOR UPDATE`)
}

// readClaimIn is verifyClaimIn for a read-only transaction, which cannot lock rows.
func readClaimIn(ctx context.Context, tx pgx.Tx, nonce, op string) error {
	return claimIn(ctx, tx, nonce, op, ``)
}

func claimIn(ctx context.Context, tx pgx.Tx, nonce, op, lock string) error {
	exists, e := claimTableExists(ctx, tx)
	if e != nil {
		return e
	}
	if !exists {
		return ErrClaimMissing
	}
	var found string
	e = tx.QueryRow(ctx, `SELECT op FROM `+claimTable+` WHERE nonce = $1`+lock, nonce).Scan(&found)
	if errors.Is(e, pgx.ErrNoRows) || (e == nil && found != op) {
		return ErrClaimMissing
	}
	return e
}

// ErrClaimNotRemoved reports a claim that is still present after its deletion.
var ErrClaimNotRemoved = errors.New("workflow: maintenance claim still present after deletion")

// DeleteClaim removes claim nonce of operation op, the claim of the attempt that settles the intent,
// and no other: a claim of another nonce may be the live proof of another state's pending attempt on
// the same operation key (T44 review round 6, R6-2). The caller treats a failure as harmless: a
// leftover claim is billed and its nonce is never reused.
func (s *PGStore) DeleteClaim(ctx context.Context, nonce, op string) error {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	return s.inTx(ctx, pgx.TxOptions{}, func(tx pgx.Tx) error {
		exists, e := claimTableExists(ctx, tx)
		if e != nil || !exists {
			return e
		}
		if _, e = tx.Exec(ctx, `DELETE FROM `+claimTable+` WHERE nonce = $1 AND op = $2`, nonce, op); e != nil {
			return e
		}
		// A precreated table may let a DELETE succeed without removing the row (a policy, rule or
		// trigger). A retry credits the claims it removes, so their absence is read back, not assumed
		// (T44 review round 7).
		var left bool
		if e = tx.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM `+claimTable+` WHERE nonce = $1)`, nonce).Scan(&left); e != nil {
			return e
		}
		if left {
			return ErrClaimNotRemoved
		}
		return nil
	})
}
