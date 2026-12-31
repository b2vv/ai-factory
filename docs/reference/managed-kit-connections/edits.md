# Manual edits to managed instructions

Read this when you need to resolve INSTRUCTION_TARGET_EDITED after a manual edit.

## When a managed instruction file was edited by hand

Rollback compares each whole instruction target with the two states it recorded (before and after the update); an
update re-classifies the target's managed fragments and also stops on content it cannot classify. A hand edit anywhere
in a target therefore blocks both. `kit.py rollback` then reports

    INSTRUCTION_TARGET_EDITED: ... target <n> recipe <recipe> sha256 <current> expected <hash>[ or <hash>]

with 12-hex hash prefixes and no path. `<n>` is the target's position in the transaction's instruction files, in the
same order as the update plan and the private receipt list them. For example, if the message names target 2, find the second instruction file in the plan and the corresponding entry in the private receipt. Compare the current hash prefix with both expected prefixes before selecting the recorded bytes.

To reconcile:

1. Copy your change somewhere outside the managed targets.
2. Put the target back to exactly the bytes the kit wrote: its sha256 must start with one of the expected prefixes
   (`shasum -a 256 <file>`). The private receipt holds both recorded documents.
3. Re-plan, review, then execute the rollback or update as usual.
   If the migration stopped with `BLOCKED`, take the outer transaction ID from that report.
   Use the updater from the same reviewed package to preview the rollback:

   ```sh
   python3 -I -B /absolute/reviewed-package/tools/kit.py rollback --root /absolute/managed-kit --transaction <outer-id>
   ```

   Inspect the target hashes in that plan. Repeat the command with
   `--execute --exclusive-window --plan-id <rollback-plan-id>` using the fresh rollback ID.
   See [migration](migration.md) for the transaction boundary.
4. Keep personal or project rules in the project's `AGENTS.local.md`, or change a managed target only through a
   reviewed instruction spec, not by editing it in place.

Never clear the pending barrier, edit a receipt or replay a subordinate transaction to get past this block.
