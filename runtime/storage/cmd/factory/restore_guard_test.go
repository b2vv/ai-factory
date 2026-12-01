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
	if err = refuseIncompleteRestore(l); err != nil {
		t.Fatal("no pending restore", err)
	}
	if err = l.Reserve(budget.Evidence{Kind: "restore", KeyHash: "snapshot"}, 10); err != nil {
		t.Fatal(err)
	}
	if err = refuseIncompleteRestore(l); err == nil || !strings.Contains(err.Error(), "restore") {
		t.Fatal("a pending restore must refuse startup", err)
	}
}
