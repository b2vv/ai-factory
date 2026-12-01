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
	enableBackups(t)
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

// enableBackups switches the deferred operator on for a unit test of its code.
func enableBackups(t *testing.T) {
	backupsEnabled = true
	t.Cleanup(func() { backupsEnabled = false })
}

// T43 split (owner 2026-12-01): backups and restore are deferred to a separate task. Every invocation
// is refused with exit 2 before reading any argument, file or database.
func TestMainIsDeferred(t *testing.T) {
	if os.Getenv("FACTORY_SYNTHETIC_BACKUP_MAIN") == "1" {
		os.Args = []string{"backup-operator", "-mode", "create", "-state", os.Getenv("FACTORY_SYNTHETIC_STATE")}
		main()
		return
	}
	state := filepath.Join(t.TempDir(), "must-remain-absent")
	cmd := exec.Command(os.Args[0], "-test.run=^TestMainIsDeferred$")
	cmd.Env = append(os.Environ(), "FACTORY_SYNTHETIC_BACKUP_MAIN=1", "FACTORY_SYNTHETIC_STATE="+state)
	out, err := cmd.CombinedOutput()
	var exit *exec.ExitError
	if !errors.As(err, &exit) || exit.ExitCode() != 2 || !strings.Contains(string(out), errBackupDeferred.Error()) {
		t.Fatalf("exit %v: %s", err, out)
	}
	if _, err := os.Stat(state); !os.IsNotExist(err) {
		t.Fatal("refusal touched state", err)
	}
}
