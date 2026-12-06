package main

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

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
	if err := refusePendingMaintenance(state); err != nil {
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
	if err = refusePendingMaintenance(state); err == nil || !strings.Contains(err.Error(), "rollback") {
		t.Fatal("blocked start-up ignored a pending rollback", err)
	}
}

// T44 review round 3 (N4): the process entry point refuses a pending restore or rollback in the
// default configuration (both databases off), before it binds its listener.
func TestStartupEntryRefusesPendingMaintenance(t *testing.T) {
	if testing.Short() {
		t.Skip("process-level")
	}
	tmp := t.TempDir()
	bin := buildFactory(t, tmp)
	tokPath := filepath.Join(tmp, "operator.json")
	writeFile0600(t, tokPath, `{"id":"operator","secret":"guard-secret"}`)
	for _, kind := range []string{"restore", "rollback"} {
		state := filepath.Join(tmp, kind)
		initState(t, bin, state)
		path := filepath.Join(state, "budget.bin")
		l, err := budget.Open(path, func() (budget.Sample, error) { return budget.LocalSample(state, 1<<30) })
		if err != nil {
			t.Fatal(err)
		}
		if err = l.Reserve(budget.Evidence{Kind: kind, KeyHash: "k"}, 0); err != nil {
			t.Fatal(err)
		}
		l.Close()
		cmd := exec.Command(bin, "-state", state, "-operator-token", tokPath, "-listen", "127.0.0.1:0")
		var stdout, stderr bytes.Buffer
		cmd.Stdout, cmd.Stderr = &stdout, &stderr
		if err = cmd.Run(); err == nil || !strings.Contains(stderr.String(), kind) || strings.Contains(stdout.String(), "LISTEN") {
			t.Fatalf("%s: start-up not refused before listening: %v\n%s\n%s", kind, err, stdout.String(), stderr.String())
		}
	}
}

// T44 review round 4: the same refusal with control authority blocked (a state that was never
// initialized), where the attached-ledger check never runs. Bounded, so a regression that binds the
// listener fails instead of hanging.
func TestBlockedStartupEntryRefusesPendingMaintenance(t *testing.T) {
	if testing.Short() {
		t.Skip("process-level")
	}
	tmp := t.TempDir()
	bin := buildFactory(t, tmp)
	tokPath := filepath.Join(tmp, "operator.json")
	writeFile0600(t, tokPath, `{"id":"operator","secret":"guard-secret"}`)
	for _, kind := range []string{"restore", "rollback"} {
		state := filepath.Join(tmp, "blocked-"+kind)
		if err := os.Mkdir(state, 0o700); err != nil {
			t.Fatal(err)
		}
		l, err := budget.Initialize(filepath.Join(state, "budget.bin"), budget.Policy{LiveCap: 1 << 30}, func() (budget.Sample, error) { return budget.LocalSample(state, 1<<30) })
		if err != nil {
			t.Fatal(err)
		}
		if err = l.Reserve(budget.Evidence{Kind: kind, KeyHash: "k"}, 0); err != nil {
			t.Fatal(err)
		}
		l.Close()
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		cmd := exec.CommandContext(ctx, bin, "-state", state, "-operator-token", tokPath, "-listen", "127.0.0.1:0")
		var stdout, stderr bytes.Buffer
		cmd.Stdout, cmd.Stderr = &stdout, &stderr
		err = cmd.Run()
		cancel()
		if err == nil || !strings.Contains(stderr.String(), kind) || strings.Contains(stdout.String(), "LISTEN") {
			t.Fatalf("%s: blocked start-up not refused before listening: %v\n%s\n%s", kind, err, stdout.String(), stderr.String())
		}
	}
}
