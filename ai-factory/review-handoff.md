# Startup routing and handoff to independent review

Read at startup or resume with a pending record, before assigning, handing off or performing independent review, and before a fix round or landing. Use the existing workflow and one primary task record even for Small. The evidence bundle is a snapshot. Follow local standards, gates and owner decisions.

Keywords: review_mode, package, pending action, ACK, fix round, coverage, ADR, landing.

## Before starting work

In the primary record, save the goal, route and rationale, writer and reviewer, contact method, delivery owner, authorization source and shared check coordination. Honor the owner's explicit choice. Use `review_mode=existing_session` for the assigned additional session. Otherwise use `review_mode=independent_subagent` in a separate context. Keep its reference pending until authorized launch, then record it and reuse that reviewer. Use a known working address. Never ask again about a settled route. Never store credentials or tokens.

Selection starts no work and grants no authority for external sessions. Never duplicate review, silently switch routes or infer PASS. Mark missing required information, permission or runtime BLOCKED and name the unblocking owner. Report author checks separately. Self-review cannot satisfy independence.

## Handoff package

Read the [package fields](reference/review-handoff/package.md) before assembly. Pin all required inputs and evidence in the existing evidence location. Unrun checks cannot pass.

- For direct packets, link the current codify result, including an evidenced no-candidate result, or record the missing applicable step and return to [codify](workflow.md#integrating-adr-checks-into-subsequent-tasks) before final approval. Reuse an existing scan and hold unresolved drafts for owner decision before commit.

Exclude .env, credentials, config secrets, transcripts and full irrelevant logs. If a source cannot be shared safely, name the missing evidence and mark the dependent gate BLOCKED. Name explicit external shared document paths without widening code scope.

Hand off once per package ID and assigned reviewer in the same record. Repeats are NOOP. The helper neither sends nor manages sessions.

<a id="pending-next-action"></a>

## The next action that must not be lost

At startup and after compaction/resume, read the explicit primary record first. Restore the [selected mode](#before-starting-work), writer, reviewer, authorized contact and pending action. Apply the same launch limits. Never create a new external session on restore. Never request known IDs or permissions again.

After `/clear`, fresh startup or resume with a valid pending record, briefly show task/checkpoint and ask “Continue?”. Wait for the user's current answer before work, review or send. Stop cannot force continuation. An explicit new request to continue this exact task counts. Prior or other session consent expires. After confirmation proceed through authorized gates without repeated questions or expanded permissions.

Compaction preserves confirmed active work. Resume the specific action without asking again. Keep waiting on unanswered questions. Stay quiet when unbound without a task. Give schema/bind help only on request. This controls continuation alone and grants no review authority.

Read the [pending fields](reference/review-handoff/package.md#pending-action) before writing the short block in that record.

**Repeat work.** In the next-action block record the failed check, new evidence, whether this is a partial retry or completed fix round, and any owner decision reference. One justified bounded retry of partial work uses no completed round; journal the stall and escalate after two cycles without progress. After one automatic completed round, take any remaining findings to the owner.

After each stage update the block. Perform only the applicable authorized next action under Small/full and local gates. Wait and record blockers for missing permission or executors. Skip unrelated skills and stages.

| State | Next applicable action |
|---|---|
| Stage completed, required checks not yet performed | Applicable authorized checks; without permission for side effects — BLOCKED |
| Checks sufficient, required review not yet handed off | Prepare the exact package and hand it to the already assigned reviewer through the current authorized contact route |
| `prepared` | The file is ready, but that is not delivery; send belongs to the delivery owner |
| `sent` | Preserve the actual transport result; await ACK/response, do not resend because of compaction |
| `acknowledged` | The reviewer confirmed the specific package; await verdict, ACK is not PASS |
| `verdict_received` | Verify reviewer, package/snapshot, scope, findings and required evidence. Changes needed → [fix round](#fix-round). Valid final verdict → next local stage. |
| QA and landing | Where applicable, record the candidate/base, reviewed staged scope, hook effects and integrated/live evidence or hold the applicable gate before commit. At landing recheck the actual tip, parent and affected evidence against the staged bytes; after merge inspect incoming ADR number conflicts. |
| Delivery unknown, held/refused, no response or stale evidence | WAITING/BLOCKED with reason and next check/owner; do not treat timeout as PASS or duplicate delivery |

Require the actual send result for `sent` and the assigned reviewer's response to this exact package for `acknowledged`. Manual owner confirmation proves sending only. A valid full response can confirm receipt and verdict together. Author files, DONE/PASS text and hooks cannot substitute for independent review.

Record intent/attempt against the action ID before sending and the actual result afterward in the same record. On interruption mark delivery unknown and check correspondence/receipt first. Never resend automatically or create another reviewer. A retry for a new package ID or after confirmed nondelivery requires current authorization. The record cannot guarantee exactly-once delivery.

On resume verify the pending action's snapshot. Preserve unchanged accepted stages and reopen only gates affected by material changes under local rules. Save the block before compaction or turn end. WAITING/BLOCKED allows ending the turn with status and next check only. DONE requires all applicable local gates and the required final verdict on the final snapshot. Review N/A needs local rationale and grants no waiver.

See [checkpoint and reset offer](task-continuation.md#checkpoint-and-reset-offer).

<a id="delivery-state"></a>
## Delivery state and security completion

Use `prepared` → `sent` → `acknowledged` → `verdict_received` in the pending block. ACK is not acceptance. Before interpreting historical security reports read the [state aliases](reference/review-handoff/package.md#historical-security-reports).

Unresolved required checks or missing required independent verdicts block DONE. Report missing runtime proof as VERIFICATION_INCOMPLETE and missing verdict as REVIEW_PENDING outside transport. Give reasons for N/A. Only an explicit owner decision can change requirements. Builds, fixtures and merges cannot replace required rows. These instructions carry no automatic CI guarantee. For scoped security work see the [proposed adapter](../adapters/security/review.md) (not activated).

## Reviewer contract

Apply the [owner request](owner-request.md) and [checkpoint](pre-code-checkpoint.md) contract with any critic, including a selected local prompt. Reconcile the requested surfaces and promises with actual entry points and the author’s search evidence. Each applicable pair has a concrete input, observable result and break attempt or existing check ID. Try to break each applicable promise × route pair using its supplied example. An omitted route is a `decision` finding. A broken or unshown promise is also a `decision` finding.

Under [assurance](../rules/assurance.md), flag a listed harm without a property or a claim wider than its evidence.
Cite the promise row and R6 or R10, and return evidence gaps to the coordinator.

Compare the current table with the agreed table on initial review and after each completed fix batch. A dropped or narrowed pair requires a sourced owner scope change. Record a result for each pair and cite any reused evidence against the current snapshot. Any missing evidence keeps the verdict open.

Independently read pinned acceptance, contracts, diff and source snapshots. Verify live root/snapshot before and after review. Assess scope sufficiency and relevant untracked files. Use the author's summary only for navigation. Separate your checks from accepted pinned raw author evidence.

Default to read-only. Never edit source/config/index. Write locally authorized artifacts only in the designated evidence location. Before reset/seed/install or shared access agree on operation, owner, slot and side effects. Test needs alone grant no permission.

Rerun the plan's success-criteria commands verbatim. The author may identify the kit check run directory. Rerun those checks. Record commands you cannot run as BLOCKED with reasons. Carry accepted journaled deviations to delivery.

Each finding: `file:line`, specific consequence, evidence/reproduction or verification method, blocking/nonblocking, confidence. Verdict: reviewer reference, package/snapshot ID, checked scope/axes, findings, checks/evidence and limitation. The verdict message names the model and effort that produced it. An absent/empty/incomplete response means **review NOT_TESTED, required gate BLOCKED**. Structural checks cannot prove independence or truth.

### Closing check

Check delivery before reporting ready, even for direct fixes. Use one checker per delivered result. Keep the closing check inside the final review by a fresh agent when one exists.
For a series, keep ticket checks and check the composed result once.
Skip the closing check for trivial one-step work. For any factual or non-code answer, address the
exact question with evidence or “unknown”. A factual answer alone needs no table or agent.

Choose the checker before dispatch. Start the check in the first review of the finished work after codify.
Use the direct or assigned reviewer in a fresh context. Keep any human review. It cannot replace this pass.
If the reviewer saw the author’s conclusions before the first pass, keep the gate open until
the project’s route supplies a clean reviewer. The same reviewer may check later fix rounds.
Honor the selected route and never silently replace an assigned reviewer.

With no final review by a fresh agent, including when only a human reviewed the work,
check for a separate plan, children or multiple requirements. The Small checkpoint inside a task record does not count as a separate plan.
Any one of these calls for one fresh agent. Start it if the project’s rules or a recorded owner decision allow it.
Otherwise ask once, record the answer and wait for permission.
Use inspector-review if available. Without it, the fresh agent follows this section.
Only if no clean agent is available, mark the gate BLOCKED.
For other small work, fill the rows yourself and say “checked by the author”.
If scope grows, choose the route again before continuing.

**First pass.** Read sources only. Check the source list yourself. Record exact quotes
of the owner’s words and later corrections with source locations. Read the agreed plan,
mockup, acceptance criteria, decisions and applicable rules where they exist. Inspect the frozen candidate
including staged, uncommitted and relevant untracked files. Name what you could not open
and mark affected rows not checked. Include missing sources in the first rows you report. Give each live clause and each agreed acceptance or trial criterion its own row with an ID.
Record each owner message by location as work, a question with its answer or working instructions.
Only work adds deliverables. Read the question before a short reply to identify what it approved.
Plan notes never prove delivery. Distinguish text present from behavior demonstrated.
A correction replaces only the clause it corrects. Until the rows are saved,
withhold reports, child conclusions, earlier reviews and author summaries from the checker.
Stage access within the same package. Keep the first pass free of author conclusions
even when the task record contains them. Release the full safe packet in the second pass.

**Siblings.** Trace real callers and agreed routes for each changed rule and each
rule the answer relies on. For text or rules, find all places that state, link or test the rule.
Use the list below for behavior, including consumers of changed rules.
If behavior changed and code-review is installed, see [test ideas](../skills/arch/code-review/references/break-it.md).

- Follow all entry points that exist in the project (for example, a user interface, call, command, job or import). Check every operation on the same data (create, change, remove, restore).
- Check the other side of each relation, every reader of the same value and each supported environment.
- Try empty, late, failed, partly done and repeated cases. After partial success, what persisted, what did the caller or user learn and what happens on retry?

For each sibling record the result with evidence, not applicable with a reason, or not checked.

**Second pass.** After saving the rows, open the child records, coder’s result block
and reports. Reconcile author searches and compare the evidence with each row.

In the existing review report mark each item done, not done, deferred by the owner or not checked.
Apply the [item rules](../rules/subagent-orchestration-ledger.md#accepted-items) to all rows.
Keep [proof status](../rules/assurance.md) separate. Put everything except done first
in the owner message. Apply the [final review](#final-review-coverage-and-adr-decisions) duties for decisions and documents.

**Delivery.** The corrected request, agreed plan, acceptance criteria, contracts, decisions,
adopted rules and anything the change breaks or newly exposes define required work.
Return NEEDS CHANGES for any required gap, however old. A documented valid boundary is a supported path. So is input that a supported entry point accepts by contract.
List unrelated faults and inputs without a supported path separately for the owner. Neither blocks delivery.
Lead with credible unresolved risks of irreversible harm to data, safety or security.
Ask the owner to decide before releasing the affected part. Risk alone proves no bug. Hold only that part. The verdict on the rest stands.

The request, acceptance criteria, active contract, plan, CI rules and review route define required proof.
A required item left not checked also lacks required proof.
Reuse current shared evidence only where allowed for this revision, scope and property. Honor mandatory reruns. If required proof is missing, stale or about the wrong property,
return NOT VERIFIED. Both verdicts keep the gate BLOCKED.
For unavailable optional checks report “not checked” and “Not proven” without blocking.
In both cases name who can run the check and the next step.
Follow the [fix round](#fix-round). Recheck every row after each completed batch, including the last.

### Fix round

A changes-needed verdict ends with a self-contained fix brief. Give the location, expected result and proving check for every blocking finding. A fresh writer in a separate context applies the brief and records a fix or rejection with a reason for each non-blocking finding. Use the authorized independent route for a fresh review of the complete delta.
Follow the [coder launch instructions](models.md#route-and-fallback-at-launch) for every fresh writer and retry, including the new result block.

Carry each advisory finding forward by location and rule ID (R or D) until the reviewer
records a disposition: fixed (verified on the new diff), rejected (reason and
evidence checked), or N/A (reason). Missing or inadequate dispositions keep
review open. The underlying issue blocks if it violates an adopted rule or
demonstrates a requirement failure.


Run one automatic fix round under current authorization. The owner arbitrates remaining findings after that round. A writer who fails to return or leaves the brief partly applied does not consume the round. Allow one bounded retry in a fresh context using the writer's working file. If the delta is still incomplete, record the block for the owner. Re-review starts only once the delta is complete.

For an unfinished batch, all pairs stay pending on a partial return. Use the working file for one bounded retry in a fresh context. If it finishes, re-check the completed batch; if still incomplete, block for the owner. Independent rechecks use completed deltas.

Re-check every agreed promise × route pair after each completed fix batch, including the terminal batch. Use the assigned independent checker or a recorded author check when independent review is justifiably N/A. Give each pair a result and record the results before stopping or rebinding. Keep the gate unresolved: a required check without a checker stays open. This check does not start a fresh full critique or change which edits earn one.

## Final-review coverage and ADR decisions

Before dispatch or direct final review, read the [eight coverage questions](reference/review-handoff/coverage.md). Answer all in the existing independent review without extra agents or trackers. Keep the five planning lenses separate. With `code-review`, Standards covers rules/docs/decisions and Spec covers acceptance/plan behavior. Both may flag overlapping evidence. Keep verdicts separate and reuse executed evidence. Local contracts prevail. Record evidence or explicit N/A with reason in the existing report. Omission never counts as N/A.

Check the [required coder result block](models.md#route-and-fallback-at-launch) against the current diff and apply the reviewer disposition above to every base/language/design finding.

If the diff touches the mapped `rules` or `adr` directories, or the kit's `rules/` or `ai-factory/`, `docs/`
or tracked `AGENTS.md` files, apply this gate whenever it adds, changes, removes or renames a file in that
scope. For each such diff, scan the changed documents against their neighbours for contradictions and
duplication without a clear owner, and record the scan in the existing review report. The corpus scan is
required and report-only. Record changed documents (including old paths on rename), neighbours, command
and exit code, and the semantic verdict with evidence.

- **Kit review.** Use the candidate package's `tools/doc_checks.py` and
  [corpus scan reference](../skills/utils/doc-validation/references/corpus-scan.md) even if only an ADR
  directory is mapped. In the candidate package run
  `python3 -I tools/doc_checks.py --root . --scope ai-factory --scope rules --scope docs --index README.md`
  plus an explicit `--index` for every packaged `SKILL.md`. Read changed tracked `AGENTS.md` semantically too.
  If the candidate package lacks the helper or reference, mark the scan UNRESOLVED.
- **Connected project review.** Run the installed kit's `tools/doc_checks.py` with `python3 -I` and the reviewed
  project as `--root`, passing its mapped `adr` and `rules` directories as `--scope`. Use the installed skill's
  corpus scan reference. If a required mapping is missing or the installed kit lacks the helper or skill
  (including an older or core-only install), mark this scan UNRESOLVED. The helper skips the orphan check
  unless given an explicit index. To run it, pass the project's entry documents, such as the root README,
  as `--index` arguments.

Either route may reuse equivalent same-snapshot test-suite mechanical evidence. Perform the required semantic
reading for the review. Missing required scan evidence stays UNRESOLVED. The checks below still govern accepted decisions.

The reviewer explicitly records **both** ADR checks on the final snapshot:

1. **Existing decisions:** Use the list in the pre-code checkpoint to inspect relevant accepted and superseding ADRs. Cite paths/status and check compliance and factual freshness against changed behavior. For N/A give search locations and scope reason. Missing/unreadable required evidence is BLOCKED. Green tests cannot waive decisions. Separate factual corrections from changes to decisions or rejected alternatives. Use local supersession/approval for changes and preserve history.
2. **Decision material:** Compare new or changed material choices with the repository ADR threshold. Record candidates and rationale, existing coverage or scope-specific N/A. Avoid automatic ADRs for edits, recaps or TODOs. Without a threshold propose [four-gate criteria](repo-evidence.md#adr-gates) for owner agreement. Assign unresolved material decisions an owner and keep the gate open. In final review check codification drafts against the threshold and existing ADRs for contradictions and number collisions. Promote each missed candidate as a finding to draft in the fix round.

Read the [ADR fields](reference/review-handoff/package.md#adr-results) before recording results. The author supplies navigation. The independent reviewer verifies sources and disposition. Silence or a generic ADR check without scope/evidence leaves review incomplete. Helpers and CI offer no automatic detection guarantee.

## Integrated acceptance without a second tracker

Keep each required lens/axis verdict and scoped raw evidence identifiable in the primary record. Before DONE the completion owner records whether the composed slice meets acceptance and referenced design constraints. Cite executed cross-boundary checks or explicit NOT_TESTED/BLOCKED limits. Preserve original findings and blockers. Never vote or treat partial PASS as end-to-end proof. Follow the [lifecycle route](feature-lifecycle.md#whole-design-bounded-slices-one-acceptance) in that record. Required unresolved checks block DONE. Name optional excluded boundaries without reporting failures.

## Changes after review

Apply the [fix-round promise check](#fix-round) to each completed batch before rebinding the verdict.

PASS covers only reviewed scope and snapshot. After fixes provide the final delta from that snapshot. The reviewer identifies affected checks and criteria, separately confirms scope changes and rules on the final package ID. Include new relevant files. Explicitly accept unchanged evidence only for unchanged inputs. Do not carry an old PASS over to changed acceptance/diff/untracked files. Verify provenance after base/HEAD changes; this alone does not require repeating all tests. Repeat full gates for irrelevant edits only when locally required.

## Optional stdlib helper

Read the [helper instructions](reference/review-handoff/helper.md) before using the tool. Use canonical paths and replace example values. Read the scoped diff and source/reference blobs through the manifest. Recheck freshness before verdict/apply. Ignore irrelevant out-of-scope edits. Block empty responses, missing evidence, reviewer mismatches and stale packages. For unsupported formats use the same fields manually and report NOT_TESTED without installing tools.
