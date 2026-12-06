// migration-operator is explicit offline schema maintenance, never startup logic.
package main

import (
	"aifactory.local/storage/internal/backup"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/budgetenv"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/maintenance"
	"aifactory.local/storage/internal/registry"
	"aifactory.local/storage/internal/workflow"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
	"syscall"
	"time"
)

func privateFile(path string, max int64) (*os.File, error) {
	fd, e := syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW, 0)
	if e != nil {
		return nil, fmt.Errorf("operator input unavailable")
	}
	f := os.NewFile(uintptr(fd), path)
	st, e := f.Stat()
	if e != nil || !st.Mode().IsRegular() || st.Mode().Perm()&0077 != 0 || st.Size() > max {
		f.Close()
		return nil, fmt.Errorf("bounded private input required")
	}
	return f, nil
}
func run(args []string, out io.Writer) error {
	fs := flag.NewFlagSet("migration-operator", flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	state := fs.String("state", "", "current control directory")
	dsnPath := fs.String("pg-dsn-file", "", "private DSN file")
	backupPath := fs.String("backup-file", "", "verified post-cutover snapshot")
	sourcePath := fs.String("sources-file", "", "project to dedicated source path/revision JSON")
	to := fs.Int("to", -1, "target schema, only 0 supported")
	ack := fs.Bool("ack-derived-data-removal", false, "acknowledge verified derived table removal")
	archiveMode := fs.Bool("archive-metadata-v2", false, "explicit archive metadata upgrade")
	apply := fs.Bool("apply", false, "apply archive metadata upgrade")
	project := fs.String("project", "", "archive project")
	configPath := fs.String("config", "", "private explicit backend configuration")
	exclusive := fs.Bool("exclusive-window", false, "external DB and source edits frozen")
	if e := fs.Parse(args); e != nil {
		return e
	}
	if *archiveMode {
		if fs.NArg() != 0 || !*apply || !*exclusive || *state == "" || *project == "" || *configPath == "" || *to != -1 || *ack {
			return fmt.Errorf("archive upgrade requires explicit apply, exclusive window, state, project and private config")
		}
		return runArchiveMigration(*state, *project, *configPath, out)
	}
	if fs.NArg() != 0 || *to != 0 || !*ack || !*exclusive || *state == "" {
		return fmt.Errorf("explicit schema 0, removal acknowledgement and exclusive window required")
	}
	// T43 S5: control.Open creates a missing directory (and then reports it BLOCKED). Refuse a
	// mistyped path before that, so an enabled operator never leaves an empty state behind.
	if st, statErr := os.Stat(*state); statErr != nil || !st.IsDir() {
		return fmt.Errorf("existing control state directory required")
	}
	d, e := control.Open(*state)
	if e != nil {
		return e
	}
	defer d.Close()
	if blocked, _ := d.Blocked(); blocked {
		return control.ErrBlocked
	}
	f, e := privateFile(*dsnPath, 16384)
	if e != nil {
		return e
	}
	raw, e := io.ReadAll(f)
	f.Close()
	if e != nil {
		return e
	}
	// T43 S7: the rollback charges the shared durable ledger like every offline writer. Any
	// unfinished reservation blocks it until reconciled; its own intent is held from after the
	// verification until the schema change is committed and read back.
	// T44 review round 2: the rollback must verify and change one server.
	if e = workflow.SingleHost(strings.TrimSpace(string(raw))); e != nil {
		return e
	}
	cfg := config.Default()
	cfg.PostgresEnabled, cfg.PostgresDSN = true, strings.TrimSpace(string(raw))
	env, e := budgetenv.OpenOffline(*state, &cfg)
	if e != nil {
		return fmt.Errorf("shared budget ledger unavailable: %w", e)
	}
	defer env.Close()
	if e = d.AttachBudget(env.DetachLedger()); e != nil {
		return e
	}
	// T44 S2: the one pending intent a rollback may settle is its own; RollbackWorkflowV1 resumes it
	// only for the same verified snapshot.
	if p := d.Budget().Snapshot().Pending; len(p) > 0 && (len(p) != 1 || p[0].Evidence.Kind != "rollback") {
		return fmt.Errorf("rollback refused: %w", budget.ErrBlocked)
	}
	f, e = privateFile(*sourcePath, 1<<20)
	if e != nil {
		return e
	}
	var sources map[string]maintenance.Source
	dec := json.NewDecoder(f)
	dec.DisallowUnknownFields()
	e = dec.Decode(&sources)
	f.Close()
	if e != nil {
		return e
	}
	inputBackup, e := privateFile(*backupPath, backup.MaxStreamBytes)
	if e != nil {
		return e
	}
	defer inputBackup.Close()
	// The 15 s bound covers opening the pool only. File work (the whole-file digest, parsing the
	// archive proof) is not bounded by it, and each database step has its own timeout in the store
	// (T44 review round 3, finding 6).
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	p, e := workflow.OpenPostgresForMaintenance(ctx, strings.TrimSpace(string(raw)))
	cancel()
	if e != nil {
		return fmt.Errorf("database unavailable or schema incompatible")
	}
	defer p.Close()
	// The input is held before the intent can be reserved, so expiry from any state keeps it while the
	// rollback is pending; the hold goes once no intent is pending (T44 review round 3, finding 5).
	if e = backup.HoldFile(*backupPath); e != nil {
		return e
	}
	defer func() {
		if len(d.Budget().Snapshot().Pending) == 0 {
			_ = backup.ReleaseFile(*backupPath)
		}
	}()
	if e = maintenance.RollbackWorkflowV1(context.Background(), d, p, registry.Principal{ID: "local-operator", Kind: registry.Operator}, inputBackup, sources, *ack); e != nil {
		return e
	}
	return json.NewEncoder(out).Encode(map[string]any{"status": "rolled_back", "from": "verified_workflow_and_optional_derived_index", "to": 0, "migration": "0001_workflow.sql"})
}
func main() {
	if e := run(os.Args[1:], os.Stdout); e != nil {
		fmt.Fprintln(os.Stderr, e)
		os.Exit(1)
	}
}
