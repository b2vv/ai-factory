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
	"aifactory.local/storage/internal/logical"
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
	// T44 review round 5, R5-8: the archive collection is never the maintenance claim collection.
	if *mode != "expire" {
		if e := archive.ValidCollectionName(*collection); e != nil {
			return e
		}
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
		ids := strings.Split(*projects, ",")
		refused, e := notRestorable(d, ids)
		if e != nil {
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
		if e = repo.Save(*name, func(w io.Writer) error { return backup.CreateStream(d, op, a, p, ids, w) }); e != nil {
			return e
		}
		report := map[string]any{"status": "published", "name": *name}
		if len(refused) > 0 {
			report["warning"] = "restore will refuse this whole backup: it contains projects with archive metadata active; keep a coordinated recovery set for them and back up the other projects separately"
			report["not_restorable_projects"] = refused
		}
		return json.NewEncoder(out).Encode(report)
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
	// T44 review round 5 (R5-1, R5-2): one physical connection per destination for the whole run, so
	// inspection, admission, claims and writes reach the servers this run checked; a reconnect fails it.
	env, e := budgetenv.OpenMaintenance(*state, &cfg)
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
	if len(pending) > 0 && (len(pending) != 1 || pending[0].Evidence.Kind != "restore" || pending[0].Evidence.KeyHash != key) {
		return fmt.Errorf("restore refused: %w", ledger.ErrBlocked)
	}
	resuming := len(pending) == 1
	// T44 review round 5 (R5-3, R5-4): the stage records the nonce of the attempt that claims the
	// destinations. Without "claimed:N" nothing but claims was written, so the retry is admitted again
	// from scratch with a new nonce; with it, both destinations must carry claim N.
	stage, nonce := control.StageUnclaimed, ""
	if resuming {
		if stage, nonce, e = control.ParseClaimStage(pending[0].Evidence.PayloadHash); e != nil {
			return fmt.Errorf("restore refused: %w", e)
		}
	}
	claimed := stage == control.StageClaimed
	// One client per destination, used for inspection, admission, claims and writes (T44 review rounds
	// 4 and 5). A direct connection to a Mongo secondary is refused before anything is read from it.
	a, p := env.Mongo, env.Postgres
	if e = a.RequireWritablePrimary(step()); e != nil {
		return e
	}
	if claimed {
		inMongo, e := a.Claimed(nonce, key)
		if e != nil {
			return fmt.Errorf("archive unavailable")
		}
		inPG, e := p.Claimed(step(), nonce, key)
		if e != nil {
			return fmt.Errorf("workflow unavailable")
		}
		if !inMongo || !inPG {
			return fmt.Errorf("restore refused: a destination does not carry this restore's claim; it is not the deployment the interrupted restore wrote")
		}
		// T44 review round 6, R6-4: every later PostgreSQL transaction of this run (inventory,
		// preflight, migrations, rows) re-verifies claim N inside itself.
		p.RequireClaim(nonce, key)
	}
	// T44 review round 6, R6-1: only claims this invocation still has to write are reserved. Every
	// admission writes two new claims (one per destination). Claims N an interrupted "claiming:N"
	// attempt left here are already in the measured usage and are removed before the new ones, so they
	// are credited; a "claimed:N" retry writes none.
	missingClaims := int64(0)
	switch stage {
	case control.StageUnclaimed:
		missingClaims = 2
	case control.StageClaiming:
		inMongo, e := a.Claimed(nonce, key)
		if e != nil {
			return fmt.Errorf("archive unavailable")
		}
		inPG, e := p.Claimed(step(), nonce, key)
		if e != nil {
			return fmt.Errorf("workflow unavailable")
		}
		for _, present := range []bool{inMongo, inPG} {
			if !present {
				missingClaims++
			}
		}
	}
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
	// The input is held for this operation before its intent can be reserved, so no expiry, from this
	// state or another, can remove it while the restore is pending. The hold is this operation's own
	// and goes only when the ledger shows, certainly, that nothing is pending (T44 review rounds 3, 4).
	// The hold is written under the repository lock for the very file opened above (round 5, R5-7).
	owner, e := holdOwner(key, *state)
	if e != nil {
		return e
	}
	if e = repo.Hold(*name, owner, input); e != nil {
		return e
	}
	defer func() {
		if l := d.Budget(); l.Certain() && len(l.Snapshot().Pending) == 0 {
			_ = repo.Release(*name, owner)
		}
	}()
	// T44 S4 (review round 2, finding 1): authority, metadata state, empty destinations and capacity
	// are checked, and the intent reserved, before the first destination write of any kind: claims,
	// the archive-only marker, index creation, migrations or rows.
	provisioned, e := p.Provisioned(step())
	if e != nil {
		return fmt.Errorf("workflow unavailable")
	}
	// T44 review round 5 (R5-8, R5-9): both users must be able to keep the claims before anything is
	// reserved.
	if !claimed {
		if e = p.CheckClaimAccess(step()); e != nil {
			return fmt.Errorf("restore refused before any database change: %w", e)
		}
		if e = a.CheckClaimAccess(step()); e != nil {
			return fmt.Errorf("restore refused before any database change: %w", e)
		}
	}
	walDir := filepath.Join(*state, "ingest", "wal")
	// Nothing is removed before admission. Files an earlier attempt left (journal staging, pending
	// commit, the marker and its staging copy) are counted as usage and are replaced or kept, not added
	// to, so they come off the allowance; the journal open after admission discards the staging (T44
	// review rounds 3 and 4). Applied migration records cost nothing in the logical inventory, so they
	// need no credit (round 5, R5-11). The allowance covers the claims this invocation writes (R5-10,
	// R6-1).
	journalGrowth, leftover, e := ingest.RestoreJournalBytes(walDir)
	if e != nil {
		return e
	}
	allowance := backup.RestoreSchemaAllowance + journalGrowth - leftover
	if allowance < 0 {
		allowance = 0
	}
	allowance += missingClaims * logical.ClaimBytes
	if e = backup.PrepareRestoreFile(d, op, inspectArchive{a}, inspectWorkflow{p, provisioned}, input, time.Now(), allowance, resuming); e != nil {
		json.NewEncoder(out).Encode(map[string]any{"status": "refused_before_any_database_write"})
		return fmt.Errorf("restore refused before any database change: %w", e)
	}
	// Admitted. A new attempt records its nonce, claims the archive (majority-acknowledged: a stale or
	// stepped-down Mongo node fails here, before any PostgreSQL write) and then PostgreSQL, and records
	// that both carry the claim before any other destination write. The retry of a "claiming:N" attempt
	// removes its own claims N and claims again under a new nonce.
	if !claimed {
		// Every admission draws a new nonce, so a nonce is published by one admission only and claims
		// it left on other destinations can never prove this attempt (T44 review round 7). Claims N of
		// an interrupted "claiming:N" attempt found here were credited above; they are removed after
		// admission and before the stage forgets N.
		if stage == control.StageClaiming {
			if e = a.DeleteClaim(nonce, key); e != nil {
				return fmt.Errorf("restore incomplete; keep target offline: archive claim cleanup: %w", e)
			}
			if e = p.DeleteClaim(step(), nonce, key); e != nil {
				return fmt.Errorf("restore incomplete; keep target offline: workflow claim cleanup: %w", e)
			}
		}
		if nonce, e = control.NewClaimNonce(); e != nil {
			return e
		}
		if e = d.AdvanceRestore(control.ClaimingStage(nonce)); e != nil {
			return fmt.Errorf("restore incomplete; keep target offline: %w", e)
		}
		if e = a.Claim(nonce, key); e != nil {
			return fmt.Errorf("restore incomplete; keep target offline: archive claim: %w", e)
		}
		if e = p.Claim(step(), nonce, key); e != nil {
			return fmt.Errorf("restore incomplete; keep target offline: workflow claim: %w", e)
		}
		p.RequireClaim(nonce, key)
		if e = d.AdvanceRestore(control.ClaimedStage(nonce)); e != nil {
			return fmt.Errorf("restore incomplete; keep target offline: %w", e)
		}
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
	if e = a.EnsureIndexes(step()); e != nil {
		return fmt.Errorf("restore incomplete; keep target offline: archive indexes: %w", e)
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
	// Settled: this attempt's claims go, and only they (T44 review round 6, R6-2): a claim of another
	// nonce for the same operation key may be the live proof of another state's pending restore. A
	// leftover claim is billed and its nonce never satisfies another attempt.
	_ = p.DeleteClaim(step(), nonce, key)
	p.RequireClaim("", "")
	_ = a.DeleteClaim(nonce, key)
	return json.NewEncoder(out).Encode(map[string]any{"status": "restored", "result": result})
}

// notRestorable lists the projects whose archive metadata is active. A restore refuses a snapshot that
// contains any of them (T44 S3), so create says so when the backup is made, not when it is needed. The
// backup is still published: the workflow rollback reads it as evidence.
func notRestorable(d *control.Durable, projects []string) ([]string, error) {
	var refused []string
	for _, id := range projects {
		_, active, e := d.ArchiveState(id)
		if e != nil {
			return nil, e
		}
		if active {
			refused = append(refused, id)
		}
	}
	return refused, nil
}

// holdOwner names this operation's hold: its intent key and its state directory, absolute and
// symlink-resolved, so two states given as the same relative path from different directories never
// share a hold (T44 review round 5, R5-6).
func holdOwner(key, state string) (string, error) {
	abs, e := filepath.Abs(state)
	if e != nil {
		return "", e
	}
	if abs, e = filepath.EvalSymlinks(abs); e != nil {
		return "", e
	}
	sum := sha256.Sum256([]byte(key + "\x00" + abs))
	return hex.EncodeToString(sum[:16]), nil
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
