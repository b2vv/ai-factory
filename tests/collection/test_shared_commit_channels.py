"""Keep the shared commit rule at its live workflow anchor."""

import unittest

from tests.collection.test_c1_plain_english import PARAGRAPH, live, normalize, read, section

HELPER = "tools/shared_commit.py"
PRECONDITION = "All sessions in one checkout work on the same branch, and none switches branches."


class SharedCommitChannelTests(unittest.TestCase):
    def test_one_live_rule_after_single_writer_paragraph(self):
        workflow = live(read("ai-factory/workflow.md"))
        self.assertEqual(workflow.count(HELPER), 1)
        paragraphs = [
            normalize(match[0])
            for match in PARAGRAPH.finditer(section(workflow, "Task branch in the main repository"))
        ]
        writer = next(i for i, paragraph in enumerate(paragraphs) if "Only one writer" in paragraph)
        rule = paragraphs[writer + 1]
        self.assertIn(HELPER, rule)
        self.assertEqual(rule.count(PRECONDITION), 1)
        self.assertEqual(workflow.count(PRECONDITION), 1)
