Read before assembling a review package or recording a handoff, finding or verdict.

# Review evidence formats

## Package

Minimal self-contained package in the existing evidence location:

- task ID, author session ID, selected route/owner/reviewer reference and transfer status `prepared/sent/acknowledged/verdict_received` in the primary record;
- exact repo/root, branch, resolved base commit, HEAD; explicit file scope with tracked dirty and relevant untracked files, SHA-256 of current and baseline bytes, exact diff;
- acceptance and relevant contracts: exact path + SHA-256 + snapshot copy of the required document (or a self-contained excerpt with provenance), not just the author's paraphrase;
- for a critical-scope decision, include its locator, matching scope and initialization boundary in the Standards package;
- the pinned request section and its revision plus the agreed promise × route table, linked from the existing acceptance package; carry over acceptance IDs and evidence references;
- evidence: command/scenario, exit code, PASS/FAIL/BLOCKED/NOT_TESTED/N/A, scope/revision, raw artifact/hash, limitation; an unrun check does not become PASS;
- constraints, non-goals, permissions, resource limits, unresolved decisions, next owner.

## Pending action

Keep a short block in that same record (not a new tracker): `task/stage + snapshot/package ID; review_mode; writer; reviewer; contact mechanism + delivery owner + authorization source; action ID + next action + owner; transfer state + evidence pointer; required final verdict + evidence pointer; blocker/next check`.

## Finding and verdict

Each finding: `file:line`, specific consequence, evidence/reproduction or verification method, blocking/nonblocking, confidence. Verdict: reviewer reference, package/snapshot ID, checked scope/axes, findings, checks/evidence and limitation. The verdict message names the model and effort that produced it.

## ADR results

Put results in the same review/task record: `existing ADRs: paths/status + verdict
or N/A(reason); decision material: candidates/disposition + evidence or N/A(reason);
required follow-up: owner + stage`.

## Historical security reports

For historical security reports, `PREPARED`, `SENT`, `VERDICT_RECEIVED` are aliases for the corresponding lowercase states; `AWAITING_DELIVERY` is a WAITING reason with a delivery owner/next action, not a separate transport state. Legacy `delivered` means `sent` only with delivery evidence; `responded` means `verdict_received` only with a valid response from the required reviewer to this snapshot. This documentation delta does not change runtime schemas/helpers.
