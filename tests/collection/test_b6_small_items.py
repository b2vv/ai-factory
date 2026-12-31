"""Guard the portable writing, testing and handoff guidance."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WRITING = "skills/utils/writing-for-agents/SKILL.md"
TDD = "skills/arch/tdd/SKILL.md"
SPEC = "skills/deliver/to-spec/SKILL.md"
TICKETS = "skills/deliver/to-tickets/SKILL.md"
BRIEF = "skills/deliver/triage/AGENT-BRIEF.md"
REVIEW = "ai-factory/review-handoff.md"
WORKFLOW = "ai-factory/workflow.md"
LIFECYCLE = "ai-factory/feature-lifecycle.md"
REPORT = "skills/ship/ship-report/SKILL.md"

# Canonical text for governed blocks. Ignore line wrapping and indentation.
DURABLE_ANCHORS = """
In durable docs such as skills, rules, guides, ADRs and agent briefs, anchor references to stable
names such as functions, types, headings or tests instead of line numbers. Task records, reviews,
findings and verification reports can cite `file:line` as evidence and retain required source
snapshots or excerpts. Point to the source when a durable doc needs file contents, including when
you would copy only part of a file. Follow the stricter [agent-brief
rules](../../deliver/triage/AGENT-BRIEF.md) when writing triage briefs.
"""
ROUTING_INDEX = """
An optional routing index can use a short table mapping each task type to two to four files. If
three to five reads leave the question unresolved, return to the index if one exists. Use an
existing document for the index when helpful.

After choosing the structure for English project prose, use the [plain-English reference](PLAIN-ENGLISH.md) to check sentence clarity.
"""
SPEC_SNIPPET_DEFAULT = "Do NOT include specific file paths or code snippets. They may end up being outdated very quickly."
SPEC_PROTOTYPE_EXCEPTION = """
Exception: if a prototype produced a snippet that encodes a decision more precisely than prose can
(state machine, reducer, schema, type shape), inline it within the relevant decision and note
briefly that it came from a prototype. Trim to the decision-rich parts, not a working demo, just
the important bits.
"""
TICKET_PROTOTYPE_EXCEPTION = """
In either form, avoid specific file paths or code snippets: they go stale fast. Exception: if a
prototype produced a snippet that encodes a decision more precisely than prose can (state machine,
reducer, schema, type shape), inline it and note briefly that it came from a prototype. Trim to the
decision-rich parts, not a working demo, just the important bits.
"""
TDD_REQUIRED_SECTIONS = """
TDD is the red → green loop. This skill is the reference that makes that loop produce tests worth
keeping: what a good test is, where tests go, the anti-patterns, and the rules of the loop. Every
section applies on every cycle: consult them before and during the loop, not after.
"""
TEST_QUALITY = """
Name the behavior each test protects in its name or assertion. Assert outcomes this repository owns
and use dependencies to exercise those outcomes. Use a visual snapshot only when its appearance is a
chosen contract, and keep any required screenshots as review evidence. Wait for the relevant
condition instead of using a fixed sleep.
"""
TEST_SEAM = """
For each behavior, honor required gates and agreed public seams, then choose the lightest layer that
can observe the behavior. Among equally sufficient choices, prefer existing seams and fewer seams.
Extend an existing slow journey when the behavior needs that layer.
"""
SPEC_SEAM_STEP = """
Sketch the seams for each behavior. For each behavior, honor required gates and agreed public seams,
then choose the lightest layer that can observe the behavior. Among equally sufficient choices,
prefer existing seams and fewer seams. Confirm any new seam with the user before writing tests.
Extend an existing slow journey when the behavior needs that layer.
"""
SPEC_SEAM_CONFIRMATION = "Check with the user that these seams match their expectations."
BASE_SCOPE = """
Run the base comparison before the applicable QA handoff and again at landing, including direct
commits to the default branch where local rules allow them. For QA after merge, name the recorded
landed revision as the candidate and identify the applicable target. For a pending direct commit,
use its parent for the ancestry comparison and bind test evidence separately to the staged bytes.
"""
BASE_COMPARE = """
Resolve the project's intended integration target ref and the candidate revision to local commit
IDs. Use HEAD only when it identifies the revision being compared. Run `git rev-list --left-right
--count <target-oid>...<candidate-oid>` on those IDs. Read the counts as target-only and
candidate-only commits, in that order. Report zero on both sides as equal, candidate-only commits as
ahead, target-only commits as behind, and commits on both sides as diverged. Report an unknown
comparison with the reason when the target is missing, history is shallow or unrelated, or a Git
command fails.
"""
BASE_ACTION = """
Record the target ref, its source and when it was last updated, the resolved candidate, and the
comparison against that local snapshot in the existing task record. Remote currency remains unknown
offline even when the local comparison succeeds. Use local Git only for this read-only check. Report
the result to the landing owner and follow the project's landing rules. Fetching or updating the
branch takes separate authorization and happens outside this check. After an authorized update,
repeat the comparison, required tests and any affected evidence checks.
At both comparisons apply the [QA and landing row](review-handoff.md#pending-next-action).
"""
INDEPENDENT_REVIEW = """
The independent reviewer checks code, gates, documentation integrity and the drafts together. A
missed candidate promoted in final review becomes a finding to draft in the
[fix round](review-handoff.md#fix-round).
When reviewing changed sentences in English documentation, use the [plain-English reference](../skills/utils/writing-for-agents/PLAIN-ENGLISH.md) when available to compare obligations and claim support with the decision and flag altered obligations or unsupported claims.
"""
LIVE = """
After approval and before commit, use the existing checks record when a behavior can only be
demonstrated in a live or staging environment. Record the authorized environment, candidate
identity including relevant dirty bytes, action, expected and observed results, and where to find
the evidence. Mark only the scope covered by a successful run on the matching candidate as
“verified live”. Failed, missing, unauthorized or stale evidence leaves the outcome “implemented,
verification incomplete” and the applicable gate in force. Recheck affected behavior when the
candidate changes after the run. Deployment authorization and applicable human QA still follow
the project's rules.
"""
TESTED_LANDING = """
Run the project's tests before merging into main, as required by the project's local agent rules
or a pre-merge hook. Merge only when the tests pass. At landing follow the
[base comparison](#compare-the-candidate-with-its-base).
"""
LIFECYCLE_LINK = "Follow the [base comparison](workflow.md#compare-the-candidate-with-its-base) before QA handoff and at landing."
REPORT_LINK = (
    "Include the result of the [base comparison](../../../ai-factory/workflow.md#compare-the-candidate-with-its-base) "
    "when it applies."
)
BASE_SECTION = "### Compare the candidate with its base"


class SmallItemsTests(unittest.TestCase):
    def section(self, path, heading):
        body = (ROOT / path).read_text(encoding="utf-8")
        title = re.search(rf"^{re.escape(heading)}$", body, re.MULTILINE)
        self.assertIsNotNone(title, f"{path} is missing {heading}")
        body = body[title.end():]
        level = heading.split()[0]
        end = re.search(rf"^#{{1,{len(level)}}} ", body, re.MULTILINE)
        return self.normalize(body[:end.start()] if end else body)

    @staticmethod
    def normalize(text):
        return " ".join(text.split())

    def assert_block(self, section, *expected, after=None, before=None):
        if after is not None:
            _, marker, section = section.partition(after)
            self.assertTrue(marker, f"Missing start of rule block: {after}")
        if before is not None:
            section, marker, _ = section.partition(before)
            self.assertTrue(marker, f"Missing end of rule block: {before}")
        self.assertEqual(self.normalize(" ".join(expected)), section.strip())

    def assert_rules(self, path, heading, *rules):
        section = self.section(path, heading)
        for rule in rules:
            with self.subTest(path=path, rule=rule):
                self.assertIn(rule, section)

    def test_durable_anchors_keep_evidence_and_scoped_exceptions(self):
        context = self.section(WRITING, "## Context pointers")
        self.assert_block(context, DURABLE_ANCHORS, after="**Cut identity the body already carries.**",
                          before="An optional routing index")
        package = (ROOT / REVIEW).parent / "reference/review-handoff/package.md"
        self.assert_rules(REVIEW, "## Reviewer contract",
                          "Each finding: `file:line`, specific consequence, evidence/reproduction or verification method, blocking/nonblocking, confidence.",
                          "Verdict: reviewer reference, package/snapshot ID, checked scope/axes, findings, checks/evidence and limitation.")
        self.assert_rules(package, "## Finding and verdict",
                          "See the [Reviewer contract](../../review-handoff.md#reviewer-contract) for finding and verdict fields.")
        self.assert_rules(REVIEW, "## Handoff package",
                          "Read the [package fields](reference/review-handoff/package.md) before assembly.")
        self.assert_rules(package, "## Package",
                          "acceptance and relevant contracts: exact path + SHA-256 + snapshot copy of the required "
                          "document (or a self-contained excerpt with provenance), not just the author's paraphrase;")
        self.assert_rules(BRIEF, "### Durability over precision",
                          "**Don't** reference file paths: they go stale", "**Don't** reference line numbers")
        self.assert_block(self.section(SPEC, "## Implementation Decisions"),
                          SPEC_SNIPPET_DEFAULT, SPEC_PROTOTYPE_EXCEPTION, after="- Specific interactions")
        self.assert_block(self.section(TICKETS, "## Blocked by"), TICKET_PROTOTYPE_EXCEPTION,
                          after="</issue-template>")

    def test_routing_index_is_optional(self):
        context = self.section(WRITING, "## Context pointers")
        self.assert_block(context, ROUTING_INDEX, after="when writing triage briefs.")

    def test_tdd_rules_and_required_screenshots(self):
        quality = self.section(TDD, "## What a good test is")
        self.assert_block(quality, TEST_QUALITY, after="doesn't care about internal structure.",
                          before="See [tests.md](tests.md)")
        self.assert_rules(REPORT, "### 4. Screenshots",
                          "For visible changes — before/after. For invisible ones (SDK, worker, schema) — "
                          "“not applicable because the change has no on-screen manifestation”.")

    def test_spec_and_tdd_choose_lightest_sufficient_layer(self):
        self.assert_block(self.section(TDD, "# Test-Driven Development"), TDD_REQUIRED_SECTIONS,
                          before="When exploring the codebase,")
        seams = self.section(TDD, "## Seams: where tests go")
        self.assert_block(seams, TEST_SEAM, after="critical paths and complex logic instead of every edge case.",
                          before="Ask:")
        process = self.section(SPEC, "## Process")
        self.assert_block(process, SPEC_SEAM_STEP, SPEC_SEAM_CONFIRMATION, after=" 2. ", before=" 3. ")
        for obsolete in ("Use the highest seam possible.",
                         "If new seams are needed, propose them at the highest point you can.",
                         "Existing seams should be preferred to new ones.",
                         "The fewer seams across the codebase, the better - the ideal number is one."):
            with self.subTest(obsolete=obsolete):
                self.assertNotIn(obsolete, process)

    def test_base_check_applies_to_handoff_and_landing(self):
        self.assert_block(self.section(WORKFLOW, BASE_SECTION), BASE_SCOPE, BASE_COMPARE, BASE_ACTION, '<a id="ui"></a>')
        close = self.section(WORKFLOW, "### Close a feature and archive its task records")
        self.assert_block(close, TESTED_LANDING, after=" 5. ", before="Write the archive entry")
        self.assertIn("2. Read the [archive procedure](reference/workflow/archive.md) before preparing an entry, verifying publication or pruning.", close)
        archive = (ROOT / WORKFLOW).parent / "reference/workflow/archive.md"
        procedure = self.section(archive, "### Close a feature and archive its task records")
        self.assert_block(procedure, TESTED_LANDING.replace("](#", "](../../workflow.md#"),
                          after=" 5. ", before="Write the archive entry")
        self.assertEqual((archive.parent / "../../workflow.md").resolve(), ROOT / WORKFLOW)
        self.assert_rules(LIFECYCLE, "### 10. Documentation, handoff and readiness for landing", LIFECYCLE_LINK)
        self.assert_rules(REPORT, "### 6. Risks and limitations", REPORT_LINK)

    def test_live_verification_is_conditional_before_commit(self):
        section = self.section(WORKFLOW, "## Integrating ADR checks into subsequent tasks")
        self.assertIn("5. Follow **implementation → codify → final review → owner decision → commit**.", section)
        self.assert_block(section, INDEPENDENT_REVIEW, LIVE, after="A permanent ADR must stand on its own.",
                          before="6. After final review")


if __name__ == "__main__":
    unittest.main()
