package budgetenv

import (
	"bufio"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strings"
	"testing"

	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
)

// T43 S4, acceptance row 8: the server and the offline helpers charge one durable ledger. A reservation
// left unfinished by either side (a crash, or an outcome that could not be verified) is still held
// when the other side opens the state, so neither can spend the same bytes again.
func TestSharedLedgerReservationVisibleAcrossServerAndOfflineHelper(t *testing.T) {
	cfg := config.Default()
	cfg.FreeHeadroom = 0
	openers := map[string]func(string) (*Environment, error){
		"server":  func(state string) (*Environment, error) { return Open(state, &cfg) },
		"offline": func(state string) (*Environment, error) { return OpenOffline(state, &cfg) },
	}
	for _, order := range [][2]string{{"offline", "server"}, {"server", "offline"}} {
		t.Run(order[0]+" then "+order[1], func(t *testing.T) {
			state := t.TempDir()
			ctl, err := control.InitializeBudgeted(state, cfg)
			if err != nil {
				t.Fatal(err)
			}
			ctl.Close()
			attach := func(who string) (*control.Durable, func()) {
				d, err := control.Open(state)
				if err != nil {
					t.Fatal(err)
				}
				env, err := openers[who](state)
				if err != nil {
					d.Close()
					t.Fatal(who, err)
				}
				if err = d.AttachBudget(env.DetachLedger()); err != nil {
					t.Fatal(who, err)
				}
				return d, func() { d.Close(); env.Close() }
			}
			first, closeFirst := attach(order[0])
			if err := first.ReserveExternalBytes(4096); err != nil {
				t.Fatal(order[0], err)
			}
			closeFirst() // no Finish: the outcome is unknown, so the liability must stay
			second, closeSecond := attach(order[1])
			defer closeSecond()
			if p := second.Budget().Snapshot().Pending; len(p) != 1 || p[0].Bytes != 4096 {
				t.Fatal(order[1], "does not see the reservation", p)
			}
			if err := second.ReserveExternalBytes(1); !errors.Is(err, control.ErrCapacity) || !strings.Contains(err.Error(), budget.ErrBlocked.Error()) {
				t.Fatal(order[1], "spent capacity held by an unfinished reservation", err)
			}
		})
	}
}

// T44 S6 (review round 2, finding 11): the same handoff across real processes. A child process opens
// the state as the server or the offline helper, reserves, and exits without Finish or Close (a
// crash). While it runs, the parent cannot open the state; after it exits, the parent, opening as the
// other side, sees the reservation and cannot spend the held capacity.
func TestSharedLedgerReservationSurvivesProcessHandoff(t *testing.T) {
	cfg := config.Default()
	cfg.FreeHeadroom = 0
	open := func(who, state string) (*Environment, error) {
		if who == "server" {
			return Open(state, &cfg)
		}
		return OpenOffline(state, &cfg)
	}
	if who := os.Getenv("FACTORY_HANDOFF_CHILD"); who != "" {
		state := os.Getenv("FACTORY_HANDOFF_STATE")
		d, err := control.Open(state)
		if err != nil {
			fmt.Println("child open:", err)
			os.Exit(3)
		}
		env, err := open(who, state)
		if err == nil {
			err = d.AttachBudget(env.DetachLedger())
		}
		if err == nil {
			err = d.ReserveExternalBytes(4096)
		}
		if err != nil {
			fmt.Println("child:", err)
			os.Exit(3)
		}
		fmt.Println("reserved")
		os.Stdin.Read(make([]byte, 1)) // hold the state until the parent has tried to open it
		os.Exit(0)                     // no Finish, no Close
	}
	for _, order := range [][2]string{{"offline", "server"}, {"server", "offline"}} {
		t.Run(order[0]+" process then "+order[1], func(t *testing.T) {
			state := t.TempDir()
			ctl, err := control.InitializeBudgeted(state, cfg)
			if err != nil {
				t.Fatal(err)
			}
			ctl.Close()
			child := exec.Command(os.Args[0], "-test.run=^TestSharedLedgerReservationSurvivesProcessHandoff$")
			child.Env = append(os.Environ(), "FACTORY_HANDOFF_CHILD="+order[0], "FACTORY_HANDOFF_STATE="+state)
			stdin, err := child.StdinPipe()
			if err != nil {
				t.Fatal(err)
			}
			stdout, err := child.StdoutPipe()
			if err != nil {
				t.Fatal(err)
			}
			if err = child.Start(); err != nil {
				t.Fatal(err)
			}
			line, err := bufio.NewReader(stdout).ReadString('\n')
			if err != nil || line != "reserved\n" {
				child.Process.Kill()
				child.Wait()
				t.Fatal("child", line, err)
			}
			if d, err := control.Open(state); err == nil {
				d.Close()
				t.Fatal("the state opened while another process held it")
			}
			stdin.Close()
			if err = child.Wait(); err != nil {
				t.Fatal("child exit", err)
			}
			d, err := control.Open(state)
			if err != nil {
				t.Fatal(err)
			}
			defer d.Close()
			env, err := open(order[1], state)
			if err != nil {
				t.Fatal(order[1], err)
			}
			defer env.Close()
			if err = d.AttachBudget(env.DetachLedger()); err != nil {
				t.Fatal(order[1], err)
			}
			if p := d.Budget().Snapshot().Pending; len(p) != 1 || p[0].Bytes != 4096 {
				t.Fatal(order[1], "does not see the crashed process's reservation", p)
			}
			if err := d.ReserveExternalBytes(1); !errors.Is(err, control.ErrCapacity) || !strings.Contains(err.Error(), budget.ErrBlocked.Error()) {
				t.Fatal(order[1], "spent capacity held by the crashed process", err)
			}
		})
	}
}
