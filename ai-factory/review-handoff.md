> Runtime examples below use `$KIT` as an explicitly selected absolute root of this release; `$PREVIOUS_RELEASE` is the immutable prior release when testing upgrades. This path update does not activate or change helper behavior.

# Startup routing and handoff to independent review

This contract supplements the current workflow; it creates no additional tracker or orchestrator. Small retains one primary task record; insert the fields below there. An evidence bundle is a derived snapshot for review, not a second plan. Local standards, gates and owner decisions remain in force.

## Before starting work

In the current primary record, write the review goal, `review_mode=existing_session` for an already assigned additional session or `review_mode=independent_subagent` if there is no additional session; writer/reviewer reference (pending until authorized spawn), selection rationale, current contact mechanism, delivery owner, authorization source and coordination of shared-resource checks. The owner's explicit choice takes precedence. Do not ask again about an already determined route; mark genuinely unknown required information BLOCKED with an owner for clarification.

Selecting the mode does not start review/security or authorize new external sessions. Existing-session uses the already assigned reviewer without duplication; independent-subagent is a separate context under current authorization, with its reference recorded after launch. Author self-review is not independent review. Selected runtime unavailable → BLOCKED, without silent fallback or PASS. After compaction/resume, restore the saved mode and pending action rather than choosing anew. A confirmed route does not mean review completed; report author checks separately.

## Handoff package

Minimal self-contained package in the existing evidence location:

- task ID, author session ID, selected route/owner/reviewer reference and transfer status `prepared/sent/acknowledged/verdict_received` in the primary record;
- exact repo/root, branch, resolved base commit, HEAD; explicit file scope with tracked dirty and relevant untracked files, SHA-256 of current and baseline bytes, exact diff;
- acceptance and relevant contracts: exact path + SHA-256 + snapshot copy of the required document (or a self-contained excerpt with provenance), not just the author's paraphrase;
- for a critical-scope decision, include its locator, matching scope and initialization boundary in the Standards package;
- the pinned request section and its revision plus the agreed promise × route table, linked from the existing acceptance package; carry over acceptance IDs and evidence references;
- evidence: command/scenario, exit code, PASS/FAIL/BLOCKED/NOT_TESTED/N/A, scope/revision, raw artifact/hash, limitation; an unrun check does not become PASS;
- constraints, non-goals, permissions, resource limits, unresolved decisions, next owner.
- For direct packets, link the current codify result, including an evidenced no-candidate result, or record the missing applicable step and return to [codify](workflow.md#integrating-adr-checks-into-subsequent-tasks) before final approval. Reuse an existing scan and hold unresolved drafts for owner decision before commit.

Do not copy .env/credentials/config secrets, transcripts or complete irrelevant logs. If a source cannot be handed over safely, name the missing evidence and BLOCKED dependent gate. Use explicit paths for external shared documentation; code scope does not expand automatically.

One pair `package ID + assigned reviewer reference` has one handoff in the current record. Repeating an already transferred package is NOOP, not another message or spawn. Unknown delivery requires checking the receipt; confirmed nondelivery may be retried under current authorization in the same handoff. The helper sends nothing and does not manage sessions.


<a id="pending-next-action"></a>

## The next action that must not be lost

After `/clear`, a new startup or resume, a valid pending record is only a reason to briefly show task/checkpoint and ask “Continue?”. Do not execute task/review/send until the user's current response; Stop must not force continuation during this wait. An explicit new user request to continue this exact task may serve as confirmation. After confirmation, applicable authorized steps proceed without another question at every gate; permissions do not expand. Consent from another or previous session does not carry over.

Compaction within an already confirmed active task preserves continuity: restore its specific next action without asking again. If a response was still pending before compaction, continue waiting; do not start a question loop. Unbound without a task stays quiet; schema/bind help is available only on demand. This is scoped workflow UX, not a new security approval rule or permission to start review.

At startup and after compaction/resume, first read the explicit primary task record. Record `review_mode=existing_session` for an already assigned additional session or `review_mode=independent_subagent` if there is no additional session. Restore this choice, writer/reviewer, current authorized contact mechanism and pending action; do not request already known IDs/permission again, create a new external session or duplicate review. An independent subagent has a separate review context; the author's inline self-review is not a substitute. If the runtime does not support the selected mode or permission is missing, record BLOCKED and the unblocking owner, without silent switching or PASS. Choosing the mode does not by itself start review, security or other work.

Keep a short block in that same record (not a new tracker): `task/stage + snapshot/package ID; review_mode; writer; reviewer; contact mechanism + delivery owner + authorization source; action ID + next action + owner; transfer state + evidence pointer; required final verdict + evidence pointer; blocker/next check`. Use an already working contact route/address, not an arbitrary similar name. For independent_subagent the reference stays pending until authorized launch; afterward retain the real reference and reuse the same reviewer. Do not store tokens or credentials.

**Repeat work.** In the next-action block record the failed check, new evidence, whether this is a partial retry or completed fix round, and any owner decision reference. One justified bounded retry of partial work uses no completed round; journal the stall and escalate after two cycles without progress. After one automatic completed round, take any remaining findings to the owner.

After each stage, update the block and perform only the applicable next action already authorized by the current scope. Small/full and local gates determine applicability; do not invoke all skills or the entire pipeline. If the action depends on another executor or permission, record the wait/blocker instead of pretending completion.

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

`sent` requires an actual sending result; `acknowledged` requires the assigned reviewer's response to this exact package. An author-written result file, the words DONE/PASS or a successful hook do not replace an independent verdict. A complete valid reviewer response may both confirm receipt and contain the verdict — no separate ACK ping is needed. For manual transfer, owner confirmation is evidence of send, not reviewer ACK or verdict.

Before send, record intent/attempt for the action ID; afterward, record the actual result in the same record. If a failure occurred between them, delivery is unknown: first check existing correspondence/receipt, without automatic resend. This record prevents blind retries but does not promise exactly-once transport. A retry for a new package ID or after confirmed nondelivery requires current authorization; do not create a new reviewer.

Resume starts with the specific pending action and verification of the relevant snapshot. Unchanged accepted stages are not repeated; a material delta reopens only affected gates under the local contract. Before compaction/ending the current turn, save the current block. WAITING/BLOCKED permits ending a turn with an honest status and next check, but not declaring the task DONE. DONE is possible only after all applicable local gates and the required final verdict on the final snapshot; if review is N/A, a local rationale is required, not a new waiver.

See [checkpoint and reset offer](task-continuation.md#checkpoint-and-reset-offer).

<a id="delivery-state"></a>
## Delivery state and security completion

The single transport contract is `prepared` → `sent` → `acknowledged` → `verdict_received` in the existing pending-action record above. For historical security reports, `PREPARED`, `SENT`, `VERDICT_RECEIVED` are aliases for the corresponding lowercase states; `AWAITING_DELIVERY` is a WAITING reason with a delivery owner/next action, not a separate transport state. Legacy `delivered` means `sent` only with delivery evidence; `responded` means `verdict_received` only with a valid response from the required reviewer to this snapshot. ACK is not acceptance; a full valid verdict may also confirm ACK. This documentation delta does not change runtime schemas/helpers.

DONE is blocked by any unresolved applicable required check or required independent final verdict. Missing runtime proof leaves VERIFICATION_INCOMPLETE; missing verdict leaves REVIEW_PENDING: these are reporting outcomes, not transport states. N/A needs an applicability reason; changing a required requirement needs an explicit owner decision. An aggregate build/fixture/merge does not replace a required row. This is an instruction contract, not automatic CI enforcement. For scoped security work — [proposed adapter](../adapters/security/review.md).

## Reviewer contract

Apply the [owner request](owner-request.md) and [checkpoint](pre-code-checkpoint.md) contract with any critic, including a selected local prompt. Reconcile the requested surfaces and promises with actual entry points and the author’s search evidence. Each applicable pair has a concrete input, observable result and break attempt or existing check ID. Try to break each applicable promise × route pair using its supplied example. An omitted route is a `decision` finding. A broken or unshown promise is also a `decision` finding.

Compare the current table with the agreed table on initial review and after each completed fix batch. A dropped or narrowed pair requires a sourced owner scope change. Record a result for each pair and cite any reused evidence against the current snapshot. Any missing evidence keeps the verdict open.

The reviewer works independently: reads pinned acceptance/contracts, diff and source snapshots, verifies the live root/snapshot before and after review, assesses scope sufficiency and relevant untracked files. The author's summary is navigation only. Read-only by default: no source/config/index changes. A locally authorized review artifact may be written only in the designated evidence location. A need for a test does not authorize reset/seed/install or shared-environment access; first agree the operation, owner, slot and side effects. Distinguish the reviewer's own checks from accepted pinned raw author evidence.

The reviewer reruns the plan's success-criteria commands verbatim. Record any command that cannot run as BLOCKED with the reason. Carry forward an accepted, journaled deviation at delivery.
The author may name the kit check run directory, and the reviewer reruns the checks.

Each finding: `file:line`, specific consequence, evidence/reproduction or verification method, blocking/nonblocking, confidence. Verdict: reviewer reference, package/snapshot ID, checked scope/axes, findings, checks/evidence and limitation. The verdict message names the model and effort that produced it. An absent/empty/incomplete response means **review NOT_TESTED, required gate BLOCKED**. The author does not present self-review as an independent PASS. Helper structural validation does not prove human/agent independence or the truth of its declarations.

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

These eight coverage questions belong in the existing independent review, not
in eight new agents or a second tracker. The five pre-code planning lenses remain
separate. With `code-review`, Standards owns rules/documentation/decision hygiene
and Spec owns acceptance/plan behavior; both may flag evidence crossing that
boundary. Keep their verdicts separate and reuse executed evidence, not duplicate
runs. Local review contracts take precedence; record coverage in their existing
report with evidence or explicit N/A and a reason. An omitted question is not N/A.
Check the [required coder result block](models.md#route-and-fallback-at-launch)
against the current diff and apply the reviewer disposition above to every
base/language/design finding.

| Coverage question | Existing route / required evidence |
|---|---|
| Gate | Applicable checks and actual exit/verdict on the pinned snapshot; unrun required checks remain BLOCKED/NOT_TESTED. |
| Plan adherence | Acceptance, selected design slice, scope and justified deviations; a journaled deviation is not automatically valid or invalid. |
| Rule compliance | Applicable repository rules and contracts, including accepted ADR constraints; cite the rule behind a violation. |
| ADR material | The two decision checks below, with candidates, dispositions and owner where required. |
| Doc integrity | Affected references, contracts and factual ADR text remain accurate after renames/removals; inspect affected existing docs, not only added docs. For changed [anti-pattern references](reference-anti-patterns.md#the-4-field-template), check all four fields, accessibility labels where relevant, and a real reading path in a skill. |
| Prose budget | One authoritative home for durable reasoning; point instead of repeating. Keep process history in the task record, not production documentation. |
| Test value | Changed tests discriminate required behavior, use valid oracles and justified seams, and add coverage rather than redundant assertions. Apply existing behavior-coverage requirements. |
| Lean implementation | Reuse existing seams when appropriate; identify unnecessary duplication or speculative abstraction with concrete impact, not an automatic refactor mandate. Use existing pattern-review applicability. |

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

1. **Existing decisions:** use the list in the pre-code checkpoint to find and inspect
   the relevant accepted ADRs (including applicable superseding decisions). Cite
   paths/status and assess compliance plus factual freshness against the changed
   behavior. If none apply, record N/A with the searched locations and why this
   scope has no relevant decision. Missing/unreadable required decision evidence
   is BLOCKED, not N/A. A green test cannot waive an accepted decision. Separate a
   factual correction from changing the decision or its rejected alternatives;
   route the latter through the local supersession/approval process, not a silent
   historical rewrite.
2. **Decision material:** assess material choices introduced or changed by the
   diff against the repository's ADR threshold. Record candidate and rationale,
   existing ADR coverage, or N/A with a scope-specific reason. Do not create an ADR
   for every edit, recap or TODO. If no threshold exists, propose the
   [four-gate criteria](repo-evidence.md#adr-gates) for owner agreement rather than
   silently imposing them; an unresolved material decision has an owner and is
   not reported as a completed decision gate. In final review, check codification
   drafts against the applicable threshold and existing ADRs for contradictions
   and number collisions. Promote each missed candidate as a finding to draft
   in the fix round.

Put results in the same review/task record: `existing ADRs: paths/status + verdict
or N/A(reason); decision material: candidates/disposition + evidence or N/A(reason);
required follow-up: owner + stage`. The author supplies navigation; the independent
reviewer verifies the sources and disposition. Silence or a generic “ADR checked”
without scope/evidence is incomplete review. This is an instruction contract, not
a claim that a helper or CI automatically detects architectural decisions.

## Integrated acceptance without a second tracker

In the existing primary record, keep each required lens/axis verdict and its scoped
raw evidence identifiable. The completion owner then records whether the composed
slice meets its acceptance and the referenced design constraints, with executed
cross-boundary checks or an explicit NOT_TESTED/BLOCKED limit. A summary is navigation,
not a replacement for the original findings or permission to soften blockers.
Do not turn separate verdicts into a majority vote or count partial PASS as an
end-to-end result. Use the [lifecycle route](feature-lifecycle.md#whole-design-bounded-slices-one-acceptance)
without creating a parallel review ledger. Required unresolved checks block DONE;
optional out-of-scope boundaries remain named exclusions, not fabricated failures.

## Changes after review

Apply the [fix-round promise check](#fix-round) to each completed batch before rebinding the verdict.

PASS applies only to the reviewed snapshot/scope. After fixes, prepare a final delta against the reviewed snapshot; the reviewer determines affected criteria/checks and gives a verdict on the final package ID. Unchanged evidence may be explicitly accepted if inputs have not changed. Do not repeat the entire gate for an irrelevant edit unless the local contract requires it. Do not carry an old PASS over to changed acceptance/diff/untracked files. A base/HEAD change requires provenance verification, not automatically repeating all tests. The reviewer separately confirms expanded/narrowed scope; new relevant files must be included.

## Optional stdlib helper

[review_package.py](../runtime/legacy/review/review_package.py) works on a Git repo with HEAD and UTF-8 text files: at most 100 scope files, 1 MB/file, 8 MB of unique blobs. It runs no repo commands/tests/CLI/MCP; only read-only Git queries. No install, network, dispatch, hooks or permission changes. Symlink paths, secret-like names/content and configurations are rejected; this is defense in depth, not a universal secret scanner. Use canonical paths (on macOS `/private/...` instead of symlink `/tmp` for a fixture).

```sh
python3 "$KIT/runtime/legacy/review/review_package.py" route manifest.json
python3 "$KIT/runtime/legacy/review/review_package.py" capture manifest.json /absolute/existing-evidence/review
python3 "$KIT/runtime/legacy/review/review_package.py" assess /absolute/package-ID --response response.json
python3 "$KIT/runtime/legacy/review/review_package.py" delta /absolute/old-ID /absolute/new-ID
```

The [manifest example](../examples/review/manifest.json) and [response example](../examples/review/response.json) are forms, not ready approvals or PASS. Replace paths/IDs and declarations with actual values. The package contains `package.json` and `objects/<SHA256>`; open the diff blob and source/reference blobs through the manifest. Metadata/package ID and each blob are checked at load; repeating capture on unchanged scope yields the same ID/NOOP. Two collection passes reject observed concurrent edits; they do not lock the writer after capture, so freshness is rechecked before verdict/apply. The snapshot is an explicit file scope, not a full repository audit; ignored/out-of-scope files are not automatically covered. Irrelevant out-of-scope changes do not invalidate it.

`assess` checks integrity, current scope/reference/evidence hashes, route, response identity/coverage and required check declarations. This is a **structural status**, not a review produced by the tool. Empty response, missing evidence, a different reviewer or a stale package are blocked. An unsupported format requires a manual equivalent with the same fields and honest NOT_TESTED, not installing new tools.

Tests: `python3 -B "$KIT/tests/legacy-tests/review/test_review_package.py"`; all Git fixtures are disposable. Live third-party sessions/CLI/environments are not used for simulation.
