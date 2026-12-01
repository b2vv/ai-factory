package main

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// T43 S5: the workflow rollback mode is enabled. Invoked on a missing state it runs its own checks and
// exits 1 without creating the state; it no longer exits 2 with a release-scope refusal.
func TestOperatorRollbackAndInvalidExitCodes(t *testing.T) {
	if mode := os.Getenv("FACTORY_SYNTHETIC_OPERATOR_EXIT_CASE"); mode != "" {
		os.Args = []string{"migration-operator"}
		if mode == "rollback" {
			os.Args = append(os.Args, "-to", "0", "-ack-derived-data-removal", "-exclusive-window", "-state", os.Getenv("FACTORY_SYNTHETIC_STATE"))
		} else {
			os.Args = append(os.Args, "-invalid-fixture-option")
		}
		main()
		return
	}
	for _, tc := range []struct {
		mode string
		code int
	}{{"rollback", 1}, {"invalid", 1}} {
		t.Run(tc.mode, func(t *testing.T) {
			state := filepath.Join(t.TempDir(), "must-remain-absent")
			cmd := exec.Command(os.Args[0], "-test.run=^TestOperatorRollbackAndInvalidExitCodes$")
			cmd.Env = append(os.Environ(), "FACTORY_SYNTHETIC_OPERATOR_EXIT_CASE="+tc.mode, "FACTORY_SYNTHETIC_STATE="+state)
			out, err := cmd.CombinedOutput()
			var exit *exec.ExitError
			if !errors.As(err, &exit) || exit.ExitCode() != tc.code {
				t.Fatalf("exit contract: %v %s", err, out)
			}
			if strings.Contains(string(out), "deferred by release scope") {
				t.Fatal("rollback still refused by release scope", string(out))
			}
			if _, err := os.Stat(state); !os.IsNotExist(err) {
				t.Fatal("refusal touched state", err)
			}
		})
	}
}
