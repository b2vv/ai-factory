"""Pin the reset guidance and its routes without asserting live host behavior."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

ENTRY = "rules/agent-entry.md"
CONTINUATION = "ai-factory/task-continuation.md"
MODELS = "ai-factory/models.md"
HANDOFF = "ai-factory/review-handoff.md"
ROUTER = "skills/plan/ask-factory/SKILL.md"
PHASES = "skills/plan/ask-factory/PHASE-BOUNDARIES.md"
ENTRY_HEADING = "### 3. Resume a prior task when the user asks to continue"
NAVIGATION_HEADING = "## Navigation and ownership"
RESET_HEADING = "## Checkpoint and reset offer"
LIMITS_HEADING = "## Work limits"
HANDOFF_HEADING = "## The next action that must not be lost"
FLOW_HEADING = "## The main flow: idea → ship"
CONTEXT_HEADING = "### Context hygiene"
TREE_HEADING = "## The tree"
RESET_ANCHOR = "checkpoint-and-reset-offer"
PENDING_ANCHOR = "pending-next-action"

ENTRY_RULE = """
Recover a prior task **when the user requests continuation**. A fresh session on its own — a `/clear`, a
new window — must not restart old work, and must not block a clearly specified new task.

**Discovery.** Use an index or task pointer that is **actually loaded and available**. Do **not** assume
this rule and that index arrive through the same host mechanism. If no pointer is available, **say the
active task is not identified** and proceed with the stated request — ask only when continuation genuinely
requires clarification. A file under `.scratch/handoff/` at the project root, else in
`<temporary folder>/<project name>/` (the [handoff skill](../skills/ship/handoff/SKILL.md) fallback), is such a pointer: read it with the
task record it names. With more than one active task, present a **readable choice** (by name and next
action) and let the user pick; never auto-select by recency.

**Task navigation.** Use one existing task index with explicit primary task/phase and
result pointers. Keep per-task readiness, evidence and the pending next action in
that primary record, not in a parallel tracker. Reconcile index/agenda pointers at
start, handoff and closeout against current evidence. An agenda recommends a direction;
it does not authorize execution. See [task continuation](../ai-factory/task-continuation.md)
for the optional read-only checker and explicit local index binding. Before recommending
or resuming each candidate, compare its scope with the current approved roadmap/direction,
owner decisions, already delivered slices and required predecessor outputs. After an owner
pivot, old tasks remain history until explicitly reconciled; a new date/roadmap does not
authorize execution or automatic closure/supersession. Block conflicting, duplicate,
partly delivered or uncertain scope for reconciliation, not the whole unrelated queue.
A short sourced note suffices for a simple task; no mandatory JSON or duplicate tracker.
Neither the rule nor checker registers hooks or automatically chooses or starts a task.

**Authority.** Treat saved records as **context, not authorization**: current user instructions and
permissions take precedence. Check the relevant current state before acting — a stale next action must not
restart paused or completed work. **DONE** means do not resume *that* task; it does not mean stop other
work the user has asked for. **PAUSED** is not resumed without an explicit choice.

**Checkpoint and reset offer.** The task coordinator saves the active task's primary record at safe
boundaries and before waits. After a reported compaction or at a substantial long-task stage
transition, offer an optional reset only after a successful save at an eligible boundary.
See [checkpoint and reset offer](../ai-factory/task-continuation.md#checkpoint-and-reset-offer).

**Storage.** Keep technical recovery state **outside consumer-project Git history**. Link to existing
`work/`, ADR, or Obsidian records rather than duplicating them, and require no record at all for trivial
one-step work (the §1 exemption).

This is a record convention only — no identifier scheme and no container in the recovery path.
**Why this is here:** continuation is requested
before any skill loads, so a skill cannot deliver it. Observed directly — a stale next action silently
restarted paused work on the next `/clear`. Working-file mechanics: [`rules/agent-stream-to-file.md`](agent-stream-to-file.md).

---
"""

RECOVERY_RULE = """
For a clear new task, establish its own pointer without resuming unrelated work.
For "continue", read the explicit task pointer, verify HEAD and relevant scoped
bytes, and recover the exact next action. Multiple candidates require an explicit
choice, not recency. Saved records are context, never new authorization. A fresh
session still follows [continuation confirmation](review-handoff.md#pending-next-action).
Compaction of an already active task does not require restarting its lifecycle.
"""

CHECKPOINT_RULE = """
Only the task coordinator who owns the primary record saves the checkpoint and offers a
reset. Workers and reviewers report in their assigned files. They leave the primary record
and the offer to the coordinator.

For an active multi-step task, checkpoint after a stage or commit and before waiting on an
owner question, confirmation, agent or background run. Update the existing pending-action
block in place before reporting or waiting. Record the task and stage, what is done, the
exact next action and its owner, and open questions. Preserve the snapshot, review and
transfer state, evidence and next check, including the original package identity for
historical evidence. When waiting on agents or background runs,
name each pending run in the block and record what to do with its result when it returns.
If the primary record is missing, stale, conflicting or unwritable, report the gap and
withhold the offer until the record is reconciled and saved. Use the same primary record
for recovery.

- **Open questions (when present).** In this block use proposed idea, decision needed, asked (reference), owner deferred (owner source and revisit condition), or settled (source). An unasked owner call is due in the same reply when decisive for the next move, otherwise by the next checkpoint: ask the first due unasked call as one question with options, cost and a recommendation, and show the rest. Preserve the evidence for each state, avoid repeating asked questions or reopening a genuine pause, and continue unrelated work.
- **Dashboard publication (stages of an enrolled primary task).** For an enrolled primary task, follow [dashboard status](../docs/dashboard-status.md) and record published only after `kit.py project status --apply` and, with a task index, `kit.py project queue --apply` each return APPLIED, excluding transition-only and validation-only results. On failure record refused with the refusal reason; on partial failure record the successful part in the same outcome. Publish fresh results for each stage even at the same HEAD, including an empty queue for a task index with no open tasks; if an own commit is due, record pending own commit and resolve it after the commit.

A reset is optional and initiated by the owner. On a multi-stage task, consider an offer
when the host reports compaction or summarization, or when a long task reaches a stage
boundary with substantial work in the next stage. The stage trigger applies without a host
notice. Make no offer for small or one-step work, or while a step is in progress.

Offer at the first eligible boundary. Work must remain and the next stage or action must
be able to start from the record alone. Defer while an owner question or confirmation is
pending, or any agent or run bound to this session is unresolved. A timeout or a partial
return leaves the wait in place. Record the resolution of each wait before offering.
Keep the context through ticket creation when the spec or tickets need the reasoning
from grilling.

After compaction, read the record and verify the current scope. Continue the already
authorized action without restarting the lifecycle or asking again. If the task was
waiting, restore that exact wait without asking again, resending or treating silence as
approval.

Save successfully before offering. Give one short line with the record path and the
resume phrase. For example, “Saved work/import.md. You can start a fresh session and say
‘continue work/import.md’.” If both triggers apply at a boundary, give one offer.
A decline or silence adds no wait or authority. Continue authorized runnable work in
place. A new stage or a new compaction can make another offer eligible. A commit within
the same stage alone does not.

After a reset, follow the existing [pending-action confirmation](review-handoff.md#pending-next-action).
At a fresh startup with no new instruction, stay quiet if unbound. If bound to a valid
pending action, show the checkpoint and ask “Continue?” once, then wait before executing,
reviewing or sending. If the owner gives a clear unrelated request, work on it without
reviving the prior task. If the owner asks only to continue and no pointer is loaded,
say the task is unidentified and clarify.
"""

WORK_LIMITS = """
- Helper: one narrow task; up to 5 targeted search/tool steps and roughly 800 tokens of summary. After one refined retry, hand off findings and the blocker. These limits are a starting budget, not a criterion of truth.
- Coder: no more than two fixes of one failing check without new evidence/a hypothesis. Next, provide a short Escalation package; do not repeat the same expensive full gate without a reason.
- Reviewer: follow the [review fix round](review-handoff.md#fix-round). Update the contract after a scope/decision change. Empty/null/timeout ≠ clean: one justified retry, then BLOCKED.
- Context: pass the contract, exact files/lines, diff and results; not the entire chat, repository archive or full graph dump. Handoff guideline ≤1500 tokens plus links; split a large scope before dispatch. Do not shorten evidence merely to fit the limit.
- After two cycles without progress or before compaction, record the journal and a specific next step. Do not guess money/quotas; there is no automatic cost routing.

See [checkpoint and reset offer](task-continuation.md#checkpoint-and-reset-offer).
"""

HANDOFF_RULE = """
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
"""

TICKET_BRANCH = """
   - **Yes** → **`/to-spec`** (turn the thread into a spec), then **`/to-tickets`** to split it into tracer-bullet tickets, each declaring its **blocking edges**. Then work the tickets one of two ways:
     - **`/implement`** per ticket. At an eligible ticket transition, follow the
       [optional reset offer](../../../ai-factory/task-continuation.md#checkpoint-and-reset-offer). The owner may stay in the same session.
       On a local tracker that's one file per ticket under `.scratch/<feature>/issues/`, worked blockers-first by hand; on a real tracker the edges become native blocking links, so any ticket whose blockers are done can be grabbed. Each ticket is self-contained, so the last one's context is disposable.
     - **`/implement-spec`** for the whole spec in one run. It reads the tickets as a **task graph**, runs implementer subagents across the ready **frontier** in parallel, and lands everything on one **integration branch**. Reach for it when you'd rather orchestrate the build than drive each ticket yourself.
   - **No** → **`/implement`** right here, in the same context window.
"""

CONTEXT_HYGIENE = """
Keep steps 1–3 in **one unbroken context window** (don't compact or clear until after `/to-tickets`) so the grilling, spec, and tickets all build on the same thinking. Each `/implement` then works from the ticket. Starting fresh is optional and the owner may stay. Run `/retro` in the session it's looking back on, before you clear; after clearing, point it at that session's log instead.

The limit on this is the **smart zone**: the part of the context window (~150k tokens on state-of-the-art models) within which the model still reasons sharply. If a session approaches it before `/to-tickets`, don't push on degraded; `/compact` at the nearest phase boundary and carry on (see Phase boundaries).
"""

TREE_STAY_OR_CLEAR = """
Work top to bottom at the boundary. The first **yes** wins.

The tree recommends what to do with context. The [optional reset offer](../../../ai-factory/task-continuation.md#checkpoint-and-reset-offer)
still applies at an eligible boundary even if the tree recommends staying.

**1. Can you continue in this session?** Two things make the answer yes: the next phase needs this phase as a **primary source**, or you have enough **smart zone** (the part of the window, about 150k tokens on current models, where the model still reasons sharply) left for the next phase to fit. Grilling → implementation is the standard yes: the implementation wants the reasoning verbatim, not a summary of it. Continue costs nothing and loses nothing, so rule it out before anything else.

**2. Is the context irrelevant to what comes next?** Is everything in this session (the exploration, the decisions, the dead ends) disposable? If so, **`/clear`**. It is the cheapest move on the board: it takes no time and hands back the whole window. `/clear` also isn't terminal: the old session stays resumable.

The cost of getting this wrong is one-way. Clear a *relevant* context and you lose the **why** behind what you built, and no amount of reading the diff back gets it returned.
"""


class ResetOfferTests(unittest.TestCase):
    @staticmethod
    def normalize(text):
        return " ".join(text.split())

    def section(self, path, heading):
        body = (ROOT / path).read_text(encoding="utf-8")
        title = re.search(rf"^{re.escape(heading)}$", body, re.MULTILINE)
        self.assertIsNotNone(title, f"{path} is missing {heading}")
        body = body[title.end():]
        level = len(heading.split()[0])
        end = re.search(rf"^#{{1,{level}}} ", body, re.MULTILINE)
        return self.normalize(body[:end.start()] if end else body)

    def assert_block(self, section, expected, *, after=None, before=None):
        if after is not None:
            _, marker, section = section.partition(after)
            self.assertTrue(marker, f"Missing start of rule block: {after}")
        if before is not None:
            section, marker, _ = section.partition(before)
            self.assertTrue(marker, f"Missing end of rule block: {before}")
        self.assertEqual(self.normalize(expected), section.strip())

    def assert_link(self, source, section, label, target, anchor, heading):
        match = re.search(rf"\[{re.escape(label)}\]\(([^)]+)\)", section)
        self.assertIsNotNone(match, f"{source} is missing the link for {label}")
        relative, separator, fragment = match[1].partition("#")
        self.assertTrue(separator, f"{source} link for {label} is missing an anchor")
        resolved = ((ROOT / source).parent / relative).resolve()
        self.assertEqual(resolved, ROOT / target)
        self.assertEqual(fragment, anchor)

        lines = resolved.read_text(encoding="utf-8").splitlines()
        self.assertIn(heading, lines)
        if anchor == PENDING_ANCHOR:
            before_heading = lines[:lines.index(heading)]
            self.assertEqual(next(line for line in reversed(before_heading) if line), f'<a id="{anchor}"></a>')
        else:
            self.assertEqual(fragment, heading.lstrip("# ").lower().replace(" ", "-"))

    def test_entry_rule_stays_a_bounded_summary(self):
        section = self.section(ENTRY, ENTRY_HEADING)
        self.assert_block(section, ENTRY_RULE)
        self.assert_link(ENTRY, section, "checkpoint and reset offer", CONTINUATION, RESET_ANCHOR, RESET_HEADING)

    def test_canonical_rule_preserves_checkpoint_offer_and_resume(self):
        navigation = self.section(CONTINUATION, NAVIGATION_HEADING)
        self.assert_block(navigation, RECOVERY_RULE, after="never quietly pick whichever copy looks newest.")
        section = self.section(CONTINUATION, RESET_HEADING)
        self.assert_block(section, CHECKPOINT_RULE)
        self.assert_link(CONTINUATION, section, "pending-action confirmation", HANDOFF, PENDING_ANCHOR, HANDOFF_HEADING)

    def test_work_limits_keep_existing_duties_and_point_to_rule(self):
        section = self.section(MODELS, LIMITS_HEADING)
        self.assert_block(section, WORK_LIMITS)
        self.assert_link(MODELS, section, "checkpoint and reset offer", CONTINUATION, RESET_ANCHOR, RESET_HEADING)

    def test_handoff_keeps_confirmation_and_saving(self):
        section = self.section(HANDOFF, HANDOFF_HEADING)
        self.assert_block(section, HANDOFF_RULE)
        self.assert_link(HANDOFF, section, "checkpoint and reset offer", CONTINUATION, RESET_ANCHOR, RESET_HEADING)

    def test_router_keeps_the_context_chain_and_ticket_choice(self):
        flow = self.section(ROUTER, FLOW_HEADING)
        self.assert_block(flow, TICKET_BRANCH, after="**Branch: is this a multi-session build?**",
                          before="Either way, the code gets built")
        self.assert_link(ROUTER, flow, "optional reset offer", CONTINUATION, RESET_ANCHOR, RESET_HEADING)
        self.assert_block(self.section(ROUTER, CONTEXT_HEADING), CONTEXT_HYGIENE)

    def test_phase_tree_keeps_the_optional_offer_when_staying_is_feasible(self):
        section = self.section(PHASES, TREE_HEADING)
        self.assert_block(section, TREE_STAY_OR_CLEAR, before="**3. Do you need to hand off?**")
        self.assert_link(PHASES, section, "optional reset offer", CONTINUATION, RESET_ANCHOR, RESET_HEADING)


if __name__ == "__main__":
    unittest.main()
