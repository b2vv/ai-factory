"""Guard the instructions at the point of use, including direct work."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HANDOFF = "ai-factory/review-handoff.md#reviewer-contract"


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
        self.require(entry.split("Below the project")[0],
                     "before asking", "task-continuation.md#before-asking",
                     "even one child", "subagent-orchestration-ledger.md#accepted-items",
                     "before reporting", HANDOFF)

    def test_lookup(self):
        lookup = section("ai-factory/task-continuation.md", "## Before asking")
        self.require(lookup, "every owner question", "including planning", "related tasks",
                     "decisions", "deferred work", "questions already asked",
                     "Apply and quote", "current answer that fits",
                     "sources disagree", "answer is stale", "ask and show both",
                     "records you cannot reach", "assurance.md#explain-the-gap-and-ask-once")

    def test_returns(self):
        ledger = section("rules/subagent-orchestration-ledger.md", "## Accepted items")
        self.require(ledger, "even one child", "parent keeps", "accepted item IDs",
                     "existing row IDs", "one child or keep it", "every ID",
                     "done with evidence", "not done or not checked with a reason",
                     "deferred by the owner with a source", "missing ID as not done",
                     "agent postpones as not done", "every postponed item", "next message to the owner")

    def test_selection(self):
        route = section("ai-factory/review-handoff.md", "### Closing check")
        self.require(route.split("**First pass.**")[0], "before reporting ready", "direct fix", "one checker per delivered result",
                     "composed result", "keep ticket checks", "inside the final review", "trivial one-step work",
                     "exact question", "evidence or “unknown”", "no table or agent",
                     "first review of the finished work", "after codify", "direct or assigned", "fresh context",
                     "human review", "cannot replace", "seen the author", "gate open",
                     "project’s route", "never silently replace",
                     "With no final review", "Any one of these calls", "a plan, children or multiple requirements",
                     "one fresh agent", "inspector-review", "Owner approval", "standing permission",
                     "project allows subagents", "Otherwise ask once", "wait for permission", "unavailable", "mark the gate BLOCKED",
                     "checked by the author", "choose the route again")

    def test_passes(self):
        body = section("ai-factory/review-handoff.md", "### Closing check")
        first, second = body.split("**Second pass.**")
        self.require(first.split("**First pass.**")[1].split("**Siblings.**")[0], "sources only", "exact quotes",
                     "later corrections", "source locations", "plan", "mockup", "acceptance",
                     "decisions", "frozen candidate", "staged", "uncommitted", "relevant untracked files", "Check the source list",
                     "could not open", "missing sources in the first rows", "each live clause", "only the clause it corrects",
                     "withhold reports", "child conclusions", "earlier reviews", "author summaries", "same package", "author conclusions")
        self.require(second, "After saving the rows", "child records", "coder’s result block",
                     "compare", "existing review report", "done, not done, deferred by the owner or not checked",
                     "everything except done first", "outside scope separately", "do not block",
                     "NEEDS CHANGES", "NOT VERIFIED", "optional proof", "Not proven",
                     "fix round", "each completed batch", "including the last", "gate BLOCKED", "without code", "addresses the exact question", "predates the change")

    def test_siblings(self):
        body = section("ai-factory/review-handoff.md", "### Closing check")
        siblings = body.split("**Siblings.**")[1].split("**Second pass.**")[0]
        self.require(siblings, "real callers", "agreed routes", "each changed rule",
                     "rule the answer relies on", "only what exists", "every entry point",
                     "create", "change", "remove", "restore", "same data",
                     "other side of each relation", "every reader of the same value",
                     "each supported environment", "empty", "late", "failed", "partly done",
                     "repeated", "instructions that describe", "result with evidence",
                     "not applicable with a reason", "or not checked.")

    def test_spec(self):
        path = skill("arch/code-review")
        self.require(section(path, "### 2. Identify the spec source"),
                     "final review without a spec", "pinned request")
        self.require(section(path, "### 4. Spawn both sub-agents in parallel"),
                     "step 3a evidence", "send Spec the matrix", "only after it saves its rows",
                     "Spec runs the", HANDOFF, "first pass", "before opening",
                     "Even without a spec, keep Spec", "pinned request", "Only for a standalone diff", "Include the rows even with zero findings",
                     "skip the Spec sub-agent")

    def test_inspector(self):
        body = section(skill("inspector-review"), "## Closing without a final review")
        self.require(body, "plan", "children", "multiple requirements", "lacks a final review", "before reporting ready",
                     "one clean inspector", "authorization rules", HANDOFF, "first pass", "second pass",
                     "existing report", "integration risk")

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
