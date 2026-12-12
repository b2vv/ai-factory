"""T48 B2 B-1: mapped rule documents, review coverage and project scratch paths."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def flat(text):
    return ' '.join(text.split())


class B2ReleaseB1(unittest.TestCase):
    def test_checkpoint_names_applicable_tracked_documents_before_work(self):
        text = (ROOT / 'ai-factory/pre-code-checkpoint.md').read_text()
        passage = next((p for p in map(flat, text.split('\n\n')) if p.startswith('Before work,')), '')
        self.assertIn('mapped `adr` and `rules` directories', passage)
        self.assertIn('Local-only notes', passage)
        self.assertRegex(
            passage,
            r'(?:^|\. )(?:Read|Review) the (?:applicable|relevant) tracked ADRs and rule documents'
            r',? and (?:list|record) (?:their|the) paths in the (?:existing )?task record\b',
        )

    def test_review_uses_checkpoint_list_and_records_neighbour_scan(self):
        text = (ROOT / 'ai-factory/review-handoff.md').read_text()
        self.assertIn('the list in the pre-code checkpoint', flat(text))
        clauses = ('If the diff touches the mapped `rules` or `adr` directories',
                   "the kit's `rules/` or `ai-factory/`", 'scan the changed documents against their neighbours',
                   'contradictions', 'duplication without a clear owner')
        for paragraph in map(flat, text.split('\n\n')):
            if all(clause in paragraph for clause in clauses) and re.search(
                    r', and record (?:the|this) scan in the existing review report\b', paragraph):
                break
        else:
            self.fail('Require the rule-document triggers, neighbour scan and affirmative reporting in one passage.')

    def test_temporary_artifacts_use_project_scratch(self):
        for name, directory in (
            ('skills/ship/handoff/SKILL.md', '.scratch/handoff/'),
            ('skills/arch/improve-codebase-architecture/SKILL.md', '.scratch/reviews/'),
        ):
            with self.subTest(path=name):
                text = flat((ROOT / name).read_text())
                for phrase in (f'`{directory}`', 'project root', 'If there is no project root', 'OS temp'):
                    self.assertTrue(phrase in text, phrase)
        stream = flat((ROOT / 'rules/agent-stream-to-file.md').read_text())
        self.assertTrue('| Ad-hoc subagent | `.scratch/agents/<run>/agent-<role>.md`' in stream)


if __name__ == '__main__':
    unittest.main()
