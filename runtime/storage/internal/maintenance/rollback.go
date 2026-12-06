// Package maintenance contains explicit offline operator maintenance, never
// automatic startup behavior. No operation grants authority from a backup.
package maintenance

import (
	"aifactory.local/storage/internal/backup"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/registry"
	"aifactory.local/storage/internal/search"
	"aifactory.local/storage/internal/workflow"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"time"

	"aifactory.local/storage/internal/logical"
)

type Source struct {
	Path     string
	Revision string
}

// RollbackWorkflowV1 verifies the specific table touched by the paired down file.
// The operator must freeze external database/file writers for this maintenance
// window; the control process lock prevents the server from sharing this lineage.
func RollbackWorkflowV1(ctx context.Context, d *control.Durable, p *workflow.PGStore, actor registry.Principal, input io.ReadSeeker, sources map[string]Source, acknowledge bool) error {
	if !acknowledge {
		return fmt.Errorf("maintenance: explicit derived-data removal acknowledgement required")
	}
	// T44 review N3: the intent names this exact operation: the whole backup file, the verified
	// Markdown sources and the PostgreSQL destination the connection resolves to.
	digest, e := readerDigest(input)
	if e != nil {
		return e
	}
	destination, e := p.DestinationIdentity(ctx)
	if e != nil {
		return e
	}
	key, e := rollbackKey(digest, sources, destination)
	if e != nil {
		return e
	}
	l := d.Budget()
	if l == nil {
		return fmt.Errorf("maintenance: rollback requires the shared accounting ledger")
	}
	// T44 review round 5 (R5-3, R5-4): the rollback intent records, in its stage, the random nonce of the
	// attempt that claims the destination. Order: reserve, stage claiming:N, commit claim N in its own
	// transaction, stage claimed:N, then the down transaction, which locks claim N and aborts without
	// it. The destination is used over one physical connection for the whole run, and every transaction
	// on it first checks it still reaches the backend session it reached at connect (round 6, R6-4).
	var pending *budget.Intent
	if list := l.Snapshot().Pending; len(list) > 0 {
		if len(list) != 1 || list[0].Evidence.Kind != "rollback" || list[0].Evidence.KeyHash != key {
			return fmt.Errorf("maintenance: rollback refused: %w", budget.ErrBlocked)
		}
		pending = &list[0]
	}
	stage, nonce := control.StageUnclaimed, ""
	if pending != nil {
		if stage, nonce, e = control.ParseClaimStage(pending.Evidence.PayloadHash); e != nil {
			return e
		}
	}
	if stage == control.StageClaimed {
		// The down migration may have run, on the destination carrying claim N only. Another
		// deployment, even a copy with the same layout taken before the claim, lacks it: refused, and
		// the intent stays pending.
		claimed, e := p.Claimed(ctx, nonce, key)
		if e != nil {
			return e
		}
		if !claimed {
			return fmt.Errorf("maintenance: %w", workflow.ErrClaimMissing)
		}
		// T44 review round 6, R6-4: from here on every transaction of the store, the layout proof
		// below included, re-verifies claim N in the same backend transaction.
		p.RequireClaim(nonce, key)
		defer p.RequireClaim("", "")
	}
	done, e := p.RollbackApplied(ctx)
	if e != nil {
		return e
	}
	if stage == control.StageClaimed {
		// T44 S2, review N7: a committed rollback whose acknowledgement was lost is settled before the
		// backup's age is checked (a backup may age out while the intent waits).
		if done {
			return d.WithStableAuthority(actor, func(*registry.Registry) error {
				if e := d.ReserveIdentifiedExternal(pending.Evidence, 0); e != nil {
					return e
				}
				if e := d.FinishExternal(); e != nil {
					return e
				}
				_ = p.DeleteClaim(ctx, nonce, key)
				return nil
			})
		}
	} else if done {
		// Without the claimed stage no attempt can have run the down migration: a rolled-back layout here
		// is another deployment or another rollback, never this one's result.
		if pending != nil {
			return fmt.Errorf("maintenance: the destination is already rolled back, but this rollback never recorded a claim there; it is not proven to be the deployment the interrupted rollback changed")
		}
		return fmt.Errorf("maintenance: the destination is not in the reviewed pre-rollback layout")
	}
	// A pending intent may outlive the backup's age limit; its exact retry reads it for resume.
	read := backup.ReadRollbackSources
	if pending != nil {
		read = backup.ReadRollbackSourcesForResume
	}
	snap, archiveProofs, e := read(input, time.Now())
	if e != nil {
		return e
	}
	saved := map[string]backup.Project{}
	receipts := map[string]control.WorkflowReceipt{}
	for _, item := range snap.Projects {
		if _, ok := saved[item.ID]; ok {
			return fmt.Errorf("maintenance: duplicate backup project")
		}
		saved[item.ID] = item
		if r, ok := d.LastWorkflowReceipt(item.ID); ok {
			receipts[item.ID] = r
		}
	}
	return d.WithStableAuthority(actor, func(reg *registry.Registry) error {
		// Dropping the shared table affects even empty PG-owned projects.
		for _, id := range reg.Projects() {
			owner, _, _ := reg.WorkflowAuthority(id)
			if owner != registry.OwnerMarkdown {
				return fmt.Errorf("maintenance: PG-owned project requires completed cutover before rollback")
			}
		}
		if stage == control.StageClaimed {
			// The same attempt continues on the destination that carries its claim.
			if e := d.ReserveIdentifiedExternal(pending.Evidence, 0); e != nil {
				return e
			}
		} else {
			// Nothing but claims was written before: admitted again (pre-down layout, capacity). The
			// role must be able to keep the claim (R5-9). A claim N an interrupted "claiming:N" attempt
			// committed here is already counted in usage and is removed before the new claim, so it
			// is credited against it (T44 review round 6, R6-1).
			if e := p.CheckClaimAccess(ctx); e != nil {
				return e
			}
			cost := logical.ClaimBytes
			if stage == control.StageClaiming {
				present, e := p.Claimed(ctx, nonce, key)
				if e != nil {
					return e
				}
				if present {
					cost = 0
				}
			}
			if e := d.ReserveMaintenance("rollback", key, cost); e != nil {
				return e
			}
			// Every admission draws a new nonce, so a nonce is published by one admission only and a
			// claim it left on another destination can never prove this attempt (T44 review round 7).
			// A claim N found here is this operation's own and was credited above; it is removed after
			// admission and before the stage forgets N.
			if stage == control.StageClaiming {
				if e := p.DeleteClaim(ctx, nonce, key); e != nil {
					return fmt.Errorf("maintenance: rollback claim cleanup: %w", e)
				}
			}
			if nonce, e = control.NewClaimNonce(); e != nil {
				return e
			}
			if e := d.AdvanceMaintenance("rollback", key, control.ClaimingStage(nonce)); e != nil {
				return e
			}
			if e := p.Claim(ctx, nonce, key); e != nil {
				return fmt.Errorf("maintenance: rollback claim: %w", e)
			}
			if e := d.AdvanceMaintenance("rollback", key, control.ClaimedStage(nonce)); e != nil {
				return e
			}
			p.RequireClaim(nonce, key)
		}
		defer p.RequireClaim("", "")
		e := p.RollbackInitialClaimed(ctx, nonce, key, func(rows map[string][]workflow.Task) error {
			// Every saved project must match current authority, not stale backup epochs.
			for id, item := range saved {
				owner, epoch, ok := reg.WorkflowAuthority(id)
				if !ok || owner != registry.OwnerMarkdown || owner != item.Owner || epoch != item.Epoch {
					return fmt.Errorf("maintenance: backup authority does not match current lineage")
				}
				source, ok := sources[id]
				if !ok {
					return fmt.Errorf("maintenance: verified Markdown source missing")
				}
				tasks, e := workflow.VerifiedDocument(source.Path, source.Revision)
				if e != nil {
					return e
				}
				expected, e := workflow.Document(tasks)
				if e != nil {
					return e
				}
				stored, e := workflow.Document(rows[id])
				if e != nil {
					return e
				}
				backed, e := workflow.Document(item.Tasks)
				if e != nil {
					return e
				}
				if !bytes.Equal(expected, stored) || !bytes.Equal(stored, backed) {
					return fmt.Errorf("maintenance: source, locked rows and verified backup differ")
				}
				if epoch > 1 {
					receipt, ok := receipts[id]
					if !ok || receipt.To != registry.OwnerMarkdown || receipt.NewEpoch != epoch {
						return fmt.Errorf("maintenance: completed durable cutover receipt missing")
					}
					if !reg.WorkflowGrantsDisabled(id) {
						return fmt.Errorf("maintenance: project workflow grants must be revoked before rollback")
					}

				}
			}
			for id := range rows {
				if _, ok := saved[id]; !ok {
					return fmt.Errorf("maintenance: affected rows absent from backup")
				}
			}
			return nil
		}, func(records []workflow.DerivedIndexRecord, docs []workflow.DerivedDocumentRecord) error {
			for _, r := range records {
				if _, ok := saved[r.Project]; !ok {
					return fmt.Errorf("maintenance: index project absent from verified backup")
				}
				var identity []string
				if json.Unmarshal([]byte(r.Identity), &identity) != nil || len(identity) != 4 || identity[0] != r.Project {
					return fmt.Errorf("maintenance: invalid index identity")
				}
				if archiveProofs[r.Identity] != r.PayloadHash {
					return fmt.Errorf("maintenance: indexed source missing/different in verified backup")
				}
			}
			for _, r := range docs {
				if _, ok := saved[r.Project]; !ok {
					return fmt.Errorf("maintenance: document project absent from verified backup")
				}
				var ref search.DocumentReference
				if e := json.Unmarshal(r.Data, &ref); e != nil {
					return e
				}
				if e := search.ValidateDocument(ref); e != nil {
					return fmt.Errorf("maintenance: current authoritative document ledger unavailable or changed: %w", e)
				}
			}
			return nil
		})
		if e != nil {
			// A refusal of a first attempt (no intent was pending when it started, so no earlier attempt
			// ran the down migration anywhere) that certainly did not commit releases its intent, as a
			// refused verification did before the claim existed. An unacknowledged commit, a missing
			// claim or any retry keeps the intent (fail closed).
			// Only this attempt's claim goes (R6-2).
			if pending == nil && !errors.Is(e, workflow.ErrCommitUncertain) && !errors.Is(e, workflow.ErrClaimMissing) {
				if d.FinishExternal() == nil {
					_ = p.DeleteClaim(ctx, nonce, key)
				}
			}
			return e
		}
		// The down migration committed: release the intent (Finish re-measures the inventory), then drop
		// this attempt's claim only (R6-2): a claim of another nonce stays, billed, and never matches
		// another attempt.
		if e := d.FinishExternal(); e != nil {
			return e
		}
		_ = p.DeleteClaim(ctx, nonce, key)
		return nil
	})
}

// readerDigest is the SHA-256 of all of input; input is left at its start.
func readerDigest(input io.ReadSeeker) (string, error) {
	if _, e := input.Seek(0, io.SeekStart); e != nil {
		return "", e
	}
	h := sha256.New()
	if _, e := io.Copy(h, input); e != nil {
		return "", e
	}
	if _, e := input.Seek(0, io.SeekStart); e != nil {
		return "", e
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

// rollbackKey names a rollback intent by the backup file digest, the sources and the destination.
func rollbackKey(backupDigest string, sources map[string]Source, destination string) (string, error) {
	raw, e := json.Marshal([]any{"rollback-v2", backupDigest, sources, destination})
	if e != nil {
		return "", e
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}

func Revision(raw []byte) string { h := sha256.Sum256(raw); return hex.EncodeToString(h[:]) }
