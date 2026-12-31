---
title: "Work routes, context handoff and checks"
reviewed: 2026-10-16
---

[Entry point](../docs/legacy/ai-factory-plan-entry.md) · [Routes](workflow.md#routing) · [Repository practices](repo-evidence.md#repo-evidence)

Use this map to choose a workflow and check the rules before each stage.

Key words: task branch, READY, independent review, ADR, UI, QA, handoff, archive.

<a id="task-branches"></a>

## Task branch in the main repository

Use a separate task branch in the main repository. Any other route, including a worktree, clone or detached checkout, requires explicit user instruction. This overrides historical examples and skill isolation defaults. Keep local acceptance, architecture and required gates.

In the current task/plan, record the main repository root, task branch and base, current HEAD/index/dirty scope, one active writer and the ownership handoff procedure. Only one writer works in a shared working directory at a time; independent read-only research is allowed against a stable snapshot. Before changing branches, check ownership and tree state. Do not switch branches when dirty/staged/untracked WIP belongs to someone else or its ownership is unknown. Do not use stash/reset/clean/commit to clear the tree without separate permission. On conflict, stop dependent actions and agree on the order and boundaries of work; do not silently move to a worktree or clone. Do not interrupt another session's processes.

When the owner allows several sessions to write in one checkout, each session owns its files and commits only through `tools/shared_commit.py`. All sessions in one checkout work on the same branch, and none switches branches. Each committing session takes the lock, rebuilds its own release rows from current HEAD, and commits only its own paths through the private index and the branch compare-and-swap. After a push, the pushing session runs the single kit update and publishes dashboard status when the project uses them. It then releases the lock and tells the other sessions the commit SHA. Single-session work follows the rule above.

Runtime/test isolation is a separate contract: agreed ports, service/project identity, data volumes and a heavy-gate slot. It does not imply a Git worktree or permit a destructive reset/seed of shared data. Handoff transfers current branch ownership and snapshot; after a writer/branch change, verify only affected evidence. This rule does not itself initiate a branch, commit, push, deploy or tools.

<a id="routing"></a>

# Work routes, context handoff and checks

Follow current repository instructions and the user's request. Configured projects need no repeat bootstrap. The [feature lifecycle](feature-lifecycle.md) maps the local process to skills, roles and gates. Neither document executes work.

## Entering a project

For existing workflows read AGENTS.md/CLAUDE.md, local work/README, task contract and relevant skills. Use them. Add global lenses only for a specific gap, without a second pipeline. Do not replace existing local stages with global spec-flow. For unknown or partial setup run repo-bootstrap in check mode against local contracts and stack. Show a table of present / partial / absent / N/A / not verified with evidence and minimal proposed diff. Obtain user agreement before configuration changes.

Bound small obvious changes to the applicable local rules, checks and scope. Require a new work-folder, ADR or full fan-out only for a local requirement or risk. For substantial, risky or cross-module changes use the local process; only if it is absent, propose research → plan/acceptance → critique/defense → implementation → review → report. Agree on scope, owners and criteria first. Check post-deploy only when applicable and requested.

## Startup: who performs critique, review and checks

At startup and each meaningful stage change apply the [record and dashboard rules](#handoff).

Before work, record in the current primary record and show the user: purpose → **new subagent / existing separate session / UNDETERMINED**, owner, exact session/agent reference if known, rationale for the current choice, who delivers the package, and coordination of shared-resource checks. An explicit instruction takes precedence. If the choice is not specified and cannot be unambiguously inferred from the current request, ask before spawning/sending except under the [closing check](review-handoff.md#closing-check); independent safe inventory/planning is allowed. Do not create a duplicate reviewer or contact another session without authorization. An existing session ≠ a completed review. Label authorial checks separately.

The package and verdict follow [review handoff](review-handoff.md): task/session IDs, root/base/HEAD, scoped dirty/untracked hashes and diff, pinned acceptance/contracts, raw evidence/commands/exits, constraints. The reviewer is read-only and verifies sources independently; tests with shared side effects require coordination. Findings: file:line + impact + verification. PASS is bound to a snapshot; after changes, perform a proportional final-delta review. Missing response/evidence → NOT_TESTED/BLOCKED. Small keeps one primary record, without a second tracker.

When writing a finding in English, use the [plain-English reference](../skills/utils/writing-for-agents/PLAIN-ENGLISH.md) when available to state what you observed, separate the inferred impact and keep the evidence locator.

- Before independent review, identify available tools and delegation rules. If there is no independent executor, mark the gate BLOCKED; the author's self-check does not replace it.
- Count checks launched and results received. A failure or empty response is not “clean”.

### Model roles and CRG

For the current manual route, use the [model roles](models.md) (`orchestrator`, `author`, `reviewer`, `coder`, `helper`, `mechanical`). Assign one role per necessary step, confirm the binding, bound retries and give each reviewer an independent context. This is not an automatic router or permission for new paid access; local gates remain in effect.
Use the [launch instructions](models.md#route-and-fallback-at-launch) for every coder brief and its result block.

CRG provides context candidates, not a verdict. Before trusting the graph, check [root/branch/revision, hashes and coverage](crg.md), including untracked files; after unsuccessful bounded recovery, work through files and deterministic checks. Build/test/browser QA is not replaced by a graph score or a model's opinion.

<a id="skill-map"></a>

## Skill and ADR map

Before invocation, check discovery and availability. If local and global skills share a name, identify the exact selected path; do not rely on accidental collision resolution. Harness commands, Agent, Workflow, MCP and specific models may be unavailable.

First read the relevant current sources; questions to the owner resolve unknown decisions,
rather than replace available technical research. Record the selected exact path, rationale, sources,
expected artifact and gate in the existing task record. Reading a file is not native invocation.

Read the [skill routes](reference/workflow/skills.md) before selecting a skill or interpreting host metadata. Verify Claude metadata semantics before reuse elsewhere. Use `grill-me` and `grill-with-docs` only by explicit selection under their contracts. File presence cannot establish discovery.

Base interviews on bounded research. Record sources and open questions. Confirm decisions and shared understanding before dependent actions. For new terms or domain-model changes update the glossary for resolved terms and apply the chosen ADR contract without repeating the interview. For structural impact, assess boundaries, alternatives and evidence. Patterns stay optional. Justify N/A for unnecessary interviews or architecture checks on small changes. Retain unchanged verdicts within scope on resume.

Without suitable local process for substantial implementation, agree on plan and criteria and require an independent GATE 2 verdict on critique, defense and constitution. Product decisions belong to the user. Local review may be human. Verify code and links for stale ADR facts under local supersession rules. Distinguish corrections from decision changes before creating an ADR.

Update briefings with base, dirty state and sources while preserving contracts. Limit frameworks to the actual stack. Record language paths, applicability and versions in the existing task record. Preserve TDD/review and the TS reference's historical Pocock boundary. Native activation remains NOT_TESTED. Add scenarios, verdict, evidence and limitations to the existing report. Include build identity and key scenarios for requested post-deploy checks.

## Before code: explicit task readiness

Use the [pre-code checkpoint](pre-code-checkpoint.md) in the existing task/plan: scope/acceptance, proportional grilling and decisions, dependencies, scoped fresh impact or explicit file fallback, required independent planning gate, and READY/BLOCKED. Batch approval is not blanket READY. Small stays short; resume revalidates only the affected scope. Existing stronger local contracts remain. This is a protocol requirement, not automatic agent/CI enforcement.

### Qualitative readiness: mandatory criteria and evidence

Owner-approved AF-13 policy (2026-10-22): an unresolved mandatory criterion blocks the dependent step or completion of the relevant scope regardless of percentage. Explain N/A separately. Avoid arbitrary thresholds and leave independent tasks unblocked. Before reporting counts, read the [readiness examples](reference/workflow/readiness.md).

In the current checkpoint, record for each criterion: ID, requirements or architecture,
mandatory/applicability with rationale, expected condition, evidence path/hash/date/scope,
PASS/FAIL/NOT_RUN/N/A and an explicit blocker. Criteria come from applicable contracts and
acceptance; do not invent them to produce a favorable result. Facts and owner decisions are separate;
architecture obligations are assessed only where applicable. N/A does not waive a mandatory
requirement without justified non-applicability under its contract. A stale or unrelated hash
means NOT_RUN for the current bytes, not PASS. An absent measurement is NOT_RUN, not 0%.

Informational ratio: evidenced PASS / all explicitly listed applicable criteria, including
FAIL and NOT_RUN. Report N/A separately with an explanation. With a zero denominator, show N/A, not 100%.
Even all PASS does not replace required independent review or another local gate.

<a id="source-of-truth"></a>

## Sources of truth

Acceptance and accepted contracts/ADRs govern behavior. Code and scripts show actual behavior and commands. Analyze why code and accepted ADRs disagree. Code can refute descriptions but cannot excuse bugs or cancel acceptance. A request to fix a bug under an unambiguous accepted contract permits restoring the rule without another approval. Record conflicts, both sources and impact. For unclear or conflicting rules or proposed contract changes, block dependent work until the contract owner decides within scope. Continue independent authorized work. Respect user scope and runtime permissions.

Store original ADRs in the project's designated repository directory. For ADRs, Obsidian holds links and an overview, never a second editable original. Show conflicts and duplicates to the owner before migration. Link work, tasks and specs to permanent ADRs. Keep ADRs independent of disposable records. Respect local bans on links to procedural work/design records.

Repository instructions and the selected SKILL.md govern. Shared and cheat sheets provide context. Keep capability state, queue and past measurements in the consuming project.

<a id="handoff"></a>

## Minimal context handoff

[One task index and explicit continuation](task-continuation.md) connects the existing
index to the primary task/phase record. Reconcile pointers at start, handoff and
closeout. Agenda prioritization, per-task READY, delivery state and final verdict
remain distinct; no new tracker or automatic task executor is introduced.

When writing an English task record or handoff brief, use the [plain-English reference](../skills/utils/writing-for-agents/PLAIN-ENGLISH.md) when available to make the next action, executor and conditions explicit.

When the owner enables the local dashboard, include the
[shared publication step](../runtime/checkpoint/dashboard-status.md) after
reconciling the selected primary record and its pointer at start, each meaningful
stage change, handoff and closeout. This projects the transition separately from gate evidence;
it does not replace the primary record, establish a gate result or authorize
another action. Leave unbound projects unchanged.

Before handoff or session completion, read the [handoff fields](reference/workflow/handoff.md) and update the existing plan, journal or ledger. No extra file is required. The recipient first reads the records and verifies tree currency without repeating all reconnaissance. Give reviewers the contract and evidence without author chat. Keep raw findings available. Parallel executors need separate journals and write boundaries. After failure read the journal first. Silence cannot establish success. Update changed scope or decisions through the contract owner. Repeat affected checks after code changes following PASS.

### Compare the candidate with its base

Run the base comparison before the applicable QA handoff and again at landing, including direct
commits to the default branch where local rules allow them. For QA after merge, name the recorded
landed revision as the candidate and identify the applicable target. For a pending direct commit,
use its parent for the ancestry comparison and bind test evidence separately to the staged bytes.

Resolve the project's intended integration target ref and the candidate revision to local commit
IDs. Use HEAD only when it identifies the revision being compared. Run `git rev-list --left-right
--count <target-oid>...<candidate-oid>` on those IDs. Read the counts as target-only and
candidate-only commits, in that order. Report zero on both sides as equal, candidate-only commits as
ahead, target-only commits as behind, and commits on both sides as diverged. Report an unknown
comparison with the reason when the target is missing, history is shallow or unrelated, or a Git
command fails.

Record the target ref, its source and when it was last updated, the resolved candidate, and the
comparison against that local snapshot in the existing task record. Remote currency remains unknown
offline even when the local comparison succeeds. Use local Git only for this read-only check. Report
the result to the landing owner and follow the project's landing rules. Fetching or updating the
branch takes separate authorization and happens outside this check. After an authorized update,
repeat the comparison, required tests and any affected evidence checks.
At both comparisons apply the [QA and landing row](review-handoff.md#pending-next-action).

<a id="ui"></a>

## UI: readiness criteria

[design-pass](../skills/design-pass/SKILL.md): project rules and local design skill → tokens/components/themes/scenarios → reference if needed → plan → implementation → browser → fixes → rechecking. A particular project's stack, palette, fonts and constraints do not become global.

Check hierarchy, responsiveness, applicable states, keyboard/focus/contrast, reduced motion, zoom, and the main flow with error recovery. Supporting lenses: [frontend-design](../skills/ship/frontend-design/SKILL.md), [anti-slop-design](../skills/anti-slop-design/SKILL.md), [ux-review](../skills/ux-review/SKILL.md), [interface-review](../skills/interface-review/SKILL.md).

Report build, static analysis and tests separately from inspecting rendering and interaction. For each check: PASS / FAIL / BLOCKED / N/A, method and evidence; N/A needs a reason. A screenshot that was created but not inspected does not prove visual quality. Rechecking is required after a fix. An unfulfilled key gate means “implemented, verification incomplete”, not unconditional “done”.

## Integrating ADR checks into subsequent tasks

This is the agreed direction; local protocols take precedence. Integrating it into a specific repository (E1.4/E1.5, E2/E3) is separate work after its audit. No new global skill implements this process.

1. Before bootstrap or implementation, locate workflow, plan/review/commit owner, ADR directory, supersession rule and archive. For partial setup show gaps and agree on minimal additions first. Keep one protocol.
2. During research and planning, record constraints, consumers, alternatives, rationale and verification for decision candidates. Use the local ADR threshold; if there is none, propose [four-gate criteria](repo-evidence.md#adr-gates) for approval. Do not create an ADR for every ticket.

3. Before implementation, verify that design/plan has the required local approval or an explicitly recorded override, and that completion criteria are testable. The worker receives a self-contained contract; the journal preserves questions and deviations. The local process determines who approves deviations. Before coding, the worker reads the contract cold and sorts what it leaves open: questions only the contract's owner can answer go back as one batch, and work that depends on them waits; a contract that contradicts itself stops the work as a planning defect, not something the worker patches; small choices the worker makes itself and records in the journal.
4. During implementation, update facts in affected docs/ADRs alongside code. Classify a new decision, a factual correction and deferred work separately. Record in the journal every decision the code makes that the accepted contract did not ask for, including those below the ADR threshold. In final review, the reviewer checks that list against the diff. After merge, check incoming ADRs for contradictions and number collisions; the local rule determines re-review scope.

5. Follow **implementation → codify → final review → owner decision → commit**. When closing a feature, [prepare and check its archive](#close-a-feature-and-archive-its-task-records) between codify and final review. To codify, walk the decision journal and diff, and record each candidate as `ADR draft <path>` or `rejected: <reason>`. The agent drafts unless local rules assign drafting elsewhere. Write each draft in the mapped ADR directory beside the uncommitted change, in the local style with `Status: Proposed`. Assign numbers sequentially within the run, counting existing `Proposed` files. If the `adr` role is unmapped, put the draft in the task record and ask the owner to map it. If the local ADR format has no proposed status, keep the draft in the task record until the owner accepts it. Work, specs and tasks may link to a permanent ADR. A permanent ADR must stand on its own.

   The independent reviewer checks code, gates, documentation integrity and the drafts together. A missed candidate promoted in final review becomes a finding to draft in the [fix round](review-handoff.md#fix-round). When reviewing changed sentences in English documentation, use the [plain-English reference](../skills/utils/writing-for-agents/PLAIN-ENGLISH.md) when available to compare obligations and claim support with the decision and flag altered obligations or unsupported claims.

   After approval and before commit, use the existing checks record when a behavior can only be
   demonstrated in a live or staging environment. Record the authorized environment, candidate
   identity including relevant dirty bytes, action, expected and observed results, and where to find
   the evidence. Mark only the scope covered by a successful run on the matching candidate as
   “verified live”. Failed, missing, unauthorized or stale evidence leaves the outcome “implemented,
   verification incomplete” and the applicable gate in force. Recheck affected behavior when the
   candidate changes after the run. Deployment authorization and applicable human QA still follow
   the project's rules.

6. After final review, the owner accepts, tightens or rejects each draft. Set an accepted ADR to `Accepted` with the date, record the owner's words in the task record, and commit the ADR with the code. Revise a draft the owner wants tightened and obtain a decision on the revision. If the owner rejects a draft, remove it, record the reason, and return the affected change to rework. A `Proposed` draft is a candidate. Hold the commit and task closure until the owner has decided every draft in the run. Save `awaiting owner ADR decision: <paths>` as the task record's pending next action for resume, using the task-record location for drafts held there. An owner-absent run holds the commit, keeps drafts uncommitted, continues independent work and reports what it held.

   Before completion, check that every candidate has a disposition, rejected alternatives and consequences are clear, decisions are unique, numbers and links are correct, and contradictions with code are resolved. Gate evidence names the command and revision/tree state, and blocked items keep their status. Note in the task record anything that was hard to find during the work. A note that points at a missing or misleading doc becomes a doc fix in this change or a recorded deferred item. UI still requires browser-check evidence under the [UI criteria](#ui). If the local contract assigns this to a human, the agent prepares a handoff and leaves the result unverified until evidence arrives. Archive/landing follows only the specific project's rules and request.

### Close a feature and archive its task records

1. Close per feature folder once all its tickets are closed. Codify lasting decisions into maintained ADRs, specs, glossaries or rules. Use the project's mapped `archive` role for tracked close records. If it is unmapped, ask the owner and move nothing. This kit's own task records follow its private, gitignored `local/` convention.

2. Read the [archive procedure](reference/workflow/archive.md) before preparing an entry, verifying publication or pruning. Copy the journal, plan and review. Keep scratch originals until publication is verified. Open closed journals only on demand.
3. Repair relative, scratch and inbound links. Stage the entry and repairs. Run the staged check with all three records and any old path. Verify fragments manually.

4. After the last edit, check every staged archive byte for privacy including examples and attachments. Keep the receipt with the task record outside the entry and cleanup folder. Record full reviewed blob IDs and disposition without matched values. Obtain final review and owner decision before commit. Restage edits and repeat affected checks and privacy review. Before publication confirm the commit contains exactly the reviewed blobs.

5. Run the project's tests before merging into main, as required by the project's local agent rules or a pre-merge hook. Merge only when the tests pass. At landing follow the [base comparison](#compare-the-candidate-with-its-base). Write the archive entry in a follow-up commit on top of main containing the tested code. If the outcome README names the landed SHA, copy it from Git on the default branch immediately at landing or from the merged pull request. Never type it or substitute the tip at close.

   After authorized publication verify the observed default tip of the agreed publishing remote by separate fetch or fresh clone. Require the published check to pass against the complete archive inventory and every reviewed blob ID in the receipt. Only then delete `.scratch/<feature>/` and its disposable contents. Cached-only results, failures, mismatches or uncertain publication keep closure pending and scratch available for retry.

Keep one directory per entry. Propose only its top-level journal, plan and review at least six calendar months after the top-level README's sole `Closed:` date. Unknown dates exclude the entry. Require owner approval of exact paths, sizes, blob IDs and recovery SHA before separate removal commit. Re-propose if list or snapshot changes. Preserve outcome, decisions and verified recovery locators.

## Session handoff

A new session continues from the [task record](task-continuation.md). On request the [handoff skill](../skills/ship/handoff/SKILL.md) writes one file per work under `.scratch/handoff/`, which Git ignores. The new session reads it after checking root/branch/HEAD/dirty metadata. Handoff is context, not permission. Do not replay side effects or resume the old large transcript. There is no automatic CLI launch; starting a new session belongs to the user.

## Targeted constraint lens

Use [selective constraints and evaluation](constraint-adoption.md) for suspected quality-floor weakening, task-boundary/resume evidence and final snapshot drift. Reuse the existing primary record and reviewer; live behavior remains NOT_RUN until explicitly authorized trials.
