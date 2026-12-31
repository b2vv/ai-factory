"""Pin the shared commit message guidance in the before-skill rules."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULE = ROOT / "rules/agent-entry.md"
PREVIOUS_HEADING = "### 7. Projects on the dashboard publish their status"
NEXT_HEADING = "## How to add a rule"
EXPECTED = """
### 8. Commit message format

The first line of a task commit is `#<number>: <text>`. Use digits only from the project's
task index or tracker (task T48 → `#48`, issue 4589 → `#4589`). Omit conventional-commit
prefixes and trailing task numbers. Keep the body and attribution trailers unchanged.
If the task has no number, ask the owner once. Commits without a task, such as release
and merge commits, keep their usual form. Leave earlier commits as written.
Use this format even if earlier commits followed another convention. If an explicit
project rule or required check conflicts, flag it to the owner and resolve it before
committing.
"""
RATIONALE = """
**Why this is here:** the owner wants one format across all kit projects so each task
commit leads back to its task.
"""


class CommitFormatRuleTests(unittest.TestCase):
    def test_rule_is_complete_and_follows_dashboard_rule(self):
        entry = RULE.read_text(encoding="utf-8")
        before, boundary, _ = entry.partition(f"\n{NEXT_HEADING}\n")
        self.assertTrue(boundary, "Missing the end of the before-skill rules")
        heading = EXPECTED.strip().splitlines()[0]
        self.assertEqual(entry.splitlines().count(heading), 1)
        sections = list(re.finditer(r"^#{1,3} .+$", before, re.MULTILINE))
        self.assertEqual(sections[-2].group(), PREVIOUS_HEADING)
        block = before[sections[-1].start():]
        self.assertEqual(" ".join(block.split()), " ".join(EXPECTED.split()))
        self.assertIn("[Entry background](reference/agent-entry/background.md)",
                      entry.split("## Where things live\n")[1].split("\n## ")[0])
        background = RULE.parent / "reference/agent-entry/background.md"
        reason = background.read_text().split("\n## Task commits (§8)\n")[1].split("\n## ")[0]
        self.assertEqual(" ".join(reason.split()), " ".join(RATIONALE.split()))
        trigger = "Before adding a rule, read [delivery channels](reference/agent-entry/background.md#delivery-channels)."
        self.assertIn(trigger, entry.split(NEXT_HEADING)[1].split("\n## ")[0])
        channels = background.read_text().split("\n## Delivery channels\n")[1].split("\n## ")[0]
        self.assertEqual([row for row in channels.splitlines() if row.startswith("- ")], [
            "- must act on a direct tool call → here, in the section above;",
            "- belongs to a pipeline stage → in the corresponding skill;",
            "- specific to the repo → in `<repo>/AGENTS.md`.",
        ])


if __name__ == "__main__":
    unittest.main()
