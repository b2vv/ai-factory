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
	"github.com/jackc/pgx/v5"
	"io"
	"net/url"
	"os"
	"sort"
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

func run(args []string, out io.Writer) error {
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
		// T44 review round 2: never delete the input of an unfinished restore or rollback.
		if e = refusePendingMaintenance(*state); e != nil {
			return e
		}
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
	op := registry.Principal{ID: "local-operator", Kind: registry.Operator}
	var cancels []context.CancelFunc
	// Each connection or database step gets its own deadline (T44 review round 2): a long snapshot
	// scan must not use up the time of a later connection.
	step := func() context.Context {
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		cancels = append(cancels, cancel)
		return ctx
	}
	defer func() {
		for _, c := range cancels {
			c()
		}
	}()
	if *mode == "create" {
		// T44 S4: refuse an existing name before reading anything, and read both sources through
		// inspection-only adapters: creating a backup never creates indexes or applies migrations.
		if *projects == "" {
			return fmt.Errorf("explicit project list required")
		}
		if e = repo.Available(*name); e != nil {
			return e
		}
		a, e := archive.OpenMongoForBudget(step(), uri, *db, *collection)
		if e != nil {
			return fmt.Errorf("archive unavailable")
		}
		defer a.Close()
		p, e := workflow.OpenPostgresForMaintenance(step(), dsn)
		if e != nil {
			return fmt.Errorf("workflow unavailable")
		}
		defer p.Close()
		if e = repo.Save(*name, func(w io.Writer) error { return backup.CreateStream(d, op, a, p, strings.Split(*projects, ","), w) }); e != nil {
			return e
		}
		return json.NewEncoder(out).Encode(map[string]string{"status": "published", "name": *name})
	}

	// Restore. A single-host DSN: preflight, measurement and writes must reach the same server.
	if e = workflow.SingleHost(dsn); e != nil {
		return e
	}
	// T43 S4: it charges the shared durable ledger in the state directory (the same one the
	// server and the other offline helpers use), measured through inspection-only adapters.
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
	input, e := repo.Open(*name)
	if e != nil {
		return e
	}
	defer input.Close()
	digest, e := fileDigest(input)
	if e != nil {
		return e
	}
	// T44 S4 (review round 2, finding 2): the intent names the snapshot AND both destinations, so a
	// rerun into other databases can neither resume nor finish a partial restore of these.
	// T44 review N2: the PostgreSQL side is the destination the connection resolves to (database,
	// effective schema, role, server), not only the DSN text.
	pgDestination, e := env.Postgres.DestinationIdentity(step())
	if e != nil {
		return fmt.Errorf("workflow destination unresolved: %w", e)
	}
	key, e := restoreKey(digest, uri, *db, *collection, dsn, pgDestination)
	if e != nil {
		return e
	}
	pending := d.Budget().Snapshot().Pending
	if len(pending) > 0 && (len(pending) != 1 || pending[0].Evidence != (ledger.Evidence{Kind: "restore", KeyHash: key})) {
		return fmt.Errorf("restore refused: %w", ledger.ErrBlocked)
	}
	resuming := len(pending) == 1
	// T43 S7: validate the whole snapshot before any database change. A fresh restore must also be
	// within the age limit; the exact retry of a pending one is not refused for age (T44 review).
	verify := backup.VerifyFile
	if resuming {
		verify = backup.VerifyFileForResume
	}
	if e = verify(input, time.Now()); e != nil {
		json.NewEncoder(out).Encode(map[string]any{"status": "refused_invalid_snapshot"})
		return fmt.Errorf("snapshot refused before any database change: %w", e)
	}
	d.SetRestoreSnapshot(key)
	// The input is held before the intent is reserved, so no expiry, from this state or another, can
	// remove it while the restore is pending. The hold goes once no intent is pending (T44 review 3).
	if e = repo.Hold(*name); e != nil {
		return e
	}
	defer func() {
		if len(d.Budget().Snapshot().Pending) == 0 {
			_ = repo.Release(*name)
		}
	}()
	// T44 S4 (review round 2, finding 1): authority, metadata state, empty destinations and capacity
	// are checked, and the intent reserved, on inspection-only adapters before the first write of
	// any kind: the archive-only marker, index creation, migrations or rows.
	provisioned, e := env.Postgres.Provisioned(step())
	if e != nil {
		return fmt.Errorf("workflow unavailable")
	}
	walDir := filepath.Join(*state, "ingest", "wal")
	// Nothing is removed before admission. Files an earlier attempt left (journal staging, pending
	// commit, the marker) are already counted as usage and are replaced, not added to, so they are
	// taken off the allowance; the journal open after admission discards the staging (T44 review 3).
	journalGrowth, leftover, e := ingest.RestoreJournalBytes(walDir)
	if e != nil {
		return e
	}
	allowance := backup.RestoreSchemaAllowance + journalGrowth - leftover
	if allowance < 0 {
		allowance = 0
	}
	if e = backup.PrepareRestoreFile(d, op, inspectArchive{env.Mongo}, inspectWorkflow{env.Postgres, provisioned}, input, time.Now(), allowance, resuming); e != nil {
		json.NewEncoder(out).Encode(map[string]any{"status": "refused_before_any_write"})
		return fmt.Errorf("restore refused before any database change: %w", e)
	}
	// T43 S7: archive writes outside the intake end receipt-journal absence inference.
	if e = ingest.MarkArchiveOnlyWrites(walDir); e != nil {
		return e
	}
	// T44 S5 (review round 2, finding 4): the destinations are empty, so every receipt-journal entry
	// of a restored project describes a record lost with the database. Retire those the restore does
	// not write back unchanged, carrying their traffic into the lifetime totals, before the restore
	// intent can be released. A rerun finds nothing more to retire.
	// Review N6: without a journal there is nothing to scan; with one, only identities the journal
	// holds for restored projects are kept in memory.
	if journalGrowth > 0 {
		projectSet, keep := map[string]bool{}, map[string]string{}
		if e = backup.ForEachRestored(d, input, time.Now(), func(id string) { projectSet[id] = true }, func(archive.Record) {}); e != nil {
			return e
		}
		candidates, e := ingest.JournalIdentities(walDir, projectSet)
		if e != nil {
			return e
		}
		if len(candidates) > 0 {
			if e = backup.ForEachRestored(d, input, time.Now(), func(string) {}, func(r archive.Record) {
				if k, sum := ingest.ReceiptDigest(r); candidates[k] {
					keep[k] = sum
				}
			}); e != nil {
				return e
			}
			if _, e = ingest.RetireForRestore(walDir, projectSet, keep); e != nil {
				return fmt.Errorf("receipt journal reconciliation failed; keep target offline: %w", e)
			}
		}
	}
	a, e := archive.OpenMongo(step(), uri, *db, *collection)
	if e != nil {
		return fmt.Errorf("archive unavailable")
	}
	defer a.Close()
	// The writing connection is checked to resolve to the inspected destination before it applies
	// any migration (T44 review round 2).
	p, e := workflow.OpenPostgresForMaintenance(step(), dsn)
	if e != nil {
		return fmt.Errorf("workflow unavailable")
	}
	defer p.Close()
	if now, e := p.DestinationIdentity(step()); e != nil || now != pgDestination {
		return fmt.Errorf("restore incomplete; keep target offline: the workflow destination changed during the restore")
	}
	if e = p.Migrate(step()); e != nil {
		return fmt.Errorf("restore incomplete; keep target offline: workflow schema: %w", e)
	}
	// The intent is reserved: the age limit no longer applies to this restore.
	result, e := backup.ResumeRestoreFile(d, op, a, p, input, time.Now())
	if e != nil {
		json.NewEncoder(out).Encode(map[string]any{"status": "incomplete_keep_offline", "result": result})
		return fmt.Errorf("restore incomplete; keep target offline: %w", e)
	}
	return json.NewEncoder(out).Encode(map[string]any{"status": "restored", "result": result})
}

// inspectArchive answers the restore preflight from an adapter that never provisions: emptiness is
// all the preflight asks of Scan, and it never writes.
type inspectArchive struct{ *archive.MongoStore }

func (s inspectArchive) Scan(project string, after *archive.Position) (archive.Window, error) {
	if after != nil {
		return archive.Window{}, errInspectOnly
	}
	empty, e := s.ProjectEmpty(project)
	if e != nil || empty {
		return archive.Window{}, e
	}
	return archive.Window{More: true}, nil
}
func (inspectArchive) Put(archive.Record) error { return errInspectOnly }

// inspectWorkflow treats a database the server has not migrated yet as an empty destination.
type inspectWorkflow struct {
	*workflow.PGStore
	provisioned bool
}

func (s inspectWorkflow) Snapshot(project string) ([]workflow.Task, error) {
	if !s.provisioned {
		return nil, nil
	}
	return s.PGStore.Snapshot(project)
}
func (inspectWorkflow) Replace(string, []workflow.Task) error { return errInspectOnly }
func (inspectWorkflow) InvalidateDerived(string) error        { return errInspectOnly }

var errInspectOnly = errors.New("backup-operator: inspection-only adapter")

// restoreKey binds a restore intent to the snapshot and both destinations. A destination is named by
// its credential-free endpoint: scheme, hosts, database and collection for Mongo; host, port,
// database and search_path for PostgreSQL, plus pgDestination, what the connection resolves to.
func restoreKey(digest, uri, db, collection, dsn, pgDestination string) (string, error) {
	scheme, rest, ok := strings.Cut(uri, "://")
	if !ok {
		return "", fmt.Errorf("invalid Mongo URI")
	}
	// Options can select another deployment under the same hosts (srvServiceName, replicaSet,
	// directConnection, ...): all of them are part of the identity except secrets (T44 review).
	var options []string
	if _, query, found := strings.Cut(rest, "?"); found {
		values, e := url.ParseQuery(query)
		if e != nil {
			return "", fmt.Errorf("invalid Mongo URI options")
		}
		seen := map[string]bool{}
		for k, vs := range values {
			key := strings.ToLower(k)
			// The driver keeps only one value of a repeated option (and treats keys case-
			// insensitively), so a repeated key is ambiguous routing: refuse it rather than name two
			// deployments the same (T44 review 3). readPreferenceTags is an ordered list by design.
			if seen[key] || (len(vs) > 1 && key != "readpreferencetags") {
				return "", fmt.Errorf("Mongo URI option %q is repeated; give it once", key)
			}
			seen[key] = true
			if strings.Contains(key, "password") {
				continue
			}
			options = append(options, key+"="+strings.Join(vs, "\x00"))
		}
		sort.Strings(options)
	}
	if i := strings.IndexAny(rest, "/?"); i >= 0 {
		rest = rest[:i]
	}
	if i := strings.LastIndex(rest, "@"); i >= 0 {
		rest = rest[i+1:]
	}
	hosts := strings.Split(strings.ToLower(rest), ",")
	sort.Strings(hosts)
	pg, e := pgx.ParseConfig(dsn)
	if e != nil {
		return "", fmt.Errorf("invalid PostgreSQL DSN")
	}
	raw, e := json.Marshal([]any{"restore-v2", digest,
		[]any{strings.ToLower(scheme), hosts, options, db, collection},
		[]any{strings.ToLower(pg.Host), pg.Port, pg.Database, pg.RuntimeParams["search_path"], pgDestination}})
	if e != nil {
		return "", e
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}
func main() {
	if e := run(os.Args[1:], os.Stdout); e != nil {
		fmt.Fprintln(os.Stderr, e)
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

// refusePendingMaintenance refuses while the state's ledger holds a restore or rollback intent.
func refusePendingMaintenance(state string) error {
	path := filepath.Join(state, "budget.bin")
	if _, e := os.Lstat(path); os.IsNotExist(e) {
		return nil
	}
	l, e := ledger.Open(path, nil)
	if e != nil {
		return fmt.Errorf("accounting ledger unavailable: %w", e)
	}
	defer l.Close()
	for _, p := range l.Snapshot().Pending {
		if p.Evidence.Kind == "restore" || p.Evidence.Kind == "rollback" {
			return fmt.Errorf("expiry refused: a %s is unfinished and may need its backup", p.Evidence.Kind)
		}
	}
	return nil
}
