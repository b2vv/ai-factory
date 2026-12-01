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
	rollbackEnabled = true // deferred in this release; the code is still tested
	t.Cleanup(func() { rollbackEnabled = false })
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
