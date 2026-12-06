package workflow

import (
	"aifactory.local/storage/internal/logical"
	"context"
	"encoding/json"
	"fmt"
	"github.com/jackc/pgx/v5"
	"sort"
)

const MaxSnapshotBytes = 8 << 20
const MaxSnapshotTasks = 10000

type SnapshotStore interface {
	Store
	Snapshot(project string) ([]Task, error)
	Replace(project string, tasks []Task) error
}

func canonicalTasks(tasks []Task) ([]byte, error) {
	if len(tasks) > MaxSnapshotTasks {
		return nil, fmt.Errorf("workflow: snapshot task limit exceeded")
	}
	rows := append([]Task{}, tasks...)
	sort.Slice(rows, func(i, j int) bool { return rows[i].ID < rows[j].ID })
	for i, t := range rows {
		if t.ID == "" || t.Version < 1 || (i > 0 && rows[i-1].ID == t.ID) {
			return nil, fmt.Errorf("workflow: invalid or duplicate stable task ID/version")
		}
	}
	b, e := json.Marshal(rows)
	if e != nil {
		return nil, e
	}
	if len(b) > MaxSnapshotBytes {
		return nil, fmt.Errorf("workflow: snapshot byte limit exceeded")
	}
	return b, nil
}

func (s *PGStore) Snapshot(project string) ([]Task, error) {
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	rows, e := s.pool.Query(ctx, `SELECT id,version,fields FROM workflow_tasks WHERE project=$1 ORDER BY id LIMIT $2`, project, MaxSnapshotTasks+1)
	if e != nil {
		return nil, e
	}
	defer rows.Close()
	tasks := []Task{}
	bytes := 0
	for rows.Next() {
		var t Task
		var raw []byte
		if e = rows.Scan(&t.ID, &t.Version, &raw); e != nil {
			return nil, e
		}
		bytes += len(raw) + len(t.ID) + 32
		if bytes > MaxSnapshotBytes || len(tasks) >= MaxSnapshotTasks {
			return nil, fmt.Errorf("workflow: snapshot limit exceeded")
		}
		if e = json.Unmarshal(raw, &t.Fields); e != nil {
			return nil, e
		}
		tasks = append(tasks, t)
	}
	return tasks, rows.Err()
}

// Replace is used only under the control registry's cutover fence while Markdown
// still owns the project. The entire validated import commits in one transaction.
func (s *PGStore) Replace(project string, tasks []Task) error {
	if _, e := canonicalTasks(tasks); e != nil {
		return e
	}
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	tx, e := s.pool.Begin(ctx)
	if e != nil {
		return e
	}
	defer tx.Rollback(ctx)
	if _, e = tx.Exec(ctx, `DELETE FROM workflow_tasks WHERE project=$1`, project); e != nil {
		return e
	}
	for _, t := range tasks {
		b, e := json.Marshal(t.Fields)
		if e != nil {
			return e
		}
		if _, e = tx.Exec(ctx, `INSERT INTO workflow_tasks(project,id,version,fields) VALUES($1,$2,$3,$4)`, project, t.ID, t.Version, b); e != nil {
			return e
		}
	}
	return tx.Commit(ctx)
}

// ReservationBytes includes every task representation and primary-key tuple.
// It is a known serialized minimum, not PostgreSQL page/index allocation proof.
func ReservationBytes(project string, tasks []Task) (int64, error) {
	if _, e := canonicalTasks(tasks); e != nil {
		return 0, e
	}
	var total int64
	for _, task := range tasks {
		total += logical.Workflow(project, task.ID, task.Version, task.Fields)
	}
	return total, nil
}

// Provisioned reports whether the workflow table exists. Read-only; the restore preflight uses it to
// treat a database the server has not migrated yet as an empty destination (T44 S4).
func (s *PGStore) Provisioned(ctx context.Context) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var name *string
	if e := s.pool.QueryRow(ctx, `SELECT to_regclass('workflow_tasks')::text`).Scan(&name); e != nil {
		return false, e
	}
	return name != nil, nil
}

// DestinationIdentity names the destination this store resolves to: the configured endpoint (host or
// Unix socket directory, and port), the cluster's system identifier, the server port setting,
// database, role, the search_path setting and the schemas it resolves to (current_schemas, which
// decides where unqualified relations are read and created). Read-only. Maintenance intents bind to
// it so a retry through another endpoint, cluster, role, schema or path cannot resume or finish them
// (T44 review N2, N3, round 3). A maintenance pool pins every connection to this identity. A role
// without EXECUTE on pg_control_system() gets an empty system identifier rather than a failure, so
// ordinary start-up keeps working with existing application roles (T44 review round 4); the
// destination claims, not this fingerprint, decide which deployment an interrupted operation wrote.
func (s *PGStore) DestinationIdentity(ctx context.Context) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	c, e := s.pool.Acquire(ctx)
	if e != nil {
		return "", e
	}
	defer c.Release()
	id, e := connIdentity(ctx, c.Conn())
	if e != nil {
		return "", e
	}
	s.pinMu.Lock()
	pinned := s.pinned
	s.pinMu.Unlock()
	if pinned != "" && pinned != id {
		return "", ErrDestinationMoved
	}
	return id, nil
}

func connIdentity(ctx context.Context, c *pgx.Conn) (string, error) {
	var system, db, role, path, schemas, port string
	// Permission is checked when a statement is planned, so the privilege test and the call must be
	// separate statements (T44 review round 4).
	var mayRead bool
	if e := c.QueryRow(ctx, `SELECT has_function_privilege('pg_control_system()', 'execute')`).Scan(&mayRead); e != nil {
		return "", e
	}
	if mayRead {
		if e := c.QueryRow(ctx, `SELECT system_identifier::text FROM pg_control_system()`).Scan(&system); e != nil {
			return "", e
		}
	}
	if e := c.QueryRow(ctx, `SELECT current_database(), current_user, current_setting('search_path'), array_to_string(current_schemas(false), ','), current_setting('port')`).Scan(&db, &role, &path, &schemas, &port); e != nil {
		return "", e
	}
	if schemas == "" {
		return "", fmt.Errorf("workflow: no schema in the search path exists; refusing an unresolved destination")
	}
	conn := c.Config()
	raw, e := json.Marshal([]any{conn.Host, conn.Port, system, port, db, role, path, schemas})
	return string(raw), e
}

// SingleHost refuses a DSN with fallback hosts: a maintenance operation must check and write the
// same server, and a pool may otherwise connect elsewhere between its connections (T44 review).
func SingleHost(dsn string) error {
	cfg, e := pgx.ParseConfig(dsn)
	if e != nil {
		return fmt.Errorf("workflow: invalid DSN")
	}
	// Fallbacks to the same host and port only vary TLS (sslmode=prefer); another host is refused.
	for _, f := range cfg.Fallbacks {
		if f.Host != cfg.Host || f.Port != cfg.Port {
			return fmt.Errorf("workflow: maintenance requires a single-host DSN")
		}
	}
	return nil
}
