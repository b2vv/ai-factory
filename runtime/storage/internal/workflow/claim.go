package workflow

import (
	"context"
	"math"

	"github.com/jackc/pgx/v5"
)

// A maintenance claim is a row naming an operation's intent key, kept in the destination itself. An
// operation writes it before it changes anything else there (a restore right after admission; a
// rollback in the same transaction as its down migration), so a retry can prove it reached the
// destination the interrupted attempt wrote: a routing change to another cluster, even a physical
// copy taken before the claim, does not carry it (T44 review round 4). The table is not a managed
// relation: it is not billed and the down migrations leave it.
const claimTable = "storage_maintenance_claim"

// Claim records key in this destination. Idempotent.
func (s *PGStore) Claim(ctx context.Context, key string) error {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	tx, e := s.pool.Begin(ctx)
	if e != nil {
		return e
	}
	defer tx.Rollback(ctx)
	if e = claimIn(ctx, tx, key); e != nil {
		return e
	}
	return tx.Commit(ctx)
}

func claimIn(ctx context.Context, tx pgx.Tx, key string) error {
	if _, e := tx.Exec(ctx, `CREATE TABLE IF NOT EXISTS `+claimTable+` (key text PRIMARY KEY)`); e != nil {
		return e
	}
	_, e := tx.Exec(ctx, `INSERT INTO `+claimTable+` (key) VALUES ($1) ON CONFLICT DO NOTHING`, key)
	return e
}

// Claimed reports whether this destination carries the claim for key. Read-only.
func (s *PGStore) Claimed(ctx context.Context, key string) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var table *string
	if e := s.pool.QueryRow(ctx, `SELECT to_regclass($1)::text`, claimTable).Scan(&table); e != nil || table == nil {
		return false, e
	}
	var found bool
	e := s.pool.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM `+claimTable+` WHERE key = $1)`, key).Scan(&found)
	return found, e
}

// Unclaim removes the claim for key once its intent is settled; a leftover claim is harmless.
func (s *PGStore) Unclaim(ctx context.Context, key string) error {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var table *string
	if e := s.pool.QueryRow(ctx, `SELECT to_regclass($1)::text`, claimTable).Scan(&table); e != nil || table == nil {
		return e
	}
	_, e := s.pool.Exec(ctx, `DELETE FROM `+claimTable+` WHERE key = $1`, key)
	return e
}

// SchemaRecordBytes is what the logical inventory already bills for applied migration records. A
// restore's schema allowance covers migrations not yet applied, so it is taken off the allowance: an
// exact retry after the migrations committed asks for no more than the first attempt (T44 review 4).
func (s *PGStore) SchemaRecordBytes(ctx context.Context) (int64, error) {
	inv, e := s.Inventory(ctx, math.MaxInt64, nil)
	if e != nil {
		return 0, e
	}
	var total int64
	for _, r := range inv.rows["schema_migrations"] {
		total += r.cost
	}
	return total, nil
}
