Read this when you need to resolve INSTRUCTION_TARGET_EDITED after a manual edit.

### When a managed instruction file was edited by hand

Rollback compares each whole instruction target with the two states it recorded (before and after the update); an
update re-classifies the target's managed fragments and also stops on content it cannot classify. A hand edit anywhere
in a target therefore blocks both. `kit.py rollback` then reports

    INSTRUCTION_TARGET_EDITED: ... target <n> recipe <recipe> sha256 <current> expected <hash>[ or <hash>]

with 12-hex hash prefixes and no path. `<n>` is the target's position in the transaction's instruction files, in the
same order as the update plan and the private receipt list them. To reconcile:

1. Copy your change somewhere outside the managed targets.
2. Put the target back to exactly the bytes the kit wrote: its sha256 must start with one of the expected prefixes
   (`shasum -a 256 <file>`). The private receipt holds both recorded documents.
3. Re-plan, review, then execute the rollback or update as usual.
4. Keep personal or project rules in the project's `AGENTS.local.md`, or change a managed target only through a
   reviewed instruction spec, not by editing it in place.

Never clear the pending barrier, edit a receipt or replay a subordinate transaction to get past this block.

## Review the plan and recover a partial migration

The default update is a read-only plan. Review its exact target hashes and execute
only with `--execute --exclusive-window --plan-id <id>`. There is one shared-home
writer binding, root lineage, and a pending barrier: normal updates/rollbacks cannot
bypass an unfinished instruction transaction. Existing registered capture may be
included only when its plan changes **no host configuration** and no registration. Two capture
changes are admitted on their own: an interpreter rebuild (`--capture-rebuild`) and one first
registration ([conditions](../../managed-capture.md#first-registration-after-the-instructions-are-registered)).
Private receipts contain full original documents and must not be published.
Targets retain their original modes; receipt/state directories are private. Arbitrary
appended user instructions remain byte-for-byte intact; unknown/ambiguous policy
fragments block instead of being guessed or silently deleted.

This is a journaled **multi-resource operation, not an atomic group**. Preimages are
validated and durably saved before delegated installation. A partial failure reports
`BLOCKED` with its outer transaction ID and leaves a pending journal. Do not replay,
clear markers, or roll back a subordinate kit/capture transaction directly. Use the
**same reviewed package's updater** (retain the package for recovery):

```sh
python3 -I -B /absolute/reviewed-package/tools/kit.py rollback \
  --root /absolute/managed-kit --transaction <outer-id>
# After inspecting that fresh rollback plan:
python3 -I -B /absolute/reviewed-package/tools/kit.py rollback \
  --root /absolute/managed-kit --transaction <outer-id> \
  --execute --exclusive-window --plan-id <rollback-plan-id>
```

Rollback restores the exact captured preimage, including an empty Codex file only
when it was originally empty. An initially canonical file stays canonical. All
restore bytes, target states, latest lineage and delegated transaction ownership
are checked before restoration; foreign edits or uncertain child outcomes block.
The shared-home writer binding remains after rollback, preventing another managed
root from independently taking over the same instruction targets.
