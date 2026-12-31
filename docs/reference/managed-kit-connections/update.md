Read this when you need to update the kit, select components or recover an interrupted move.

## One update writer, complete component selection

Inspect the current managed inventory, installed.json, latest receipt integrity,
actual signatures, pending transaction and unmanaged files first. A running agent
alone does not prove a writer; coordinate actual writers and recheck touched files.
Use the installer's lock and exclusive-window contract. Four consumers do not mean
four concurrent updates of the same kit.

Build and independently verify an exact package using the normal manifest/export
workflow. Do not include local credentials, routes, caches or private evidence.
The installer's default plan is read-only. Every requested `--component` contributes
to the **complete desired set**, not an incremental addition: retain all existing
needed components and inspect every proposed removal. Never update with only the
new skill's component. Use explicit source/destination paths and the reviewed
plan ID for `kit.py update --execute --exclusive-window`.

After an update, read its `projects` report: each listed project is OK, NEEDS_REPAIR (run
the `kit.py project install` command it names) or PROBLEM (for example a root that no longer
exists: restore the checkout, `kit.py project move-root`, or `kit.py project remove`).

One global kit per home: `~/.agents/.ai-factory-instructions/owner.json` names it. Registering
instructions or capture from another kit directory stops with HOME_BOUND_TO_ANOTHER_KIT and
names the existing kit; run the update from that kit. `tools/connect-skills.sh` refuses
the same way.

A kit is not moved to another directory, and no command releases a home's binding; rolling
back the registration does not either. For another home or computer, clone the repository,
install a new kit there (see [Bootstrap a fresh home](phase1.md)) and connect
the projects to it with `kit.py project install`.

Older releases had a `kit.py move` command. A kit they moved stays valid: its instruction
lineage starts with a current record that only the move record in
`.ai-factory-state/move-records` created, so keep that directory. Later instruction updates and
their rollbacks accept that start when the move record matches it, and still require a receipt
for every other parent. If such a move was interrupted, the kit holds
`.ai-factory-state/move-interrupted.json` and every `kit.py` command on it refuses; recover it
with the release that started the move: `kit.py move --root <root> --recover`.

Keep checksums and receipts as integrity evidence. Projects reference the stable
managed root rather than a development branch or commit-specific checkout. A kit
update is an explicit reviewed publication; it is not a background Git pull.
Source Git changes must not block product work merely because the source checkout
is dirty or on a task branch. Runtime hooks, images, credentials, grants and data
remain separately controlled; installing helper files does not activate them.

For HANDOFF_HOOKS_REMAIN or COMPONENT_REMOVED, see [The removed native handoff](handoff.md).

## Recovery of inconsistent historical metadata

Mismatch means BLOCKED, not permission to rewrite installed.json or forge a receipt.
Preserve the full current kit, state, unmanaged files and exact overlay differences.
Only restore metadata from independently verified authoritative original bytes,
using guarded before hashes, backups and a separate recovery record. Do not call
that intermediate overlay receipt-consistent when it is not.

Rehearse a normal full-component update on an isolated copy, including retained
unmanaged data, repeat NOOP and rollback. A new genuine transaction can establish
forward consistency; retain the old discrepancy in its before-state and recovery
evidence. Rollback to an already-inconsistent baseline restores that historical
limitation too. Verify new installed/receipt equality and actual signatures before
connecting projects. Concurrent changes block the affected action, never trigger
reset, clean, untracking or blind retry.

## Verify each consumer and keep the limits honest

Verify the complete install receipt and actual managed signatures, retained local
files and repeat update NOOP. Check native discovery separately in each real project
context: installed canonical paths, enabled state, no dangling/older shared aliases,
and unchanged unrelated skill entries. Files/fixtures prove neither model access
nor invocation. Preserve existing live capture and verify authorized search routes
without emitting secrets or archive text.

Already-loaded session instructions may remain cached. Arrange rereading or a new
session at a safe boundary; do not terminate active work or claim a kit update changes
model memory. The supported guarantee is the current reviewed installed kit, not
continuously latest remote main or automatically refreshed running sessions.
