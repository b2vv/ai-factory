# Kit updates and recovery

Read this when you need to update the kit, select components or recover an interrupted move.

Follow [One update writer, complete component selection](../../managed-kit-connections.md#one-update-writer-complete-component-selection) through the reviewed update.

After an update or an executed rollback, read the `projects` report. Each listed project is OK, NEEDS_REPAIR (run
the `kit.py project install` command it names) or PROBLEM (for example a root that no longer
exists: restore the checkout, `kit.py project move-root`, or `kit.py project remove`).
If you see `NOT_CHECKED`, read the reason. For each project, run
`<kit>/tools/kit.py project install --root <kit> --project <root>` without `--apply`.
Use the installed kit's own script, including after a rollback. It compares the project
with its own release. If the kit lacks the `project` command, checks must wait until
you update the kit again.

Older releases had a `kit.py move` command. A kit they moved stays valid: its instruction
lineage starts with a current record that only the move record in
`.ai-factory-state/move-records` created, so keep that directory. Later instruction updates and
their rollbacks accept that start when the move record matches it, and still require a receipt
for every other parent. If such a move was interrupted, the kit holds
`.ai-factory-state/move-interrupted.json` and every `kit.py` command on it refuses; recover it
with the release that started the move: `kit.py move --root <root> --recover`.

For HANDOFF_HOOKS_REMAIN or COMPONENT_REMOVED, see [The removed native handoff](handoff.md).

Check the receipt, signatures, retained files and repeat update NOOP, then [verify discovery in each project](skills.md#verify-each-consumer-and-keep-the-limits-honest).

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
