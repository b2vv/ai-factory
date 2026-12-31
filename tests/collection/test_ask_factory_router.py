"""The ask-factory router names every kit skill, and names only skills that exist."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROUTER = ROOT / 'skills/plan/ask-factory'
# Host commands the router mentions that are not kit skills.
HOST_COMMANDS = {'clear', 'compact'}


def kit_skill_names():
    """Names of every kit skill."""
    names = set()
    for path in (ROOT / 'skills').rglob('SKILL.md'):
        match = re.search(r'^name:\s*(\S+)\s*$', path.read_text(), re.M)
        assert match, path
        names.add(match.group(1))
    return names


class AskFactoryRouterTests(unittest.TestCase):
    def setUp(self):
        self.body = (ROUTER / 'SKILL.md').read_text()
        self.mentioned = set(re.findall(r'`/([a-z0-9-]+)', self.body))

    def test_router_is_named_ask_factory_and_user_invoked(self):
        self.assertRegex(self.body, r'(?m)^name: ask-factory$')
        self.assertRegex(self.body, r'(?m)^disable-model-invocation: true$')
        self.assertFalse((ROOT / 'skills/plan/ask-matt').exists())

    def test_every_kit_skill_is_named(self):
        missing = kit_skill_names() - {'ask-factory'} - self.mentioned
        self.assertEqual(set(), missing, 'router does not name these kit skills')

    def test_router_names_only_existing_skills(self):
        unknown = self.mentioned - kit_skill_names() - HOST_COMMANDS
        self.assertEqual(set(), unknown, 'router names skills the kit does not have')

    def test_standalone_triggers_stay_in_router(self):
        section = self.body.split('## Standalone\n', 1)[1].split('\n## ', 1)[0]
        cues = {
            'prototype': ('one design question', 'primary source', 'prototype/<name>', 'outside main', 'implementation issue'),
            'research': ('background agent', 'primary sources', 'cited Markdown file'),
            'to-questionnaire': ('someone else', 'missing information', 'recipient'),
            'wizard': ('only where a human must intervene', 'interactive Bash script', '.env', 'GitHub secrets'),
        }
        for name, terms in cues.items():
            with self.subTest(route=name):
                bullet = next((line for line in section.splitlines()
                               if line.startswith(f'- **`/{name}`**')), '')
                for term in terms:
                    self.assertIn(term, bullet)

    def test_standalone_comparison_links_to_full_bullets(self):
        link = re.search(r'Read \[standalone routes\]\(([^)]+)\) before comparing', self.body)
        self.assertIsNotNone(link)
        self.assertEqual(link.group(1), 'references/standalone.md')
        reference = (ROUTER / link.group(1)).read_text()
        for name, term in (('prototype', 'not a promise to destroy it'), ('research', 'Keep working while it reads'),
                           ('to-questionnaire', 'inverse of `/grill-me`'), ('wizard', 'If the agent could just do it itself, it should')):
            with self.subTest(route=name):
                bullet = next((line for line in reference.splitlines() if line.startswith(f'- **`/{name}`**')), '')
                self.assertIn(term, bullet)

    def test_no_upstream_author_voice(self):
        for path in ROUTER.rglob('*'):
            if path.is_file():
                text = path.read_text()
                self.assertNotIn('Ask Matt', text, path)
                self.assertNotIn('aihero.dev', text, path)


if __name__ == '__main__':
    unittest.main()
