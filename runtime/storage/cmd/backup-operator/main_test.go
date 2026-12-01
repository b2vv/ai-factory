package main

import (
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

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

// T43 S5: backups are enabled. main runs the operator (invalid arguments exit 1) instead of refusing
// every invocation with exit 2.
func TestMainRunsTheOperator(t *testing.T) {
	if os.Getenv("FACTORY_SYNTHETIC_BACKUP_MAIN") == "1" {
		os.Args = []string{"backup-operator", "-mode", "create"}
		main()
		return
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestMainRunsTheOperator$")
	cmd.Env = append(os.Environ(), "FACTORY_SYNTHETIC_BACKUP_MAIN=1")
	out, err := cmd.CombinedOutput()
	var exit *exec.ExitError
	if !errors.As(err, &exit) || exit.ExitCode() != 1 || strings.Contains(string(out), "deferred") {
		t.Fatalf("exit %v: %s", err, out)
	}
}
