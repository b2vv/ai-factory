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
	"fmt"
	"io"
	"time"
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
	evidence := budget.Evidence{Kind: "rollback", KeyHash: key}
	// T44 S2, review N7: a rollback whose commit was not acknowledged leaves its intent pending. Only
	// this same operation may settle it, and it does so before the backup's age is checked (a backup
	// may age out while the intent waits). The down migration is one transaction: when PostgreSQL
	// shows it committed, the intent is finished. Otherwise the intent is kept, not released: the
	// retry runs the fully verified rollback under it (locked shape, rows, sources and index checks),
	// so a layout that only looks reviewed never loses its guard (T44 review round 3, finding 8).
	read := backup.ReadRollbackSources
	if l := d.Budget(); l != nil {
		if pending := l.Snapshot().Pending; len(pending) == 1 && pending[0].Evidence == evidence {
			done, e := p.RollbackApplied(ctx)
			if e != nil {
				return e
			}
			// The down migration records this rollback's claim in its own transaction. A committed
			// layout without the claim is another deployment (or another rollback): refused, so a
			// routing change cannot settle this intent (T44 review round 4).
			if done {
				claimed, e := p.Claimed(ctx, key)
				if e != nil {
					return e
				}
				if !claimed {
					return fmt.Errorf("maintenance: the rolled-back destination does not carry this rollback's claim; it is not the deployment the interrupted rollback changed")
				}
			}
			if done {
				return d.WithStableAuthority(actor, func(*registry.Registry) error {
					if e := d.ReserveIdentifiedExternal(evidence, 0); e != nil {
						return e
					}
					if e := d.FinishExternal(); e != nil {
						return e
					}
					_ = p.Unclaim(ctx, key)
					return nil
				})
			}
			read = backup.ReadRollbackSourcesForResume
		}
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
		if e := p.RollbackInitialClaimed(ctx, key, func(rows map[string][]workflow.Task) error {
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
			// T43 S7: verified; hold an identified ledger intent across the destructive schema
			// change, so an ambiguous commit stays visible to every other writer until reconciled.
			return d.ReserveIdentifiedExternal(evidence, 0)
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
		}); e != nil {
			return e // an ambiguous commit keeps the rollback intent (fail closed)
		}
		// The down migration committed: release the intent (Finish re-measures the inventory), then
		// drop the claim (a leftover one is harmless).
		if e := d.FinishExternal(); e != nil {
			return e
		}
		_ = p.Unclaim(ctx, key)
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
