"""Check the assurance instructions at the points where agents read them."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULE = "rules/assurance.md"
CHECKPOINT = "ai-factory/pre-code-checkpoint.md"


def read(path):
    return (ROOT / path).read_text()


class AssuranceTests(unittest.TestCase):
    def anchors(self, text, *terms):
        normalized = " ".join(text.lower().split())
        for term in terms:
            self.assertIn(term, normalized)

    def test_core_routes(self):
        files = json.loads(read("release-manifest.json"))["files"]
        core = {row["path"] for row in files if row["component"] == "core"}
        self.assertIn("tests/collection/test_assurance.py", core)
        for path in (RULE, "rules/README.md",
                     CHECKPOINT, "prompts/coder.md", "ai-factory/models.md",
                     "ai-factory/review-handoff.md", "ai-factory/owner-request.md",
                     "ai-factory/task-continuation.md"):
            with self.subTest(path=path):
                self.assertIn(path, core)
                targets = re.findall(r"\]\(([^)#]+)", read(path))
                resolved = {(ROOT / path).parent.joinpath(t).resolve().relative_to(ROOT).as_posix()
                            for t in targets}
                if path == RULE:
                    self.assertIn(CHECKPOINT, resolved)
                    self.assertLessEqual(resolved, core)
                else:
                    self.assertIn(RULE, resolved)

    def test_scope(self):
        row = read(CHECKPOINT).split("| Scope and acceptance |")[1].splitlines()[0]
        self.anchors(row, "reachable path", "money", "balances", "access", "secrets",
                     "permanent data loss", "irreversible", "shared state", "untrusted input",
                     "new impact", "a category word alone does not count", "assurance.md")

    def test_claim_limits_and_question(self):
        rule = read(RULE)
        self.anchors(rule, "adds no work", "no tool is required", "zero cases", "exhaustive", "termination",
                     "exit 0", "counterexample", "not proven", "independent review",
                     "four facts", "only the coordinator", "main checkout", "git must ignore",
                     "blocked", "installing", "asked", "searched", "named harm",
                     "before sending", "never went out", "if unsure", "public names",
                     "explicit approval", "unanswered", "without asking",
                     "“later” stay `asked`", "a different harm needs its own entry",
                     "a match in any state (`asked`, `yes`, `no`, `searched` with result) prevents a repeat",
                     "never send project content", "a narrower pass leaves the original open",
                     "failing test at an agreed seam before the fix", "4. what kind of check is missing?",
                     "only consider a tool search if no available project check",
                     "if the file is missing, check the current task record",
                     "continue permitted work while waiting")
        self.assertNotRegex(rule.lower(), r"\b(?:install|run|use|requires?)\s+`[a-z0-9_-]+`")

    def test_property_verdict(self):
        rule = read(RULE).split("## Check the verdict")[1].split("## ")[0]
        self.assertIn("`AI_FACTORY_CHECK_OUT`", rule)
        self.anchors(rule,
                     "apply this rule only when the project has agreed to use a command from the check list "
                     "as evidence for a named property.",
                     "other lint, type and test checks need no changes.",
                     "exit 0 only if the tool reports a pass for that property.",
                     "if the method counts cases, require at least the stated minimum of evaluated cases.",
                     "exit nonzero for an unknown verdict, a timeout, zero cases or a missing harness.",
                     "if you claim fresh generation, replaying saved seeds alone must also give a nonzero exit.",
                     "the [check runner](../docs/adr/0005-check-run-store.md) judges the exit code "
                     "and any declared junit file.",
                     "it does not read the verdict.",
                     "it keeps command output only on failure.",
                     "if the tool breaks these rules, add a small wrapper to the project.",
                     "the reviewer reads the wrapper and tries it on a case that must fail.",
                     "with or without a wrapper, write a verdict file in `ai_factory_check_out`.",
                     "record the property, verdict and tool version.",
                     "include counts, bounds and seed where applicable.",
                     "without that file, do not cite the result.")
        gates = read("rules/repo-standards-manifest.md").split("### Machine gates")[1].split("### ")[0]
        self.anchors(gates, "for a listed command agreed as evidence for a named property, "
                     "follow [check the verdict](assurance.md#check-the-verdict).")

    def test_coder_and_review(self):
        self.anchors(read("ai-factory/models.md"), "version 5", "planned properties", "coordinator")
        prompt = read("prompts/coder.md")
        self.anchors(prompt, "version 5", "coordinator", "owner", "r10", "property the plan names",
                     "no extra output if it names none", "any evidence gap, planned or new",
                     "[listed harm](../ai-factory/pre-code-checkpoint.md)")
        contract = read("ai-factory/review-handoff.md").split("## Reviewer contract")[1].split("### Fix round")[0]
        self.anchors(contract, "assurance.md", "without a property", "wider than", "r6", "r10")

    def test_delivery(self):
        tickets = read("skills/deliver/to-tickets/SKILL.md")
        guidance = tickets.split("<local-ticket-template>")[0]
        self.anchors(guidance, "before publishing", "[assurance trigger](../../../ai-factory/pre-code-checkpoint.md)",
                     "only when it applies", "acceptance item", "property, harm and evidence",
                     "plain words", "without a link")
        for tag in ("local-ticket-template", "issue-template"):
            with self.subTest(tag=tag):
                body = tickets.split(f"<{tag}>")[1].split(f"</{tag}>")[0]
                self.assertNotIn("assurance", body.lower())
        for route in ("implement/SKILL.md", "triage/AGENT-BRIEF.md"):
            self.anchors(read("skills/deliver/" + route), "pre-code-checkpoint.md", "trigger")
        risks = read("skills/ship/ship-report/SKILL.md").split("### 6.")[1].split("## Completion")[0]
        self.anchors(risks, "four facts", "not proven", "assurance.md")
        self.anchors(read("ai-factory/task-continuation.md"), "`asked`", "pending question")
        self.anchors(read("ai-factory/owner-request.md"), "owner requested", "non-blocking")


if __name__ == "__main__":
    unittest.main()
