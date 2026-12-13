"""Keep the grilling turn, fact lookup, and completion rules in sync."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GRILLING = ROOT / 'skills/plan/grilling'


class GrillingOneQuestionTests(unittest.TestCase):
    def setUp(self):
        skill = (GRILLING / 'SKILL.md').read_text(encoding='utf-8')
        self.body = skill.split('---\n', 2)[2]
        self.paragraphs = [' '.join(part.split()) for part in re.split(r'\n[ \t]*\n', self.body)]

    def test_turn_asks_one_highest_leverage_frontier_question(self):
        frontier = next((part for part in self.paragraphs if part.startswith('The **frontier**')), '')
        self.assertIn(
            'ask one question per turn. Pick the question with the most leverage,',
            frontier.replace('**', ''),
        )
        self.assertIn('Give your recommended answer', frontier)
        self.assertNotRegex(self.body.lower(), r'ask the whole frontier|ask the next round')

    def test_turn_example_has_one_question_one_recommendation_and_frontier_last(self):
        example = re.search(r'(?ms)^Use this format when asking a question\.\s+^```\n(.*?)^```$', self.body)
        self.assertIsNotNone(example)
        lines = [line.strip() for line in example.group(1).splitlines() if line.strip()]
        self.assertEqual(len(lines), 3, lines)
        question, recommendation, frontier = lines
        self.assertRegex(question, r'^❓ \*\*[^*]+\*\*: .+$')
        self.assertRegex(recommendation, r'^➡️ .+$')
        self.assertRegex(frontier, r'^Frontier: <N> open .+<short titles[^>]*>$')

    def test_fact_lookups_run_for_the_whole_frontier_without_blocking(self):
        self.assertIn('dispatch a sub-agent', self.body)
        self.assertIn('Start the look-ups for the whole frontier at once', self.body)
        self.assertIn('Keep asking the rest of the frontier meanwhile', self.body)

    def test_user_can_accept_remaining_recommendations(self):
        self.assertIn('take the rest of the recommendations', self.body)
        self.assertIn('record those decisions as settled', self.body)

    def test_done_requires_empty_frontier_list_and_user_confirmation(self):
        closing = next((part for part in self.paragraphs if part.startswith('When the frontier')), '')
        self.assertIn(
            'When the frontier is empty and every branch has been resolved, '
            'list the settled decisions and the facts found, then ask for confirmation. '
            'The session is done when the user confirms you have reached a shared understanding. '
            'Wait for that confirmation before acting on the decisions.',
            closing,
        )

    def test_dependents_describe_one_question_at_a_time(self):
        targets = (
            (GRILLING / 'agents/openai.yaml', r'^  short_description: .+$'),
            (ROOT / 'skills/plan/ask-factory/SKILL.md', r'^- \*\*`/grilling`\*\*.+$'),
            (ROOT / 'skills/deliver/triage/SKILL.md', r'^4\. \*\*Grill .+$'),
        )
        for path, pattern in targets:
            with self.subTest(path=path.relative_to(ROOT)):
                line = re.search(pattern, path.read_text(encoding='utf-8'), re.M)
                self.assertIsNotNone(line)
                self.assertIn('one question at a time', line.group())


if __name__ == '__main__':
    unittest.main()
