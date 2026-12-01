// backup-operator is an explicit offline operator command, not an agent hook.
package main

import (
	"crypto/sha256"
	"encoding/hex"
	"path/filepath"

	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/backup"
	ledger "aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/budgetenv"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/ingest"
	"aifactory.local/storage/internal/registry"
	"aifactory.local/storage/internal/workflow"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
	"syscall"
	"time"
)

func secret(path string) (string, error) {
	fd, e := syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW, 0)
	if e != nil {
		return "", fmt.Errorf("credential file unavailable")
	}
	f := os.NewFile(uintptr(fd), path)
	defer f.Close()
	st, e := f.Stat()
	if e != nil || !st.Mode().IsRegular() || st.Mode().Perm()&0077 != 0 || st.Size() > 16384 {
		return "", fmt.Errorf("private bounded credential file required")
	}
	b, e := io.ReadAll(io.LimitReader(f, 16385))
	if e != nil {
		return "", fmt.Errorf("credential read failed")
	}
	return strings.TrimSpace(string(b)), nil
}

// backupsEnabled stays false until backups and restore are accepted on their own task: T43 ships the
// storage beta without them (owner decision 2026-12-01, review round 2). The code and its unit tests
// are kept; tests switch it on explicitly.
var backupsEnabled = false

var errBackupDeferred = errors.New("backup-operator: deferred to a separate task; backups and restore are disabled in this release")

func run(args []string, out io.Writer) error {
	if !backupsEnabled {
		return errBackupDeferred
	}
	fs := flag.NewFlagSet("backup-operator", flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	mode := fs.String("mode", "", "create, restore or expire")
	state := fs.String("state", "", "current control directory")
	directory := fs.String("directory", "", "existing private backup directory")
	name := fs.String("name", "", "snapshot.backup")
	mongoFile := fs.String("mongo-uri-file", "", "private Mongo URI file")
	pgFile := fs.String("pg-dsn-file", "", "private PG DSN file")
	db := fs.String("mongo-db", "", "explicit archive database")
	collection := fs.String("mongo-collection", "", "explicit archive collection")
	projects := fs.String("projects", "", "comma-separated project UUIDs for create")
	exclusive := fs.Bool("exclusive-window", false, "operator confirms no other writers to either database")
	budget := fs.Int64("budget-bytes", config.DefaultBackupBudget, "aggregate backup budget")
	headroom := fs.Int64("free-headroom", config.DefaultFreeHeadroom, "free-space floor")
	if e := fs.Parse(args); e != nil {
		return e
	}
	if fs.NArg() != 0 || !*exclusive || *state == "" || (*mode != "expire" && (*db == "" || *collection == "")) || (*mode != "create" && *mode != "restore" && *mode != "expire") {
		return fmt.Errorf("explicit mode, state, database, collection and exclusive window required")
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
	repo, e := backup.OpenRepository(*directory, *budget, *headroom)
	if e != nil {
		return e
	}
	defer repo.Close()
	if *mode == "expire" {
		result, err := repo.Expire(time.Now())
		status := "expired"
		if err != nil {
			status = "incomplete"
		}
		if e := json.NewEncoder(out).Encode(map[string]any{"status": status, "result": result}); e != nil {
			return e
		}
		return err
	}

	uri, e := secret(*mongoFile)
	if e != nil {
		return e
	}
	dsn, e := secret(*pgFile)
	if e != nil {
		return e
	}
	var input *os.File
	if *mode == "restore" {
		// T43 S4: restore charges the shared durable ledger in the state directory (the same one
		// the server and the other offline helpers use), measured over the same backends through
		// inspection-only adapters.
		cfg := config.Default()
		cfg.MongoEnabled, cfg.MongoURI, cfg.MongoDB, cfg.MongoCollection = true, uri, *db, *collection
		cfg.PostgresEnabled, cfg.PostgresDSN = true, dsn
		env, e := budgetenv.OpenOffline(*state, &cfg)
		if e != nil {
			return fmt.Errorf("shared budget ledger unavailable: %w", e)
		}
		defer env.Close()
		if e = d.AttachBudget(env.DetachLedger()); e != nil {
			return e
		}
		// T43 S7: validate the whole snapshot before any adapter that may create indexes or apply
		// migrations is opened, so a bad snapshot changes nothing in either database.
		input, e = repo.Open(*name)
		if e != nil {
			return e
		}
		defer input.Close()
		if e = backup.VerifyFile(input, time.Now()); e != nil {
			json.NewEncoder(out).Encode(map[string]any{"status": "refused_invalid_snapshot"})
			return fmt.Errorf("snapshot refused before any database change: %w", e)
		}
		digest, e := fileDigest(input)
		if e != nil {
			return e
		}
		// Only an unfinished restore of this same snapshot may be resumed; any other pending
		// reservation blocks the restore until it is reconciled.
		if p := d.Budget().Snapshot().Pending; len(p) > 0 && (len(p) != 1 || p[0].Evidence != (ledger.Evidence{Kind: "restore", KeyHash: digest})) {
			return fmt.Errorf("restore refused: %w", ledger.ErrBlocked)
		}
		d.SetRestoreSnapshot(digest)
		// T43 S7: archive writes outside the intake end receipt-journal absence inference.
		if e = ingest.MarkArchiveOnlyWrites(filepath.Join(*state, "ingest", "wal")); e != nil {
			return e
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	a, e := archive.OpenMongo(ctx, uri, *db, *collection)
	if e != nil {
		return fmt.Errorf("archive unavailable")
	}
	defer a.Close()
	p, e := workflow.OpenPostgres(ctx, dsn)
	if e != nil {
		return fmt.Errorf("workflow unavailable or schema incompatible")
	}
	defer p.Close()
	op := registry.Principal{ID: "local-operator", Kind: registry.Operator}
	if *mode == "create" {
		if *projects == "" {
			return fmt.Errorf("explicit project list required")
		}
		if e = repo.Save(*name, func(w io.Writer) error { return backup.CreateStream(d, op, a, p, strings.Split(*projects, ","), w) }); e != nil {
			return e
		}
		return json.NewEncoder(out).Encode(map[string]string{"status": "published", "name": *name})
	}
	result, e := backup.RestoreFile(d, op, a, p, input, time.Now())
	if e != nil {
		json.NewEncoder(out).Encode(map[string]any{"status": "incomplete_keep_offline", "result": result})
		return fmt.Errorf("restore incomplete; keep target offline: %w", e)
	}
	return json.NewEncoder(out).Encode(map[string]any{"status": "restored", "result": result})
}
func main() {
	if e := run(os.Args[1:], os.Stdout); e != nil {
		fmt.Fprintln(os.Stderr, e)
		if errors.Is(e, errBackupDeferred) {
			os.Exit(2)
		}
		os.Exit(1)
	}
}

// fileDigest is the SHA-256 of the whole snapshot; it names the restore intent. input is left at
// its start.
func fileDigest(input *os.File) (string, error) {
	if _, e := input.Seek(0, io.SeekStart); e != nil {
		return "", e
	}
	h := sha256.New()
	if _, e := io.Copy(h, input); e != nil {
		return "", e
	}
	if _, e := input.Seek(0, io.SeekStart); e != nil {
		return "", e
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}
