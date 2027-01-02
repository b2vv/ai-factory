package maintenance

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/registry"
	"aifactory.local/storage/internal/workflow"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
)

func migrationHash(s string) string { h := sha256.Sum256([]byte(s)); return hex.EncodeToString(h[:]) }

// PrepareArchiveSchema is explicit offline maintenance after the control
// downgrade witness. Ready schemas are inspected without taking an unrelated
// intent, so interrupted source/index operations can resume safely.
func PrepareArchiveSchema(ctx context.Context, d *control.Durable, actor registry.Principal, project string, source *archive.MongoStore, pg *workflow.PGStore) error {
	if source == nil {
		return control.ErrBlocked
	}
	evidence := budget.Evidence{Kind: "archive-schema-v2", KeyHash: migrationHash(project), PayloadHash: migrationHash(fmt.Sprintf("metadata-v2:pg=%t", pg != nil))}
	return d.WithArchiveWriter(actor, project, func(tx *control.ArchiveTransaction) error {
		if tx == nil || d.Budget() == nil {
			return control.ErrBlocked
		}
		return prepareSchemas(ctx, d, source, pg, evidence)
	})
}

// Startup reservations cannot alias an offline reservation for any project ID.
var startupSchema = budget.Evidence{
	Kind:        "archive-startup-v2",
	KeyHash:     migrationHash("empty-registry"),
	PayloadHash: migrationHash("metadata-v2:pg=true"),
}

// StartArchiveSchema inspects populated archives and prepares only an empty registry.
// Run before opening intake or the search store, which caches the schema version.
func StartArchiveSchema(ctx context.Context, d *control.Durable, source *archive.MongoStore, pg *workflow.PGStore) (bool, error) {
	ready := false
	err := d.WithStableAuthority(registry.Principal{Kind: registry.Operator}, func(r *registry.Registry) error {
		if d.Budget() == nil {
			return control.ErrBlocked
		}
		both := source != nil && pg != nil
		eligible := both && len(r.Projects()) == 0
		for _, p := range d.Budget().Snapshot().Pending {
			if p.Evidence.Kind == startupSchema.Kind && (!eligible || p.Evidence != startupSchema) {
				return fmt.Errorf("%w: incompatible pending archive schema preparation: re-enable MongoDB and PostgreSQL and restart", control.ErrBlocked)
			}
		}
		if !both {
			return nil
		}
		if !eligible {
			var err error
			ready, err = archiveSchemasReady(ctx, source, pg)
			return err
		}
		if err := prepareSchemas(ctx, d, source, pg, startupSchema); err != nil {
			return fmt.Errorf("archive schema preparation: %w", err)
		}
		ready = true
		return nil
	})
	return ready, err
}

func archiveSchemasReady(ctx context.Context, source *archive.MongoStore, pg *workflow.PGStore) (bool, error) {
	mongoReady, err := source.MetadataSchemaReady()
	if err != nil {
		return false, err
	}
	pgReady := true
	if pg != nil {
		pgReady, err = pg.ArchiveMetadataReady(ctx)
		if err != nil {
			return false, err
		}
	}
	return mongoReady && pgReady, nil
}

func prepareSchemas(ctx context.Context, d *control.Durable, source *archive.MongoStore, pg *workflow.PGStore, evidence budget.Evidence) error {
	established, err := archiveSchemasReady(ctx, source, pg)
	if err != nil {
		return err
	}
	pending := d.Budget().Snapshot().Pending
	if established && (len(pending) == 0 || len(pending) == 1 && pending[0].Evidence != evidence) {
		return nil
	}
	cost := archive.SchemaLogicalBytes()
	if pg != nil {
		cost += workflow.SchemaLogicalBytes()
	}
	if err := d.ReserveIdentifiedExternal(evidence, cost); err != nil {
		return err
	}
	if err := source.EnsureMetadataSchema(); err != nil {
		return err
	}
	if pg != nil {
		if err := pg.UpgradeArchiveMetadata(ctx); err != nil {
			return err
		}
	}
	established, err = archiveSchemasReady(ctx, source, pg)
	if err != nil {
		return err
	}
	if !established {
		return control.ErrBlocked
	}
	return d.FinishExternal()
}
