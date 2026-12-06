package control

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"path/filepath"

	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/wal"
)

func budgetHash(raw []byte) string { h := sha256.Sum256(raw); return hex.EncodeToString(h[:]) }

// AttachBudget transfers ownership of an exclusively opened accounting ledger.
// It is called before requests/workers. A pending control intent is reconciled
// only against the accepted journal and its repaired high-water marker.
func (d *Durable) AttachBudget(l *budget.Ledger) error {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.budget != nil {
		return fmt.Errorf("control: accounting already attached")
	}
	d.budget = l
	pending := l.Snapshot().Pending
	if len(pending) == 0 {
		return nil
	}
	for _, p := range pending {
		if p.Evidence.Kind != "control" {
			return nil
		}
	}
	recs, rep, e := wal.Accepted(filepath.Join(d.stateDir, "wal"))
	if e != nil {
		return e
	}
	if rep.IsBlocked() {
		return budget.ErrBlocked
	}
	return l.Recover(func(p budget.Intent) (bool, error) {
		for _, r := range recs {
			if r.Seq <= d.highWater && budgetHash([]byte(r.Key)) == p.Evidence.KeyHash && budgetHash(r.Payload) == p.Evidence.PayloadHash {
				return true, nil
			}
		}
		return false, nil
	})
}

// FinishExternal is explicit: a nil callback result alone is not success (HTTP
// handlers may encode a failure response). Call only after verified durable IO.
func (d *Durable) FinishExternal() error {
	if d.budget == nil {
		return nil
	}
	if !d.externalActive {
		if len(d.budget.Snapshot().Pending) > 0 {
			return budget.ErrBlocked
		}
		return nil
	}
	e := d.budget.Finish()
	if e == nil {
		d.externalActive = false
	}
	return e
}
func (d *Durable) Budget() *budget.Ledger { return d.budget }

// RegisterManagedPath is called only inside the shared authority/write fence.
func (d *Durable) RegisterManagedPath(path, prefix string) error {
	if d.budget == nil {
		return nil
	}
	return budget.RegisterPath(d.stateDir, path, prefix, d.budget)
}

// ReserveIdentifiedExternal supports an idempotent derived write whose exact
// identity/payload can be reverified after an ambiguous backend result.
func (d *Durable) ReserveIdentifiedExternal(evidence budget.Evidence, cost int64) error {
	if d.budget == nil {
		return d.ReserveExternalBytes(cost)
	}
	if len(d.budget.Snapshot().Pending) > 0 {
		if e := d.budget.Resume(evidence); e != nil {
			return e
		}
		d.externalActive = true
		return nil
	}
	if e := d.admitGrowth(cost, 0); e != nil {
		return e
	}
	if e := d.budget.Reserve(evidence, cost); e != nil {
		return e
	}
	d.externalActive = true
	d.externalReserved.Add(cost)
	d.reserved.Add(cost)
	return nil
}

// RestoreStageClaimed is the stage a restore intent records once both destinations carry its claim.
const RestoreStageClaimed = "claimed"

// AdvanceRestore records stage in the pending restore intent named by SetRestoreSnapshot.
func (d *Durable) AdvanceRestore(stage string) error {
	d.mu.Lock()
	key := d.restoreSnapshot
	d.mu.Unlock()
	if d.budget == nil || key == "" {
		return fmt.Errorf("%w: no restore intent to advance", ErrCapacity)
	}
	return d.budget.Advance(budget.Evidence{Kind: "restore", KeyHash: key}, stage)
}

// SetRestoreSnapshot names the snapshot a restore is about to write (its digest). ReserveRestoreBytes
// records it in the restore intent (T43).
func (d *Durable) SetRestoreSnapshot(digest string) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.restoreSnapshot = digest
}

// ReserveRestoreBytes is ReserveExternalBytes for a backup restore. With the shared ledger attached the
// intent has kind "restore" and names the snapshot, so a restore that fails part-way stays visible:
// the server refuses to start while it is pending, and only a rerun of the same snapshot (into an
// emptied target) resumes it. Called under WithStableAuthority before the first destination write.
func (d *Durable) ReserveRestoreBytes(cost int64) error {
	if d.budget == nil {
		return d.ReserveExternalBytes(cost)
	}
	if cost < 0 {
		return fmt.Errorf("%w: negative external plan", ErrCapacity)
	}
	key := d.restoreSnapshot
	if key == "" {
		k, e := newKey()
		if e != nil {
			return e
		}
		key = budgetHash([]byte(k))
	}
	evidence := budget.Evidence{Kind: "restore", KeyHash: key}
	if p := d.budget.Snapshot().Pending; len(p) > 0 {
		// The pending restore keeps the stage it reached (T44 review round 4); kind and key must match.
		if len(p) == 1 && p[0].Evidence.Kind == evidence.Kind && p[0].Evidence.KeyHash == evidence.KeyHash {
			evidence = p[0].Evidence
		}
		// T44 review N1: a resumed restore restarts into emptied destinations; its whole plan must
		// still fit the surviving reservation and the current measurement.
		if e := d.budget.ResumeCovering(evidence, cost); e != nil {
			return fmt.Errorf("%w: %v", ErrCapacity, e)
		}
		d.externalActive = true
		return nil
	}
	if e := d.admitGrowth(cost, 0); e != nil {
		return fmt.Errorf("%w: %v", ErrCapacity, e)
	}
	if e := d.budget.Reserve(evidence, cost); e != nil {
		return fmt.Errorf("%w: %v", ErrCapacity, e)
	}
	d.externalActive = true
	d.externalReserved.Add(cost)
	d.reserved.Add(cost)
	return nil
}
