"""T48 B2 B-2: model roles and the pre-launch channel."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def flat(text):
    return ' '.join(text.split())


class B2ReleaseB2(unittest.TestCase):
    def test_entry_points_use_current_role_names(self):
        for path in (
            'ai-factory/workflow.md',
            'ai-factory/feature-lifecycle.md',
            'ai-factory/ai-factory-plan.md',
            'docs/portable/models.md',
        ):
            with self.subTest(path=path):
                source = flat((ROOT / path).read_text()).lower()
                self.assertNotRegex(source, r'\bescalation\s*[-/]\s*reviewer\b|\bthree roles\b')

    def test_role_defaults(self):
        tables = [
            flat((ROOT / 'ai-factory/models.md').read_text()),
            flat((ROOT / 'rules/multi-model-roles.md').read_text()),
        ]
        for role, tier, effort in [
            ('orchestrator', 'deep', 'medium'), ('author', 'deep', 'high'),
            ('reviewer', 'deep', 'high'), ('coder', 'balanced', 'medium'),
            ('helper', 'fast', 'low'), ('mechanical', 'fast', 'medium'),
        ]:
            with self.subTest(role=role):
                self.assertRegex(tables[0], rf'\| {role} \| [^|]+ \| {tier}, {effort}\b')
                self.assertRegex(tables[1], rf'\| {role} \| {tier}, {effort}\b')

    def test_role_write_boundaries(self):
        rows = {
            columns[1].strip(): columns[2].strip()
            for raw in (ROOT / 'ai-factory/models.md').read_text().splitlines()
            if raw.startswith('| ') and len(columns := raw.split('|')) == 5
        }
        expected = {
            'orchestrator': "Dispatch, integrate results and maintain task records. "
                            "Code, commits, moves, audits and reviews are outside this role's write scope.",
            'author': 'Write briefs and specs.',
            'reviewer': 'Critique, run review lenses, review code or inspect. Write only the review report.',
            'coder': 'Implement and check the authorized file set. Parallel coders use disjoint file sets.',
            'helper': 'Search, map files and extract log facts read-only.',
            'mechanical': 'Perform authorized commits, pushes, moves, renames and record maintenance.',
        }
        self.assertEqual(expected, {role: rows[role] for role in expected})

    def test_agent_entry_channel(self):
        entry = flat((ROOT / 'rules/agent-entry.md').read_text())
        for phrase in ('name the role', 'kit.py vendor show --role <role>',
                       'record the binding in the task record', 'apply it on the target host',
                       'role and write limits', 'trivial one-step', '`.scratch/agents/<run>/`'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, entry)

    def test_pipeline_progress_and_durable_results(self):
        entry = flat((ROOT / 'rules/agent-entry.md').read_text())
        stream = flat((ROOT / 'rules/agent-stream-to-file.md').read_text())
        flow = flat((ROOT / 'skills/deliver/spec-flow/SKILL.md').read_text())
        self.assertIn('`.scratch/agents/<run>/` in the project root', entry)
        self.assertIn('| Pipeline step (`spec-flow`, waves) | `.scratch/agents/<run>/', stream)
        self.assertIn('`.scratch/agents/<run>/`', flow)
        for source in (stream, flow):
            self.assertNotIn('<artifact home>/_agent-', source)
            self.assertIn('durable results in the task artifact directory', source)
            self.assertIn('link them from the task record', source)


if __name__ == '__main__':
    unittest.main()
