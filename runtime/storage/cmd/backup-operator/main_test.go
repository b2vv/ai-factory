package main

import (
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	ledger "aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/control"
)

// T43 S4: restore charges the shared durable ledger, not per-process local accounting. Without the
// ledger in the state directory it refuses before touching either database.
func TestRestoreRefusesWithoutSharedLedger(t *testing.T) {
	state := t.TempDir()
	dir, err := filepath.EvalSymlinks(t.TempDir()) // the backup repository refuses symlinked paths
	if err != nil || os.Chmod(dir, 0700) != nil {
		t.Fatal(err)
	}
	ctl, err := control.Initialize(state) // control state without budget.bin
	if err != nil {
		t.Fatal(err)
	}
	ctl.Close()
	secretFile := func(name, value string) string {
		p := filepath.Join(t.TempDir(), name)
		if err := os.WriteFile(p, []byte(value), 0600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	args := []string{"-mode", "restore", "-state", state, "-directory", dir, "-name", "s.backup", "-exclusive-window",
		"-mongo-db", "db", "-mongo-collection", "c",
		"-mongo-uri-file", secretFile("m", "mongodb://127.0.0.1:1/"), "-pg-dsn-file", secretFile("p", "postgres://127.0.0.1:1/x")}
	err = run(args, io.Discard)
	if err == nil || !strings.Contains(err.Error(), "budget") {
		t.Fatal("restore must require the shared ledger", err)
	}
}

// T44: the operator is enabled. An incomplete invocation exits 1 before reading any file or database
// and does not create the state.
func TestMainRefusesIncompleteArguments(t *testing.T) {
	if os.Getenv("FACTORY_SYNTHETIC_BACKUP_MAIN") == "1" {
		os.Args = []string{"backup-operator", "-mode", "create", "-state", os.Getenv("FACTORY_SYNTHETIC_STATE")}
		main()
		return
	}
	state := filepath.Join(t.TempDir(), "must-remain-absent")
	cmd := exec.Command(os.Args[0], "-test.run=^TestMainRefusesIncompleteArguments$")
	cmd.Env = append(os.Environ(), "FACTORY_SYNTHETIC_BACKUP_MAIN=1", "FACTORY_SYNTHETIC_STATE="+state)
	out, err := cmd.CombinedOutput()
	var exit *exec.ExitError
	if !errors.As(err, &exit) || exit.ExitCode() != 1 || !strings.Contains(string(out), "explicit mode, state, database, collection and exclusive window required") {
		t.Fatalf("exit %v: %s", err, out)
	}
	if _, err := os.Stat(state); !os.IsNotExist(err) {
		t.Fatal("refusal touched state", err)
	}
}

// T44 S4 (review round 2, finding 2): the restore intent names the snapshot and both destinations;
// credentials do not change it, any other destination does.
func TestRestoreKeyBindsSnapshotAndDestinations(t *testing.T) {
	base := func(digest, uri, db, coll, dsn string, resolved ...string) string {
		pgDestination := `["x","public","u","10.0.0.1",5432]`
		if len(resolved) > 0 {
			pgDestination = resolved[0]
		}
		k, err := restoreKey(digest, uri, db, coll, dsn, pgDestination)
		if err != nil {
			t.Fatal(err)
		}
		return k
	}
	a := base("s1", "mongodb://u:p@h1:27017,h2:27017/?replicaSet=r", "db", "c", "postgres://u:p@pg:5432/x?search_path=a")
	if a != base("s1", "mongodb://other:secret@H2:27017,h1:27017/admin?replicaSet=r", "db", "c", "postgres://v:q@pg:5432/x?search_path=a") {
		t.Fatal("credentials or host order changed the destination identity")
	}
	for name, k := range map[string]string{
		"snapshot":          base("s2", "mongodb://h1:27017,h2:27017", "db", "c", "postgres://pg:5432/x?search_path=a"),
		"mongo host":        base("s1", "mongodb://h3:27017", "db", "c", "postgres://pg:5432/x?search_path=a"),
		"database":          base("s1", "mongodb://h1:27017,h2:27017", "db2", "c", "postgres://pg:5432/x?search_path=a"),
		"collection":        base("s1", "mongodb://h1:27017,h2:27017", "db", "c2", "postgres://pg:5432/x?search_path=a"),
		"pg database":       base("s1", "mongodb://h1:27017,h2:27017", "db", "c", "postgres://pg:5432/y?search_path=a"),
		"pg schema":         base("s1", "mongodb://h1:27017,h2:27017", "db", "c", "postgres://pg:5432/x?search_path=b"),
		"mongo srv service": base("s1", "mongodb+srv://u:p@h1/?srvServiceName=other", "db", "c", "postgres://u:p@pg:5432/x?search_path=a"),
		"pg host":           base("s1", "mongodb://h1:27017,h2:27017", "db", "c", "postgres://pg2:5432/x?search_path=a"),
		// T44 review N2: same DSN text, another role whose default search path resolves elsewhere.
		"resolved pg schema": base("s1", "mongodb://h1:27017,h2:27017", "db", "c", "postgres://pg:5432/x?search_path=a", `["x","role_b","b","10.0.0.1",5432]`),
	} {
		if k == a {
			t.Fatal("restore key ignores the", name)
		}
	}
}

// T44 review round 2: options that select a deployment are part of the Mongo identity; secrets are not.
func TestRestoreKeyMongoOptions(t *testing.T) {
	k := func(uri string) string {
		key, err := restoreKey("s", uri, "db", "c", "postgres://pg:5432/x", "d")
		if err != nil {
			t.Fatal(err)
		}
		return key
	}
	if k("mongodb+srv://h/?srvServiceName=a") == k("mongodb+srv://h/?srvServiceName=b") {
		t.Fatal("srvServiceName ignored")
	}
	if k("mongodb://h/?replicaSet=r&tlsCertificateKeyFilePassword=x") != k("mongodb://h/?tlsCertificateKeyFilePassword=y&replicaSet=r") {
		t.Fatal("a secret option or option order changed the identity")
	}
	// T44 review round 3: the driver keeps one value of a repeated option, so two orders of the same
	// repeated key would name different deployments with one key. A repeated key is refused.
	for _, uri := range []string{"mongodb://a,b/?replicaSet=one&replicaSet=two", "mongodb://a/?replicaSet=one&replicaset=two"} {
		if _, err := restoreKey("s", uri, "db", "c", "postgres://pg:5432/x", "d"); err == nil {
			t.Fatal("repeated option accepted", uri)
		}
	}
	if k("mongodb://h/?readPreferenceTags=dc:a&readPreferenceTags=dc:b") == k("mongodb://h/?readPreferenceTags=dc:b&readPreferenceTags=dc:a") {
		t.Fatal("ordered readPreferenceTags lost their order")
	}
}

// T44 review round 2: expiry never deletes a backup while a restore or rollback is unfinished.
func TestExpireRefusesWhilePendingMaintenance(t *testing.T) {
	state := t.TempDir()
	if err := refusePendingMaintenance(state); err != nil {
		t.Fatal("no ledger", err)
	}
	l, err := ledger.Initialize(filepath.Join(state, "budget.bin"), ledger.Policy{LiveCap: 1 << 30}, func() (ledger.Sample, error) { return ledger.LocalSample(state, 1<<30) })
	if err != nil {
		t.Fatal(err)
	}
	if err = l.Reserve(ledger.Evidence{Kind: "restore", KeyHash: "k"}, 1); err != nil {
		t.Fatal(err)
	}
	l.Close()
	if err = refusePendingMaintenance(state); err == nil || !strings.Contains(err.Error(), "restore") {
		t.Fatal("expiry allowed during a pending restore", err)
	}
}

// T44 review round 5, R5-6: the restore hold names its state directory by absolute, symlink-resolved
// path, so two operators started from different directories with the same relative "-state state"
// own different holds.
func TestHoldOwnerResolvesRelativeState(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	owner := func(dir string) string {
		if err := os.MkdirAll(filepath.Join(dir, "state"), 0700); err != nil {
			t.Fatal(err)
		}
		t.Chdir(dir)
		o, err := holdOwner("same-key", "state")
		if err != nil {
			t.Fatal(err)
		}
		return o
	}
	a, b := owner(filepath.Join(root, "a")), owner(filepath.Join(root, "b"))
	if a == b {
		t.Fatal("two state directories given as the same relative path share one hold owner")
	}
	if again := owner(filepath.Join(root, "a")); again != a {
		t.Fatal("the same state directory gave another owner")
	}
}

// T44 review round 5, R5-8: an archive collection in the maintenance namespace is refused before any
// file or database is read.
func TestRefusesMaintenanceCollectionName(t *testing.T) {
	state := t.TempDir()
	for _, name := range []string{"storage_maintenance_claims", "storage_maintenance_other"} {
		for _, mode := range []string{"create", "restore"} {
			err := run([]string{"-mode", mode, "-state", state, "-directory", filepath.Join(t.TempDir(), "absent"), "-name", "s.backup",
				"-exclusive-window", "-mongo-db", "db", "-mongo-collection", name, "-projects", "p",
				"-mongo-uri-file", "absent", "-pg-dsn-file", "absent"}, io.Discard)
			if err == nil || !strings.Contains(err.Error(), "reserved for maintenance claims") {
				t.Fatal("maintenance collection name accepted", mode, name, err)
			}
		}
	}
}
