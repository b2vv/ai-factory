"""The ask-factory router names every kit skill, and names only skills that exist."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROUTER = ROOT / 'skills/plan/ask-factory'
# Host commands the router mentions that are not kit skills.
HOST_COMMANDS = {'clear', 'compact'}


def kit_skill_names():
    """Names of every kit skill; synced Anthropic captures are served by the host, not routed."""
    names = set()
    for path in (ROOT / 'skills').rglob('SKILL.md'):
        if 'synced' in path.relative_to(ROOT / 'skills').parts:
            continue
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

    def test_no_upstream_author_voice(self):
        for path in ROUTER.rglob('*'):
            if path.is_file():
                text = path.read_text()
                self.assertNotIn('Ask Matt', text, path)
                self.assertNotIn('aihero.dev', text, path)


if __name__ == '__main__':
    unittest.main()
