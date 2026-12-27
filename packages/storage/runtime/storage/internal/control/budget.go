package control

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"path/filepath"
	"strings"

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

// A maintenance intent (restore or rollback) records how far it reached its destinations in its stage
// (T44 review round 5, R5-3 and R5-4). Each attempt draws a random nonce N and names its claims by
// it: "claiming:N" is recorded before the first claim is written, "claimed:N" once every destination
// carries claim N. An empty stage or "claiming:N" means nothing but claims was written, so a retry
// admits itself again from scratch with a new nonce; "claimed:N" means destination writes may have
// happened, so a retry proceeds only on destinations that carry claim N. A nonce is never reused, so a
// claim left by an earlier attempt cannot satisfy a later one.
const (
	stageClaiming = "claiming:"
	stageClaimed  = "claimed:"
)

// ClaimStage is the parsed stage of a maintenance intent.
type ClaimStage int

const (
	StageUnclaimed ClaimStage = iota // empty stage: no claim was started
	StageClaiming                    // claims may have been written, nothing else
	StageClaimed                     // every destination carries the claim; writes may have happened
)

// NewClaimNonce returns a fresh random claim nonce (16 bytes, hex).
func NewClaimNonce() (string, error) {
	var b [16]byte
	if _, e := rand.Read(b[:]); e != nil {
		return "", e
	}
	return hex.EncodeToString(b[:]), nil
}

// ClaimingStage and ClaimedStage are the stage strings of an attempt with nonce.
func ClaimingStage(nonce string) string { return stageClaiming + nonce }
func ClaimedStage(nonce string) string  { return stageClaimed + nonce }

// ParseClaimStage reads a maintenance intent's stage. Anything but the three forms (an empty stage,
// or a stage prefix with a 32-hex-digit nonce) is refused, so an unknown stage never resumes.
func ParseClaimStage(stage string) (ClaimStage, string, error) {
	if stage == "" {
		return StageUnclaimed, "", nil
	}
	kind, nonce := StageUnclaimed, ""
	switch {
	case strings.HasPrefix(stage, stageClaiming):
		kind, nonce = StageClaiming, strings.TrimPrefix(stage, stageClaiming)
	case strings.HasPrefix(stage, stageClaimed):
		kind, nonce = StageClaimed, strings.TrimPrefix(stage, stageClaimed)
	default:
		return 0, "", fmt.Errorf("%w: unknown maintenance stage", ErrCapacity)
	}
	if raw, e := hex.DecodeString(nonce); e != nil || len(raw) != 16 || hex.EncodeToString(raw) != nonce {
		return 0, "", fmt.Errorf("%w: malformed maintenance claim nonce", ErrCapacity)
	}
	return kind, nonce, nil
}

// ReserveMaintenance reserves cost for the maintenance intent kind/key, or, when that same intent is
// already pending, admits its retry again: the surviving reservation must cover cost and the current
// measurement must still admit it, as a fresh reservation would (T44 review N1). The pending intent
// keeps its stage. Any other pending intent refuses.
func (d *Durable) ReserveMaintenance(kind, key string, cost int64) error {
	if d.budget == nil {
		return fmt.Errorf("%w: maintenance requires the shared ledger", ErrCapacity)
	}
	if cost < 0 || kind == "" || key == "" {
		return fmt.Errorf("%w: invalid maintenance plan", ErrCapacity)
	}
	if p := d.budget.Snapshot().Pending; len(p) > 0 {
		if len(p) != 1 || p[0].Evidence.Kind != kind || p[0].Evidence.KeyHash != key {
			return budget.ErrBlocked
		}
		if e := d.budget.ResumeCovering(p[0].Evidence, cost); e != nil {
			return fmt.Errorf("%w: %v", ErrCapacity, e)
		}
		d.externalActive = true
		return nil
	}
	if e := d.admitGrowth(cost, 0); e != nil {
		return fmt.Errorf("%w: %v", ErrCapacity, e)
	}
	if e := d.budget.Reserve(budget.Evidence{Kind: kind, KeyHash: key}, cost); e != nil {
		return fmt.Errorf("%w: %v", ErrCapacity, e)
	}
	d.externalActive = true
	d.externalReserved.Add(cost)
	d.reserved.Add(cost)
	return nil
}

// AdvanceMaintenance records stage in the pending maintenance intent kind/key.
func (d *Durable) AdvanceMaintenance(kind, key, stage string) error {
	if d.budget == nil {
		return fmt.Errorf("%w: no maintenance intent to advance", ErrCapacity)
	}
	return d.budget.Advance(budget.Evidence{Kind: kind, KeyHash: key}, stage)
}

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
