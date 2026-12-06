// PGStore is the production structured-workflow backend: a real PostgreSQL-backed
// implementation of the Store interface, used only when a project is explicitly cut over
// to PostgreSQL ownership (D2). Markdown stays authoritative by default; this store holds
// the structured index/working copy for opt-in PG-owned projects.
//
// Concurrency: CAS is optimistic-version fenced in a single statement, so a stale writer
// (wrong expectedVersion) cannot clobber a newer row. This complements the registry's
// authority/cutover epoch fence enforced by the Manager: version fences concurrent task
// writers; the epoch fence stops a pre-cutover writer from landing after a flip.
//
// Availability is a cached flag refreshed by Ping; an enabled-but-down backend reports
// down (never a fabricated healthy) and the Manager fails closed (ErrBlockedPGDown).
package workflow

import (
	"context"
	"embed"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"sync"
	"sync/atomic"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

//go:embed migrations/*.sql migrations/down/*.sql
var migrationFS embed.FS

// ErrSchemaNewerThanImage is returned when the database carries a migration this binary does
// NOT embed, i.e. the DB schema was advanced by a NEWER image. Per acceptance B5 (schema
// version bound to image version), a binary must refuse to operate on a schema it does not
// understand rather than risk corrupting newer state. This is the fail-closed half of the
// binding. The initial migration has a separately gated operator rollback path;
// unknown later migrations still refuse (see deploy/oci/manifest.json schema_binding).
var ErrSchemaNewerThanImage = errors.New("workflow: database schema is newer than this image knows; refusing to run (fail-closed)")

// ErrVersionConflict is returned by CAS when the stored version does not match the
// expected version (optimistic-concurrency fence), so a stale writer is rejected rather
// than overwriting newer state.
var ErrVersionConflict = errors.New("workflow: version conflict (optimistic CAS fence rejected a stale writer)")

// InventoryTimeout bounds one logical inventory pass (Inventory, LogicalBytes).
// A pass reads every managed row, so it gets minutes, not the per-operation
// timeout; callers keep it off request paths (budgetenv measures in the background).
const InventoryTimeout = 5 * time.Minute

// PGStore implements Store against a real PostgreSQL deployment.
type PGStore struct {
	pool      *pgxpool.Pool
	up        atomic.Bool
	opTimeout time.Duration
	pinMu     sync.Mutex
	pinned    string // maintenance pools only: the identity every connection must resolve to
	connected bool   // single-connection stores only: the one physical connection was made
	backend   string // single-connection stores only: the backend session the connection reached
	proof     *claimProof
}

// claimProof is the claim every transaction of a single-connection store re-verifies once the
// operation has proved (or written) it, so the proof and the statements it authorizes share one
// backend transaction (T44 review round 6, R6-4).
type claimProof struct{ nonce, op string }

// ErrDestinationMoved is returned when a maintenance pool connection resolves to another
// destination than its first connection did.
var ErrDestinationMoved = errors.New("workflow: a connection resolved to another PostgreSQL destination; refusing")

// ErrReconnected is returned by a single-connection store when its one physical connection is gone
// and the pool tries to open another: the new connection could reach another server.
var ErrReconnected = errors.New("workflow: the maintenance connection was lost; refusing a new connection that could reach another server")

// ErrBackendMoved is returned by a transaction of a single-connection store that reached another
// backend session than the connection reached when it was made: a transaction-pooling endpoint can
// hand each transaction of one client connection to another server. Offline maintenance requires a
// session-pinned endpoint (a direct server connection or session pooling).
var ErrBackendMoved = errors.New("workflow: the maintenance connection reached another PostgreSQL backend session; a session-pinned endpoint (a direct server or session pooling, not transaction pooling) is required")

// ErrUncheckedStatement is returned when a statement is sent to a single-connection store outside its
// checked transaction helper (inTx). Every maintenance statement must re-read the backend identity
// first; a statement that did not would run unverified on whatever backend a proxy chose.
var ErrUncheckedStatement = errors.New("workflow: statement outside a checked maintenance transaction; refusing")

// OpenPostgres connects, verifies the connection, and applies migrations. It returns an
// error if the backend is unreachable or migrations fail, so an enabled-but-broken backend
// never starts as if healthy.
func OpenPostgres(ctx context.Context, dsn string) (*PGStore, error) {
	return openPostgres(ctx, dsn, openMigrate)
}

// OpenPostgresForMaintenance connects without creating or upgrading schema. A
// rollback command must never silently migrate up before evaluating a down step.
func OpenPostgresForMaintenance(ctx context.Context, dsn string) (*PGStore, error) {
	return openPostgres(ctx, dsn, openPinned)
}

// OpenPostgresSingle is OpenPostgresForMaintenance over exactly one physical connection for the
// store's lifetime: the pool holds at most one, never expires it, and refuses every later one,
// whatever it resolves to. A connection is bound to one server, so a route change can neither move
// an offline restore or rollback to another deployment in the middle of a run nor let inspection,
// claims and writes reach different servers (T44 review round 5, R5-2). Any reconnect fails the run.
// Callers must never need two connections at once.
func OpenPostgresSingle(ctx context.Context, dsn string) (*PGStore, error) {
	return openPostgres(ctx, dsn, openSingle)
}

type openMode int

const (
	openMigrate openMode = iota
	openPinned
	openSingle
)

// singleConnection makes cfg hold one physical connection that never expires: no minimum, no idle or
// lifetime expiry and no background health check that could replace it.
func singleConnection(cfg *pgxpool.Config) {
	const forever = 100 * 365 * 24 * time.Hour
	cfg.MaxConns, cfg.MinConns, cfg.MinIdleConns = 1, 0, 0
	cfg.MaxConnIdleTime, cfg.MaxConnLifetime, cfg.MaxConnLifetimeJitter = forever, forever, 0
	cfg.HealthCheckPeriod = forever
}

func openPostgres(ctx context.Context, dsn string, mode openMode) (*PGStore, error) {
	cfg, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		return nil, err
	}
	applyMigrations := mode == openMigrate
	s := &PGStore{opTimeout: 5 * time.Second}
	if mode == openSingle {
		singleConnection(cfg)
	}
	if !applyMigrations {
		// A maintenance pool is pinned to the destination its first connection resolves to: a later
		// connection that DNS or a proxy routes to another cluster, database, role or schema is
		// refused, so inspection, admission, writes and completion see one destination (T44 review 3).
		cfg.AfterConnect = func(ctx context.Context, c *pgx.Conn) error {
			if mode == openSingle {
				s.pinMu.Lock()
				again := s.connected
				s.connected = true
				s.pinMu.Unlock()
				if again {
					return ErrReconnected
				}
				backend, e := backendIdentity(ctx, c)
				if e != nil {
					return e
				}
				s.pinMu.Lock()
				s.backend = backend
				s.pinMu.Unlock()
			}
			id, e := connIdentity(ctx, c, c.Config().Host, c.Config().Port)
			if e != nil {
				return e
			}
			s.pinMu.Lock()
			defer s.pinMu.Unlock()
			if s.pinned == "" {
				s.pinned = id
				return nil
			}
			if id != s.pinned {
				return ErrDestinationMoved
			}
			return nil
		}
	}
	if mode == openSingle {
		// T44 review round 6, R6-4: nothing reaches the one connection except through inTx, whose
		// transactions first re-read the backend identity recorded at connect.
		cfg.PrepareConn = func(ctx context.Context, _ *pgx.Conn) (bool, error) {
			if ctx.Value(checkedKey{}) == nil {
				return true, ErrUncheckedStatement
			}
			return true, nil
		}
	}
	pool, err := pgxpool.NewWithConfig(ctx, cfg)
	if err != nil {
		return nil, err
	}
	s.pool = pool
	if err := s.Ping(ctx); err != nil {
		pool.Close()
		return nil, err
	}
	if applyMigrations {
		if err := s.migrate(ctx); err != nil {
			pool.Close()
			return nil, err
		}
	}
	return s, nil
}

// Migrate applies the embedded migrations on a store opened for maintenance, after the caller has
// checked which destination the connection resolves to (T44 review round 2).
func (s *PGStore) Migrate(ctx context.Context) error { return s.migrate(ctx) }

// migrate applies embedded SQL migrations in lexical order, each once, tracked in a
// schema_migrations table inside a transaction. Every statement runs in a checked transaction (inTx),
// so on a maintenance store each one reaches the backend session the run checked (R6-4).
func (s *PGStore) migrate(ctx context.Context) error {
	mctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	entries, err := migrationFS.ReadDir("migrations")
	if err != nil {
		return err
	}
	names := make([]string, 0, len(entries))
	for _, e := range entries {
		if !e.IsDir() {
			names = append(names, e.Name())
		}
	}
	sort.Strings(names)
	known := make(map[string]bool, len(names))
	for _, n := range names {
		known[n] = true
	}
	err = s.inTx(mctx, pgx.TxOptions{}, func(tx pgx.Tx) error {
		if _, err := tx.Exec(mctx, `CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())`); err != nil {
			return err
		}
		// Binding guard (B5): refuse to run if the DB already carries a migration this binary does
		// not embed (a newer image advanced the schema). Checked BEFORE applying, so a downgraded
		// binary never writes against a newer schema it cannot understand.
		rows, err := tx.Query(mctx, `SELECT name FROM schema_migrations`)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var dbName string
			if err := rows.Scan(&dbName); err != nil {
				return err
			}
			if !known[dbName] {
				return fmt.Errorf("%w: DB has migration %q not embedded in this image (embedded through %q)", ErrSchemaNewerThanImage, dbName, lastOf(names))
			}
		}
		return rows.Err()
	})
	if err != nil {
		return err
	}
	for _, name := range names {
		if name == ArchiveMetadataMigration {
			continue
		} // explicit control-witness upgrade only
		sqlBytes, err := migrationFS.ReadFile("migrations/" + name)
		if err != nil {
			return err
		}
		err = s.inTx(mctx, pgx.TxOptions{}, func(tx pgx.Tx) error {
			if _, err := tx.Exec(mctx, `SELECT pg_advisory_xact_lock(170113,0)`); err != nil {
				return err
			}
			var exists bool
			if err := tx.QueryRow(mctx, `SELECT EXISTS(SELECT 1 FROM schema_migrations WHERE name=$1)`, name).Scan(&exists); err != nil {
				return err
			}
			if exists {
				return nil
			}
			if _, err := tx.Exec(mctx, string(sqlBytes)); err != nil {
				return err
			}
			_, err := tx.Exec(mctx, `INSERT INTO schema_migrations(name) VALUES($1)`, name)
			return err
		})
		if err != nil {
			return err
		}
	}
	return nil
}

func lastOf(ss []string) string {
	if len(ss) == 0 {
		return "(none)"
	}
	return ss[len(ss)-1]
}

// SchemaVersion reports the number of migrations embedded in THIS binary (the schema version
// the image understands). It is recorded in the OCI manifest's schema_binding and lets the
// composition root surface the image<->schema binding (B5).
func SchemaVersion() int {
	entries, err := migrationFS.ReadDir("migrations")
	if err != nil {
		return 0
	}
	n := 0
	for _, e := range entries {
		if !e.IsDir() {
			n++
		}
	}
	return n
}

// Ping refreshes and returns the real backend availability. A ping reads and writes nothing, so a
// single-connection store admits it outside a checked transaction; on such a store the first ping
// makes the one connection and records its backend identity.
func (s *PGStore) Ping(ctx context.Context) error {
	pctx, cancel := context.WithTimeout(context.WithValue(ctx, checkedKey{}, true), s.opTimeout)
	defer cancel()
	err := s.pool.Ping(pctx)
	s.up.Store(err == nil)
	return err
}

// WALPosition returns the cluster's current write-ahead-log position. Every committed
// write advances it, so an unchanged position proves nothing was written in between.
func (s *PGStore) WALPosition(ctx context.Context) (string, error) {
	pctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var lsn string
	err := s.inTx(pctx, pgx.TxOptions{AccessMode: pgx.ReadOnly}, func(tx pgx.Tx) error {
		return tx.QueryRow(pctx, `SELECT pg_current_wal_lsn()::text`).Scan(&lsn)
	})
	return lsn, err
}

// Available reports the last observed backend state (refreshed by Ping).
func (s *PGStore) Available() bool { return s.up.Load() }

// Get returns the stored task and distinguishes absence from a backend or decode error.
func (s *PGStore) Get(project, id string) (Task, bool, error) {
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	var t Task
	var raw []byte
	err := s.pool.QueryRow(ctx, `SELECT version, fields FROM workflow_tasks WHERE project=$1 AND id=$2`, project, id).Scan(&t.Version, &raw)
	if errors.Is(err, pgx.ErrNoRows) {
		s.up.Store(true)
		return Task{}, false, nil
	}
	if err != nil {
		s.up.Store(false)
		return Task{}, false, err
	}
	if err := json.Unmarshal(raw, &t.Fields); err != nil {
		return Task{}, false, fmt.Errorf("workflow: invalid stored fields: %w", err)
	}
	t.ID = id
	s.up.Store(true)
	return t, true, nil
}

// CAS writes t only if the currently-stored version equals expectedVersion (0 for a
// brand-new task). It is a single optimistic-concurrency statement: a mismatched version
// changes no row and returns ErrVersionConflict, so a stale writer never overwrites newer
// state. Any backend error marks the store unavailable and is returned (never swallowed).
func (s *PGStore) CAS(project string, t Task, expectedVersion int64) error {
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	fields, err := json.Marshal(t.Fields)
	if err != nil {
		return err
	}
	if expectedVersion < 0 || t.Version != expectedVersion+1 || t.Version <= 0 || t.ID == "" {
		return ErrVersionConflict
	}
	var changed int64
	if expectedVersion == 0 {
		tag, e := s.pool.Exec(ctx, `INSERT INTO workflow_tasks (project,id,version,fields) VALUES ($1,$2,$3,$4) ON CONFLICT (project,id) DO NOTHING`, project, t.ID, t.Version, fields)
		err = e
		changed = tag.RowsAffected()
	} else {
		tag, e := s.pool.Exec(ctx, `UPDATE workflow_tasks SET version=$3, fields=$4 WHERE project=$1 AND id=$2 AND version=$5`, project, t.ID, t.Version, fields, expectedVersion)
		err = e
		changed = tag.RowsAffected()
	}
	if err != nil {
		s.up.Store(false)
		return err
	}
	s.up.Store(true)
	if changed == 0 {
		return ErrVersionConflict
	}
	return nil
}

// StorageBytes returns the PostgreSQL database's on-disk size, so the capacity meter can
// account the PG index/working-copy toward the D4 live-data cap (it was previously omitted).
// An error is returned (never a silent 0) so the caller fails closed.
func (s *PGStore) StorageBytes(ctx context.Context) (int64, error) {
	cctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var n int64
	if err := s.pool.QueryRow(cctx, `SELECT pg_database_size(current_database())`).Scan(&n); err != nil {
		return 0, err
	}
	return n, nil
}

// checkedKey marks the context of an acquisition made by inTx; a single-connection store refuses
// every other acquisition (ErrUncheckedStatement).
type checkedKey struct{}

// commitError is a failed COMMIT inside inTx: the transaction may or may not have committed.
type commitError struct{ error }

func (e commitError) Unwrap() error { return e.error }

// backendQuery names the backend session a statement runs in: its process, the server start time and
// the server address and port. Under a transaction-pooling proxy consecutive transactions of one
// client connection can reach different sessions, even on different servers; a session-pinned
// connection keeps one for its lifetime.
const backendQuery = `SELECT pg_backend_pid()::text || '/' || pg_postmaster_start_time()::text || '/' || coalesce(host(inet_server_addr()), 'local') || '/' || coalesce(inet_server_port()::text, 'local')`

func backendIdentity(ctx context.Context, q querier) (string, error) {
	var id string
	e := q.QueryRow(ctx, backendQuery).Scan(&id)
	return id, e
}

// RequireClaim makes every later transaction of this store verify claim nonce of operation op in the
// same transaction, before its own statements: once a restore or rollback holds its claim, each
// statement it authorizes runs only where the claim is (T44 review round 6, R6-4). An empty nonce
// clears the requirement.
func (s *PGStore) RequireClaim(nonce, op string) {
	s.pinMu.Lock()
	defer s.pinMu.Unlock()
	if nonce == "" {
		s.proof = nil
		return
	}
	s.proof = &claimProof{nonce: nonce, op: op}
}

// inTx runs fn in one transaction and commits it. It is the only way a single-connection
// (maintenance) store reaches PostgreSQL: the transaction's first statement re-reads the backend
// identity the connection recorded when it was made and aborts with ErrBackendMoved if it differs, so
// a transaction-pooling endpoint that hands a transaction to another backend session fails the run
// instead of running it unchecked (T44 review round 6, R6-4). When a claim is required
// (RequireClaim), the transaction verifies it next: a read-write transaction locks it. A failed
// COMMIT is returned as a commitError. On other stores inTx is a plain transaction.
func (s *PGStore) inTx(ctx context.Context, opts pgx.TxOptions, fn func(pgx.Tx) error) error {
	s.pinMu.Lock()
	backend, proof := s.backend, s.proof
	s.pinMu.Unlock()
	ctx = context.WithValue(ctx, checkedKey{}, true)
	tx, e := s.pool.BeginTx(ctx, opts)
	if e != nil {
		return e
	}
	defer tx.Rollback(ctx)
	if backend != "" {
		now, e := backendIdentity(ctx, tx)
		if e != nil {
			return e
		}
		if now != backend {
			return ErrBackendMoved
		}
	}
	if proof != nil {
		if opts.AccessMode == pgx.ReadOnly {
			e = readClaimIn(ctx, tx, proof.nonce, proof.op)
		} else {
			e = verifyClaimIn(ctx, tx, proof.nonce, proof.op)
		}
		if e != nil {
			return e
		}
	}
	if e = fn(tx); e != nil {
		return e
	}
	if e = tx.Commit(ctx); e != nil {
		return commitError{e}
	}
	return nil
}

// Close releases the connection pool.
func (s *PGStore) Close() { s.pool.Close() }
