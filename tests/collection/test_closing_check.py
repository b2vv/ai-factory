"""Guard the instructions at the point of use, including direct work."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HANDOFF = "ai-factory/review-handoff.md#closing-check"


def section(path, heading):
    text = (ROOT / path).read_text()
    level = len(heading.split()[0])
    body = text.split("\n" + heading + "\n", 1)[1]
    return re.split(rf"^#{{1,{level}}} ", body, maxsplit=1, flags=re.M)[0]


def skill(name):
    return f"skills/{name}/SKILL.md"


ROUTES = {
    "deliver/implement": "Before calling",
    "deliver/implement-spec": "Before step 7",
    "deliver/spec-flow": "Before dispatch",
    "arch/diagnosing-bugs": "Before reporting",
    "step-back-review": "For delivery",
    "plan/ask-factory": "Before declaring",
}


class ClosingCheckTests(unittest.TestCase):
    def require(self, body, *conditions):
        text = " ".join(body.split())
        for condition in conditions:
            with self.subTest(condition=condition):
                self.assertRegex(text, rf"(?<!\w){re.escape(condition)}(?!\w)")

    def test_entry(self):
        entry = section("rules/agent-entry.md", "### 6. Small work leaves a record")
        self.assertEqual(" ".join(entry.split("Below the project")[0].split()), " ".join("""
            For all work, [look up earlier decisions](../ai-factory/task-continuation.md#before-asking) before asking,
            [track item IDs](subagent-orchestration-ledger.md#accepted-items) with even one child and [check delivery](../ai-factory/review-handoff.md#closing-check) before reporting ready. Answer the exact
            question with evidence or say "unknown".
        """.split()))

    def test_lookup(self):
        lookup = section("ai-factory/task-continuation.md", "## Before asking")
        self.assertEqual(" ".join(lookup.split()), " ".join("""
            Before every owner question, including planning, check this task and related tasks for decisions,
            deferred work and questions already asked. Apply and quote a current answer that fits. Never reuse
            earlier permission for an action such as publishing or deleting as an answer. If sources disagree
            or the answer is stale, ask and show both positions with their sources. Name records you cannot
            reach. For tool searches follow [assurance](../rules/assurance.md#explain-the-gap-and-ask-once).
        """.split()))

    def test_returns(self):
        ledger = section("rules/subagent-orchestration-ledger.md", "## Accepted items")
        self.assertEqual(" ".join(ledger.split()), " ".join("""
            For any handoff, even one child, the parent keeps the list of accepted item IDs. Reuse existing
            row IDs. Assign each item to one child or keep it yourself. Reconcile every ID on return,
            separately from the worker’s status. Require done with evidence, not done or not checked with a
            reason, or deferred by the owner with a source. Count a missing ID as not done. Treat any item an
            agent postpones as not done. Report every postponed item in the next message to the owner.
        """.split()))

    def test_closing_check(self):
        body = section("ai-factory/review-handoff.md", "### Closing check")
        self.assertEqual(" ".join(body.split()), " ".join("""
            Check delivery before reporting ready, even for direct fixes. Use one checker per delivered result. Keep the closing
            check inside the final review by a fresh agent when one exists. For a series, keep ticket
            checks and check the composed result once. Skip the closing check for trivial one-step work.
            For any factual or non-code answer, address the exact question with evidence or “unknown”. A
            factual answer alone needs no table or agent. Choose the checker before dispatch. Start the
            check in the first review of the finished work after codify. Use the direct or assigned
            reviewer in a fresh context. Keep any human review. It cannot replace this pass. If the
            reviewer saw the author’s conclusions before the first pass, keep the gate open until the
            project’s route supplies a clean reviewer. The same reviewer may check later fix rounds. Honor
            the selected route and never silently replace an assigned reviewer. With no final review by a
            fresh agent, including when only a human reviewed the work, check for a separate plan,
            children or multiple requirements. The Small checkpoint inside a task record does not count as
            a separate plan. Any one of these calls for one fresh agent. Start it if the project’s rules
            or a recorded owner decision allow it. Otherwise ask once, record the answer and wait for
            permission. Use inspector-review if available. Without it, the fresh agent follows this
            section. Only if no clean agent is available, mark the gate BLOCKED. For other small work,
            fill the rows yourself and say “checked by the author”. If scope grows, choose the route again
            before continuing. **First pass.** Read sources only. Check the source list yourself. Record
            exact quotes of the owner’s words and later corrections with source locations. Read the agreed
            plan, mockup, acceptance criteria, decisions and applicable rules where they exist. Inspect
            the frozen candidate including staged, uncommitted and relevant untracked files. Name what you
            could not open and mark affected rows not checked. Include missing sources in the first rows
            you report. Give each live clause and each agreed acceptance or trial criterion its own row
            with an ID. Record each owner message by location as work, a question with its answer or
            working instructions. Only work adds deliverables. Read the question before a short reply to
            identify what it approved. Plan notes never prove delivery. Distinguish text present from
            behavior demonstrated. A correction replaces only the clause it corrects. Until the rows are
            saved, withhold reports, child conclusions, earlier reviews and author summaries from the
            checker. Stage access within the same package. Keep the first pass free of author conclusions
            even when the task record contains them. Release the full safe packet in the second pass.
            **Siblings.** Trace real callers and agreed routes for each changed rule and each rule the
            answer relies on. For text or rules, find all places that state, link or test the rule. Use
            the list below for behavior, including consumers of changed rules. If behavior changed and
            code-review is installed, see [test ideas](../skills/arch/code-review/references/break-it.md).
            - Follow all entry points that exist in the project (for example, a user interface, call,
            command, job or import). Check every operation on the same data (create, change, remove,
            restore). - Check the other side of each relation, every reader of the same value and each
            supported environment. - Try empty, late, failed, partly done and repeated cases. After
            partial success, what persisted, what did the caller or user learn and what happens on retry?
            For each sibling record the result with evidence, not applicable with a reason, or not
            checked. **Second pass.** After saving the rows, open the child records, coder’s result block
            and reports. Reconcile author searches and compare the evidence with each row. In the existing
            review report mark each item done, not done, deferred by the owner or not checked. Apply the
            [item rules](../rules/subagent-orchestration-ledger.md#accepted-items) to all rows. Keep
            [proof status](../rules/assurance.md) separate. Put everything except done first in the owner
            message. Apply the [final review](#final-review-coverage-and-adr-decisions) duties for
            decisions and documents. **Delivery.** The corrected request, agreed plan, acceptance
            criteria, contracts, decisions, adopted rules and anything the change breaks or newly exposes
            define required work. Return NEEDS CHANGES for any required gap, however old. A documented
            valid boundary is a supported path. So is input that a supported entry point accepts by contract.
            List unrelated faults and inputs without a supported path separately
            for the owner. Neither blocks delivery. Lead with credible unresolved risks of irreversible
            harm to data, safety or security. Ask the owner to decide before releasing the affected part.
            Risk alone proves no bug. Hold only that part. The verdict on the rest stands.
            The request, acceptance criteria, active contract, plan, CI rules and review route
            define required proof. A required item left not checked also lacks required proof. Reuse current shared evidence only where allowed for this revision,
            scope and property. Honor mandatory reruns. If required proof is missing, stale or about the
            wrong property, return NOT VERIFIED. Both verdicts keep the gate BLOCKED. For unavailable
            optional checks report “not checked” and “Not proven” without blocking. In both cases name who
            can run the check and the next step. Follow the [fix round](#fix-round). Recheck every row
            after each completed batch, including the last.
        """.split()))

    def test_inspector(self):
        body = section("skills/inspector-review/SKILL.md", "## Closing without a final review")
        self.assertEqual(" ".join(body.split()), " ".join("""
            Before reporting ready, use the [closing check](../../ai-factory/review-handoff.md#closing-check)
            to decide whether the work needs a fresh agent. If it does, follow its authorization rules and use
            one clean inspector. Run the first pass in [clean context](#clean-run). Save the rows before the
            second pass. Add them to the existing report, even on FIT. Keep the optional integration risk
            handoff below separate.
        """.split()))

    def test_permission_routes(self):
        workflow = (ROOT / "ai-factory/workflow.md").read_text()
        checkpoint = (ROOT / "ai-factory/pre-code-checkpoint.md").read_text()
        self.assertIn(
            ". If the choice is not specified and cannot be unambiguously inferred from the current request, "
            "ask before spawning/sending except under the [closing check](review-handoff.md#closing-check)",
            workflow)
        self.assertIn(
            ". No implicit new reviewer, duplicate session or contact. See the [closing check]"
            "(review-handoff.md#closing-check) for the sole exception to asking before launch.", checkpoint)

    def test_spec(self):
        path = skill("arch/code-review")
        source = section(path, "### 2. Identify the spec source").splitlines()
        packet = section(path, "### 4. Spawn both sub-agents in parallel").splitlines()
        self.assertIn(
            '4. For final review without a spec, use the pinned request and proceed to step 3 of the '
            'process.', source)
        self.assertIn(
            'For final review, send Spec the matrix, evidence summaries and finding brief only after it '
            'saves its rows. Apply this timing to every part of the Spec packet, including step 3a '
            'evidence. Keep the full packet for comparison. If Spec can receive only one message, include '
            'evidence paths up front marked “open only after your rows are saved”.', packet)
        self.assertIn(
            'For final review, Spec runs the [closing '
            'check](../../../ai-factory/review-handoff.md#closing-check) as its first pass before opening '
            'author evidence or other reports. Even without a spec, keep Spec and use the pinned request '
            'for every spec reference and quote. Include the rows even with zero findings.', packet)
        self.assertIn(
            'Only for a standalone diff without a spec, skip the Spec sub-agent and note this in the final '
            'report.', packet)

    def test_portability(self):
        # Limit the scan to closing instructions. Neighbouring skills have their own examples.
        blocks = [
            section("rules/agent-entry.md", "### 6. Small work leaves a record").split("Below the project")[0],
            section("ai-factory/task-continuation.md", "## Before asking"),
            section("rules/subagent-orchestration-ledger.md", "## Accepted items"),
            section("ai-factory/review-handoff.md", "### Closing check"),
            section(skill("inspector-review"), "## Closing without a final review"),
        ]
        for name, start in ROUTES.items():
            for line in (ROOT / skill(name)).read_text().splitlines():
                if start in line and HANDOFF in line:
                    blocks.append(line[line.index(start):].split(").", 1)[0])
        review = (ROOT / skill("arch/code-review")).read_text()
        blocks.extend(line for line in review.splitlines() if line.startswith(
            ("4. For final review", "   For standalone review", "For final review,", "Only for a standalone")))
        specific = re.compile(
            r"(?i)\b(python|java(script)?|typescript|rust|golang|ruby|swift|sql|csharp|"
            r"react|vue|angular|django|rails|spring|express|flask|docker|kubernetes|"
            r"browser|screen|page|button|form|endpoint|database|invoice|order|customer|"
            r"payment|account|shipment|vehicle|device|sensor|firmware|portal|warehouse)s?\b"
            r"|\bC[+#]|\bT[0-9]+\b|[А-Яа-яІіЇїЄє]"
        )
        for block in blocks:
            self.assertNotRegex(block, specific)

    def test_routes(self):
        for name, start in ROUTES.items():
            with self.subTest(name=name):
                lines = (ROOT / skill(name)).read_text().splitlines()
                pointer, = [line for line in lines if start in line and HANDOFF in line]
                self.assertIn("closing check", pointer)
                target = pointer.split("](", 1)[1].split("#", 1)[0]
                self.assertEqual((ROOT / skill(name)).parent.joinpath(target).resolve(),
                                 ROOT / HANDOFF.split("#")[0])
        for name, dispatch in (("deliver/implement", "Once done, call"),
                               ("deliver/implement-spec", "7. Once all tickets")):
            text = (ROOT / skill(name)).read_text()
            self.assertLess(text.index(HANDOFF), text.index(dispatch))
        self.require(section(skill("deliver/spec-flow"), "## 8. verify → delegate `code-review`"), HANDOFF)
        self.require(section(skill("arch/diagnosing-bugs"), "## Phase 6: Cleanup"), HANDOFF)
        self.require(section(skill("step-back-review"), "## When to hand off to inspector-review"), HANDOFF)
        self.require(section(skill("plan/ask-factory"), "## Gates, reviews and shipping")
                     .split("/inspector-review`")[1].splitlines()[0], HANDOFF)
