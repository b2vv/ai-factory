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
	var tasks []Task
	e := s.inTx(ctx, pgx.TxOptions{AccessMode: pgx.ReadOnly}, func(tx pgx.Tx) error {
		rows, e := tx.Query(ctx, `SELECT id,version,fields FROM workflow_tasks WHERE project=$1 ORDER BY id LIMIT $2`, project, MaxSnapshotTasks+1)
		if e != nil {
			return e
		}
		defer rows.Close()
		tasks = []Task{}
		bytes := 0
		for rows.Next() {
			var t Task
			var raw []byte
			if e = rows.Scan(&t.ID, &t.Version, &raw); e != nil {
				return e
			}
			bytes += len(raw) + len(t.ID) + 32
			if bytes > MaxSnapshotBytes || len(tasks) >= MaxSnapshotTasks {
				return fmt.Errorf("workflow: snapshot limit exceeded")
			}
			if e = json.Unmarshal(raw, &t.Fields); e != nil {
				return e
			}
			tasks = append(tasks, t)
		}
		return rows.Err()
	})
	if e != nil {
		return nil, e
	}
	return tasks, nil
}

// Replace is used only under the control registry's cutover fence while Markdown
// still owns the project. The entire validated import commits in one transaction.
func (s *PGStore) Replace(project string, tasks []Task) error {
	if _, e := canonicalTasks(tasks); e != nil {
		return e
	}
	ctx, cancel := context.WithTimeout(context.Background(), s.opTimeout)
	defer cancel()
	return s.inTx(ctx, pgx.TxOptions{}, func(tx pgx.Tx) error {
		if _, e := tx.Exec(ctx, `DELETE FROM workflow_tasks WHERE project=$1`, project); e != nil {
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
		return nil
	})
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
	e := s.inTx(ctx, pgx.TxOptions{AccessMode: pgx.ReadOnly}, func(tx pgx.Tx) error {
		return tx.QueryRow(ctx, `SELECT to_regclass('workflow_tasks')::text`).Scan(&name)
	})
	return name != nil, e
}

// DestinationIdentity names the destination this store resolves to: the configured endpoint (host or
// Unix socket directory, and port), the server port setting, database, role, the search_path setting
// and the schemas it resolves to (current_schemas, which decides where unqualified relations are read
// and created). Read-only. Maintenance intents bind to it so a retry through another endpoint, role,
// schema or path cannot resume or finish them (T44 review N2, N3, round 3). It reads nothing whose
// visibility depends on a privilege, so granting or revoking one never changes it (T44 review round 5,
// R5-9). Which deployment an operation reached is decided by its single connection and its nonce claim,
// not by this fingerprint.
func (s *PGStore) DestinationIdentity(ctx context.Context) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, s.opTimeout)
	defer cancel()
	var id string
	e := s.inTx(ctx, pgx.TxOptions{AccessMode: pgx.ReadOnly}, func(tx pgx.Tx) error {
		conn := tx.Conn().Config()
		var e error
		id, e = connIdentity(ctx, tx, conn.Host, conn.Port)
		return e
	})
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

func connIdentity(ctx context.Context, q querier, host string, configuredPort uint16) (string, error) {
	var db, role, path, schemas, port string
	if e := q.QueryRow(ctx, `SELECT current_database(), current_user, current_setting('search_path'), array_to_string(current_schemas(false), ','), current_setting('port')`).Scan(&db, &role, &path, &schemas, &port); e != nil {
		return "", e
	}
	if schemas == "" {
		return "", fmt.Errorf("workflow: no schema in the search path exists; refusing an unresolved destination")
	}
	raw, e := json.Marshal([]any{host, configuredPort, port, db, role, path, schemas})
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
