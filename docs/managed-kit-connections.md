# Managed kit updates and global skill discovery

Read this before installing or updating a managed kit, connecting a project or recovering a home.

Key words: kit.py, bootstrap_host.py, phase1, setup, check, Python, hooks, dashboard, archive, restore, Obsidian.

Factory skills are installed once in an explicitly selected managed kit. Global
agent discovery links to that installed kit. Project-specific Factory wiring lives
in AGENTS.local.md; CLAUDE.local.md may import it. Preserve project AGENTS.md as its
existing project contract. Do not inject Factory policy blocks there, vendor shared
skills into projects, or create project-local links to a development checkout.
The source repository's maintainer AGENTS.md is not a cross-project entry point.
See the [shared-source mode withdrawal notice](shared-source-mode.md) for the retired wiring.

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

One global kit per home: `~/.agents/.ai-factory-instructions/owner.json` names it. Registering
instructions or capture from another kit directory stops with HOME_BOUND_TO_ANOTHER_KIT and
names the existing kit; run the update from that kit. `tools/connect-skills.sh` refuses
the same way.
Never delete the owner file to get past this. A takeover needs an explicit separately reviewed migration.

A kit is not moved to another directory, and no command releases a home's binding; rolling
back the registration does not either. For another home or computer, clone the repository,
install a new kit there (see [phase1](reference/managed-kit-connections/phase1.md)) and connect
the projects to it with `kit.py project install`.

Keep checksums and receipts as integrity evidence. Projects reference the stable
managed root rather than a development branch or commit-specific checkout. A kit
update is an explicit reviewed publication; it is not a background Git pull.
Source Git changes must not block product work merely because the source checkout
is dirty or on a task branch. Runtime hooks, images, credentials, grants and data
remain separately controlled; installing helper files does not activate them.

## Before you apply a plan

Close all Claude Code and Codex sessions in this home, including the one running setup, before applying setup or removing old handoff hooks.
Copy each named hook file first. Preserve other hooks and permissions. Keep empty Codex groups when later groups depend on their position. Never write trust hashes yourself.

Keep the instruction spec private. Private receipts contain full original documents and must not be published.
Never clear the pending barrier, edit a receipt or replay a subordinate transaction to get past a block.

A probe leaves permanent records and can send older queued turns. Backup and import sets hold unencrypted conversations and secrets. Close agents and pause workers before backup or restore. For import, disable automatic starts until you check the result.

**Permanent deletion loses every captured conversation.** Remove projects first, stop the archive and verify the run label on all six volumes before deleting any. Remove the state volume last. Keep shared database images.

## Choose a guide

| I want to … | Open |
| --- | --- |
| Update the kit, select components or recover an interrupted move | [update](reference/managed-kit-connections/update.md) |
| Remove old hooks after HANDOFF_HOOKS_REMAIN or COMPONENT_REMOVED | [handoff](reference/managed-kit-connections/handoff.md) |
| Approve Python or investigate an interpreter change | [python](reference/managed-kit-connections/python.md) |
| Connect global skills and verify discovery in each project | [skills](reference/managed-kit-connections/skills.md) |
| Connect a project, select an adapter or retire old links | [project](reference/managed-kit-connections/project.md) |
| Connect a project vault or interpret Obsidian checks | [obsidian](reference/managed-kit-connections/obsidian.md) |
| Start a fresh home or resume an interrupted phase 1 run | [phase1](reference/managed-kit-connections/phase1.md) |
| Run check and interpret the results without sending turns | [check](reference/managed-kit-connections/check.md) |
| Send a synthetic record and check its receipt | [probe](reference/managed-kit-connections/probe.md) |
| Preview setup and interpret the module table | [setup](reference/managed-kit-connections/setup.md) |
| Apply the setup plan, resume a run or interpret exit codes | [apply](reference/managed-kit-connections/apply.md) |
| Start, repair or remove the local dashboard | [dashboard](reference/managed-kit-connections/dashboard.md) |
| Create, finish, start or remove the local archive | [archive](reference/managed-kit-connections/archive.md) |
| Take over an EXTERNAL Compose archive | [import](reference/managed-kit-connections/import.md) |
| Back up the archive or check a failed copy | [backup](reference/managed-kit-connections/backup.md) |
| Restore a backup or recover an interrupted restore | [restore](reference/managed-kit-connections/restore.md) |
| Migrate legacy instructions or roll back a partial registration | [migration](reference/managed-kit-connections/migration.md) |
| Resolve INSTRUCTION_TARGET_EDITED after a manual edit | [edits](reference/managed-kit-connections/edits.md) |

## The removed native handoff

Follow [hook removal instructions](reference/managed-kit-connections/handoff.md) before retrying.

## The archive that `setup` creates

[Check volumes and secrets before removal](reference/managed-kit-connections/archive.md).

## Before a restore

Use a trusted set. Copy the current archive before removing anything, even if damaged. Verify the copy before removing containers, networks or volumes.

Restore loses later conversations. Projects and grants added later are missing.
Grants revoked later work again. Check access before resuming work.

Follow [the restore sequence](reference/managed-kit-connections/restore.md).
