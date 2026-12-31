# Check a pending action

Use this command and field list when you choose the optional read-only check.
Read the [input restrictions and result limits](../../task-continuation.md#optional-read-only-pending-action-check)
before running it.

## Command

```sh
python3 -B "$KIT/runtime/checkpoint/pending_action.py" \
  --root /explicit/canonical/repository \
  --record /explicit/canonical/existing-task.md --task TASK-ID
```

## Record fields and completion evidence

The schema requires task/revision/stage, root/HEAD, a nonempty map of scoped file
SHA-256 values (`null` declares an absent/deleted path), writer/reviewer and review
mode, action ID/owner, next action, contact/delivery/authorization-source descriptions,
state/transfer, runtime availability, required-final-verdict flag and a checks list.
`superseded` is also supported when explicit ordering evidence establishes its
replacement; it never auto-follows that replacement. `waiting`, `blocked` and `paused` require `next_check`; unavailable runtime requires
`blocked`. A reviewer must differ from the writer; `existing_session` requires an
assigned reference. These are declarations, not authenticated identities.

For `completed`, list the applicable checks. Every required check must be PASS;
a PASS includes an existing evidence `path`, its `sha256`, and `snapshot_id` (the
helper's digest of root/HEAD/scope, available from an earlier consistent read).
An optional non-PASS/N/A needs a reason. Check applicability and evidence truth are
still the operator's responsibility. Required final review needs `verdict_received`,
package ID, verdict path/hash and a verdict matching task/revision/root/HEAD/scope/
package/reviewer, `outcome: ACCEPTED`, no blocking findings, and nonempty evidence.
Otherwise an explicit local `review_na_basis` is required. Use the existing review
package/gates to establish real acceptance; this checker cannot replace them.

## Ordering fields

The supplied declarations are:

- `observations`: up to 64 unique `id`, `kind` (`task` or `decision`), `subject`,
  normalized `value`, and `source` objects. Task values are planned, pending,
  in_progress, waiting, blocked, paused, completed, superseded or unknown. Decision
  values are allow, block, defer or unknown for one explicitly named topic. A
  superseded task additionally names its `replacement`, never itself.
- `supersedes`: optional observation IDs for the same kind/subject, plus a `resolution`
  source quoting the actual supersession basis. Acyclic links retire older claims;
  time, file order and a role label do not. The helper verifies the citation, not
  whether the source truly has authority to supersede another decision.
- `dependencies`: explicit predecessor `task_id` and `outputs` evidence objects.
  Each relevant predecessor needs an unambiguous completed observation and at least
  one current output. Missing/uncompleted/superseded predecessors block; the helper
  does not silently substitute a replacement or recursively schedule a graph.
- `decision_topics`: the applicable observed owner-constraint subjects. Conflicting
  live values need reconciliation; block/defer blocks implementation. An allow claim
  is not security approval, new authorization or proof of source authorship.
- `direction`: `task`, `roadmap`, `approval` and `coverage` sources, a short `rationale`,
  `assessment` (aligned/conflict/duplicate/partial/unknown), and a `completed` list.
  Each delivered item names its `task_id`, `relation` (distinct/overlap/duplicate/unknown)
  and `evidence`. An empty delivered list still needs sourced coverage rationale.
  Here roadmap can be the current agreed direction/task contract where no roadmap
  exists. Semantic correspondence is declared by the agent and independently checked
  where required; it is not inferred from prose by this helper.

Each source/output/evidence object has a relative `path`, full-file `sha256` and
exact `quote` (8–4096 characters), plus optional `base: repository` or `base: record`
(the default). All named files are bounded, path-checked and re-read for observed drift.
For prose already in the primary Markdown record, use `base: primary`, omit `path`,
and hash the UTF-8 quote itself. That quote must occur outside the pending-action
JSON block; quoting a claim only inside its own JSON cannot serve as evidence.
The whole primary record is already checked for concurrent changes. This avoids a
self-referential full-file hash or a second primary document. Pure JSON records use
external existing source references instead.
