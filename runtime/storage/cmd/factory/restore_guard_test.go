package main

import (
	"path/filepath"
	"strings"
	"testing"

	"aifactory.local/storage/internal/budget"
)

// T43 S7 finding 8: the server does not start serving while a backup restore is unfinished.
func TestRefuseIncompleteRestore(t *testing.T) {
	root := t.TempDir()
	l, err := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: 1 << 30}, func() (budget.Sample, error) { return budget.LocalSample(root, 1<<30) })
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	if err = refuseIncompleteMaintenance(l); err != nil {
		t.Fatal("no pending restore", err)
	}
	if err = l.Reserve(budget.Evidence{Kind: "restore", KeyHash: "snapshot"}, 10); err != nil {
		t.Fatal(err)
	}
	if err = refuseIncompleteMaintenance(l); err == nil || !strings.Contains(err.Error(), "restore") {
		t.Fatal("a pending restore must refuse startup", err)
	}
}

// T44 S2 (review round 2, finding 9): a pending workflow rollback also refuses start-up, before the
// server opens PostgreSQL (which applies up-migrations).
func TestRefuseIncompleteRollback(t *testing.T) {
	root := t.TempDir()
	l, err := budget.Initialize(filepath.Join(root, "budget.bin"), budget.Policy{LiveCap: 1 << 30}, func() (budget.Sample, error) { return budget.LocalSample(root, 1<<30) })
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	if err = l.Reserve(budget.Evidence{Kind: "rollback", KeyHash: "snapshot"}, 0); err != nil {
		t.Fatal(err)
	}
	if err = refuseIncompleteMaintenance(l); err == nil || !strings.Contains(err.Error(), "rollback") {
		t.Fatal("a pending rollback must refuse startup", err)
	}
}

// T44 review N4: with control authority blocked the ledger is not attached, but a pending rollback
// still refuses a start-up that would open PostgreSQL.
func TestBlockedStartupStillRefusesPendingMaintenance(t *testing.T) {
	state := t.TempDir()
	if err := refuseMaintenanceWhileBlocked(state); err != nil {
		t.Fatal("state without a ledger", err)
	}
	l, err := budget.Initialize(filepath.Join(state, "budget.bin"), budget.Policy{LiveCap: 1 << 30}, func() (budget.Sample, error) { return budget.LocalSample(state, 1<<30) })
	if err != nil {
		t.Fatal(err)
	}
	if err = l.Reserve(budget.Evidence{Kind: "rollback", KeyHash: "k"}, 0); err != nil {
		t.Fatal(err)
	}
	l.Close()
	if err = refuseMaintenanceWhileBlocked(state); err == nil || !strings.Contains(err.Error(), "rollback") {
		t.Fatal("blocked start-up ignored a pending rollback", err)
	}
}
