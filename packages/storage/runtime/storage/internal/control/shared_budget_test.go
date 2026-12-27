package control

import (
	"aifactory.local/storage/internal/authz"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/logical"
	"aifactory.local/storage/internal/registry"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestBudgetRefusalDoesNotAcknowledgeOrExposeAuthority(t *testing.T) {
	for _, revoke := range []bool{false, true} {
		name := "grant"
		if revoke {
			name = "revoke"
		}
		t.Run(name, func(t *testing.T) {
			d := mustInit(t, t.TempDir())
			defer d.Close()
			token := seed(t, d, "p", "a", "synthetic")
			before, e := d.w.Bytes()
			if e != nil {
				t.Fatal(e)
			}
			reserved := d.ReservedBytes()
			d.SetCapacityCheck(func(int64) error { return errors.New("synthetic full budget") })
			if revoke {
				e = d.RevokeGrant(operator(), "a")
			} else {
				e = d.IssueGrant(operator(), agentGrant("b", "p", "synthetic-b"))
			}
			if !errors.Is(e, ErrCapacity) {
				t.Fatalf("expected explicit pre-write capacity refusal: %v", e)
			}
			after, e := d.w.Bytes()
			if e != nil || after != before {
				t.Fatalf("rejected mutation wrote WAL: before=%d after=%d err=%v", before, after, e)
			}
			if d.ReservedBytes() != reserved {
				t.Fatal("rejected write changed committed accounting")
			}
			if e = authz.Authorize(d.Registry(), token, "p", registry.OpArchiveQuery); e == nil {
				t.Fatal("capacity failure exposed authority")
			}
		})
	}
}

func TestBudgetedInitializationRejectsBeforeNonemptyMetadata(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.LiveCapBytes = budget.FileBytes
	cfg.FreeHeadroom = 0
	if d, e := InitializeBudgeted(dir, cfg); e == nil {
		d.Close()
		t.Fatal("bootstrap bypassed cap")
	}
	for _, name := range []string{"control.meta", "control.meta.tmp", "budget.bin"} {
		if _, e := os.Stat(filepath.Join(dir, name)); !os.IsNotExist(e) {
			t.Fatal("refused initialization wrote metadata", name, e)
		}
	}
}

func TestUnrelatedNoopCannotReleaseFailedExternalReservation(t *testing.T) {
	dir := t.TempDir()
	cfg := config.Default()
	cfg.FreeHeadroom = 0
	d, e := InitializeBudgeted(dir, cfg)
	if e != nil {
		t.Fatal(e)
	}
	defer d.Close()
	l, e := budget.Open(filepath.Join(dir, "budget.bin"), func() (budget.Sample, error) { return budget.LocalSample(dir, cfg.LiveCapBytes) })
	if e != nil {
		t.Fatal(e)
	}
	if e = d.AttachBudget(l); e != nil {
		t.Fatal(e)
	}
	if e = d.WithStableAuthority(operator(), func(*registry.Registry) error {
		if e := d.ReserveExternalBytes(100); e != nil {
			return e
		}
		return errors.New("synthetic ambiguous external result")
	}); e == nil {
		t.Fatal("fault not propagated")
	}
	if e = d.WithStableAuthority(operator(), func(*registry.Registry) error { return d.FinishExternal() }); !errors.Is(e, budget.ErrBlocked) {
		t.Fatal("unrelated no-op discharged pending liability", e)
	}
	if len(l.Snapshot().Pending) != 1 {
		t.Fatal("lost reservation")
	}
}

// T44 review round 5 (R5-3, R5-4): a maintenance stage carries the nonce of one attempt. Each attempt
// draws a fresh nonce; the three stage forms parse and anything else is refused, so an unknown stage
// (such as the bare "claimed" of an earlier build) never resumes.
func TestClaimStages(t *testing.T) {
	a, e := NewClaimNonce()
	if e != nil {
		t.Fatal(e)
	}
	b, e := NewClaimNonce()
	if e != nil || a == b || len(a) != 32 {
		t.Fatal("nonces must be fresh 16-byte hex values", a, b, e)
	}
	for stage, want := range map[string]ClaimStage{"": StageUnclaimed, ClaimingStage(a): StageClaiming, ClaimedStage(a): StageClaimed} {
		got, nonce, e := ParseClaimStage(stage)
		if e != nil || got != want || (stage != "" && nonce != a) {
			t.Fatal(stage, got, nonce, e)
		}
	}
	for _, bad := range []string{"claimed", "claimed:", "claiming:xyz", "claimed:" + a[:30], "claimed:" + strings.ToUpper(a), "other:" + a} {
		if _, _, e := ParseClaimStage(bad); e == nil {
			t.Fatal("malformed stage accepted", bad)
		}
	}
}

// T44 review round 5, R5-10: a maintenance claim is billed, so a rollback reserves its claim row. At
// the exact live cap (no slack for the claim) it is refused before anything is written; with room for
// the claim it is admitted, and its retry is admitted again only while the claim still fits.
func TestMaintenanceReservationCoversItsClaim(t *testing.T) {
	for _, slack := range []int64{0, logical.ClaimBytes} {
		dir := t.TempDir()
		cfg := config.Default()
		cfg.FreeHeadroom = 0
		d, e := InitializeBudgeted(dir, cfg)
		if e != nil {
			t.Fatal(e)
		}
		sample := func() (budget.Sample, error) {
			s, e := budget.LocalSample(dir, cfg.LiveCapBytes)
			if e != nil {
				return s, e
			}
			local := int64(budget.FileBytes) // the ledger file, which the ledger adds itself
			for _, v := range s.Components {
				local += v
			}
			s.Components["database"] = cfg.LiveCapBytes - local - slack
			return s, nil
		}
		l, e := budget.Open(filepath.Join(dir, "budget.bin"), sample)
		if e != nil {
			t.Fatal(e)
		}
		if e = d.AttachBudget(l); e != nil {
			t.Fatal(e)
		}
		e = d.WithStableAuthority(operator(), func(*registry.Registry) error {
			return d.ReserveMaintenance("rollback", "key", logical.ClaimBytes)
		})
		if slack == 0 {
			if !errors.Is(e, ErrCapacity) || len(l.Snapshot().Pending) != 0 {
				t.Fatal("a rollback claim was admitted at the exact cap", e, l.Snapshot().Pending)
			}
		} else {
			if e != nil || len(l.Snapshot().Pending) != 1 || l.Snapshot().Pending[0].Bytes != logical.ClaimBytes {
				t.Fatal("a rollback claim that fits was refused", e, l.Snapshot().Pending)
			}
			if e = d.WithStableAuthority(operator(), func(*registry.Registry) error {
				return d.ReserveMaintenance("rollback", "other", 0)
			}); !errors.Is(e, budget.ErrBlocked) {
				t.Fatal("another maintenance operation passed a pending intent", e)
			}
		}
		d.Close()
	}
}
