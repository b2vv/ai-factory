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
    "deliver/implement": "Before calling code-review, assign the [closing check](../../../ai-factory/review-handoff.md#closing-check) to Spec.",
    "deliver/implement-spec": "Before step 7, assign the [closing check](../../../ai-factory/review-handoff.md#closing-check) to Spec.",
    "deliver/spec-flow": "Before dispatch, assign Spec the [closing check](../../../ai-factory/review-handoff.md#closing-check).",
    "arch/diagnosing-bugs": "Before reporting the fix, follow the [closing check](../../../ai-factory/review-handoff.md#closing-check).",
    "step-back-review": "For delivery, follow the [closing check](../../ai-factory/review-handoff.md#closing-check).",
    "plan/ask-factory": "Before reporting ready, follow the [closing check](../../../ai-factory/review-handoff.md#closing-check).",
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
        heading = "### Closing check"
        body = section("ai-factory/review-handoff.md", heading)
        self.assertLessEqual(len(heading.split()) + len(body.split()), 170)
        self.assertEqual(" ".join(body.split()), " ".join("""
            Before reporting work ready, check it once, inside the final review. Skip one-step work.
            1. Give a fresh checker the owner's exact words, plan, decisions and result. Hold back the author's reports until it lists every requested item.
            2. Mark each item done with evidence, not done, owner-deferred or not checked. Re-mark affected items after fixes. Anything an agent postponed is not done.
            3. Check other entry points and actions the changed rule covers. After partial success, check what remains and what the user learns.
            4. A required item not done or not checked holds delivery. List unrelated faults and unsupported inputs separately. The owner decides on credible risks of irreversible harm.
            5. Start the owner message with everything not done.
            Without a fresh final review, a separate plan, children or several requirements need one fresh agent, if project rules or the owner allow. Otherwise ask once. Check smaller work yourself and say so.
        """.split()))

    def test_inspector(self):
        body = section("skills/inspector-review/SKILL.md", "## Closing without a final review")
        self.assertEqual(" ".join(body.split()), " ".join("""
            Before reporting ready, use the [closing check](../../ai-factory/review-handoff.md#closing-check)
            to decide whether to run a fresh inspector. Keep the optional handoff separate.
        """.split()))

    def test_permission_routes(self):
        workflow = (ROOT / "ai-factory/workflow.md").read_text()
        checkpoint = (ROOT / "ai-factory/pre-code-checkpoint.md").read_text()
        self.assertIn(
            ". If the request leaves the choice unclear, "
            "ask before spawning/sending; for a closing checker follow the [closing check]"
            "(review-handoff.md#closing-check). Independent safe inventory/planning is allowed.",
            workflow)
        self.assertIn(
            ". No implicit new reviewer, duplicate session or contact. See the [closing check]"
            "(review-handoff.md#closing-check) before launching a checker.", checkpoint)

    def test_spec(self):
        path = skill("arch/code-review")
        source = section(path, "### 2. Identify the spec source").splitlines()
        packet = section(path, "### 4. Spawn both sub-agents in parallel").splitlines()
        self.require(" ".join(packet), "the step 3a reference and evidence")
        self.assertIn(
            '4. For final review without a spec, use the pinned request and proceed to step 3 of the '
            'process.', source)
        self.assertIn(
            'For final review, give Spec author evidence only after it lists every requested item. '
            'For a single message, mark evidence paths “open only after your rows are saved”.', packet)
        self.assertIn(
            'For final review, Spec runs the [closing check](../../../ai-factory/review-handoff.md#closing-check). '
            'Without a spec, use the pinned request for every spec reference and quote.', packet)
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
        for name, sentence in ROUTES.items():
            for line in (ROOT / skill(name)).read_text().splitlines():
                if sentence in line:
                    blocks.append(sentence)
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
        for name, sentence in ROUTES.items():
            with self.subTest(name=name):
                lines = (ROOT / skill(name)).read_text().splitlines()
                pointer, = [line for line in lines if HANDOFF in line]
                if name == "plan/ask-factory":
                    pointer = pointer.split("/inspector-review`**. ", 1)[1].split(". ", 1)[0] + "."
                self.assertEqual(pointer, sentence)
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
