package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"aifactory.local/storage/internal/control"
)

// T43 S7 finding 9: the enabled workflow rollback charges the shared durable ledger like every other
// offline writer; without the ledger in the state it refuses before touching the database.
func TestRollbackRequiresSharedLedger(t *testing.T) {
	state := t.TempDir()
	ctl, err := control.Initialize(state) // control state without budget.bin
	if err != nil {
		t.Fatal(err)
	}
	ctl.Close()
	dsn := filepath.Join(t.TempDir(), "dsn")
	if err = os.WriteFile(dsn, []byte("postgres://127.0.0.1:1/x"), 0600); err != nil {
		t.Fatal(err)
	}
	err = run([]string{"-to", "0", "-ack-derived-data-removal", "-exclusive-window", "-state", state, "-pg-dsn-file", dsn,
		"-sources-file", filepath.Join(t.TempDir(), "absent"), "-backup-file", filepath.Join(t.TempDir(), "absent")}, &bytes.Buffer{})
	if err == nil || !strings.Contains(err.Error(), "budget") {
		t.Fatal("rollback must require the shared ledger", err)
	}
}

// T44 review round 5, R5-6: a hold names its state directory by absolute, symlink-resolved path. Two
// operators started from different directories with the same relative "-state state" are two
// operations, so neither can release the other's hold.
func TestHoldOwnerResolvesRelativeState(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	backup := filepath.Join(root, "input.backup")
	if err = os.WriteFile(backup, []byte("x"), 0600); err != nil {
		t.Fatal(err)
	}
	owner := func(dir string) string {
		if err := os.MkdirAll(filepath.Join(dir, "state"), 0700); err != nil {
			t.Fatal(err)
		}
		t.Chdir(dir)
		o, err := holdOwner(backup, "state")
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
