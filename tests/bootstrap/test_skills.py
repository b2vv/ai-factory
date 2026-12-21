"""Tests for the skills folder step (P5)."""

import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import kit
from bootstrap_steps import plan_skills, apply_skills


class SkillsTests(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root)
        self.home = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.home)
        (self.root / kit.STATE).mkdir(mode=0o700)
        (self.root / 'tools').mkdir()
        shutil.copy(
            Path(__file__).resolve().parents[2] / 'tools' / 'connect-skills.sh',
            self.root / 'tools' / 'connect-skills.sh',
        )
        for rel_dir in ('alpha', 'grp/beta', 'grp/gamma'):
            skill_dir = self.root / 'skills' / rel_dir
            skill_dir.mkdir(parents=True)
            (skill_dir / 'SKILL.md').write_text('# %s\n\nUse me.\n' % rel_dir)
        self.python = sys.executable

    @property
    def shared(self):
        return self.home / '.agents' / 'skills'

    @property
    def link(self):
        return self.home / '.claude' / 'skills'

    def owned(self):
        path = self.root / kit.STATE / 'bootstrap-owned.json'
        if not path.exists():
            return {}
        return json.loads(path.read_text())['objects']

    def test_fresh_home(self):
        result = apply_skills(kit, self.root, self.home, self.python)
        self.assertEqual(result['status'], 'APPLIED')
        self.assertEqual(result['skills'], 3)
        self.assertEqual(result['aliases'], 2)
        self.assertTrue(self.shared.is_dir())
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(os.readlink(str(self.link)), str(self.shared))
        for rel_dir in ('alpha', 'grp/beta', 'grp/gamma'):
            target = self.shared / rel_dir
            self.assertTrue(target.is_symlink())
            self.assertEqual(
                os.path.realpath(str(target)),
                os.path.realpath(str(self.root / 'skills' / rel_dir)),
            )
        self.assertEqual(os.readlink(str(self.shared / 'beta')), 'grp/beta')
        self.assertEqual(os.readlink(str(self.shared / 'gamma')), 'grp/gamma')
        recorded = self.owned()
        self.assertIn(str(self.shared), recorded)
        self.assertIn(str(self.link), recorded)
        again = apply_skills(kit, self.root, self.home, self.python)
        self.assertEqual(again['status'], 'APPLIED')
        self.assertTrue((self.shared / 'alpha').is_symlink())
        self.assertEqual(os.readlink(str(self.link)), str(self.shared))

    def test_real_identical_copy_is_incomplete(self):
        stale = self.shared / 'grp' / 'beta'
        stale.mkdir(parents=True)
        (stale / 'SKILL.md').write_text(
            (self.root / 'skills' / 'grp' / 'beta' / 'SKILL.md').read_text()
        )
        with self.assertRaises(ValueError) as caught:
            apply_skills(kit, self.root, self.home, self.python)
        self.assertIn('INCOMPLETE', str(caught.exception))

    def test_real_directory_at_alias_is_incomplete(self):
        (self.shared / 'gamma').mkdir(parents=True)
        with self.assertRaises(ValueError) as caught:
            apply_skills(kit, self.root, self.home, self.python)
        self.assertIn('INCOMPLETE', str(caught.exception))

    def test_alpha_symlink_to_other_directory_is_incomplete(self):
        other = self.root / 'elsewhere'
        other.mkdir()
        (other / 'SKILL.md').write_text('# elsewhere\n')
        self.shared.mkdir(parents=True)
        os.symlink(str(other), str(self.shared / 'alpha'))
        with self.assertRaises(ValueError) as caught:
            apply_skills(kit, self.root, self.home, self.python)
        self.assertIn('INCOMPLETE', str(caught.exception))

    def test_rerun_restores_removed_skill(self):
        apply_skills(kit, self.root, self.home, self.python)
        beta = self.shared / 'grp' / 'beta'
        alias = self.shared / 'beta'
        for path in (beta, alias):
            if path.is_symlink():
                os.remove(str(path))
        self.assertFalse(beta.is_symlink())
        self.assertFalse(alias.is_symlink())
        apply_skills(kit, self.root, self.home, self.python)
        self.assertTrue(beta.is_symlink())
        self.assertEqual(os.readlink(str(alias)), 'grp/beta')

    def test_real_claude_skills_dir_is_blocked(self):
        self.link.mkdir(parents=True)
        result = plan_skills(kit, self.root, self.home)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(result['shared'], 'absent')
        self.assertEqual(result['link'], 'other')

    def test_link_to_missing_shared_is_blocked(self):
        (self.home / '.claude').mkdir(parents=True)
        os.symlink(str(self.shared), str(self.link))
        result = plan_skills(kit, self.root, self.home)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(result['link'], 'other')
        with self.assertRaises(ValueError):
            apply_skills(kit, self.root, self.home, self.python)
        self.assertFalse((self.home / '.agents').exists())

    def test_user_created_shared_dir_only_records_link(self):
        self.shared.mkdir(parents=True)
        result = plan_skills(kit, self.root, self.home)
        self.assertNotEqual(result['status'], 'BLOCKED')
        apply_skills(kit, self.root, self.home, self.python)
        self.assertTrue(self.link.is_symlink())
        self.assertTrue((self.shared / 'alpha').is_symlink())
        recorded = self.owned()
        self.assertIn(str(self.link), recorded)
        self.assertNotIn(str(self.shared), recorded)


    def test_replaced_recorded_objects_block(self):
        for name in ('shared', 'link'):
            with self.subTest(name):
                self.home = Path(tempfile.mkdtemp()).resolve()
                self.addCleanup(shutil.rmtree, self.home)
                apply_skills(kit, self.root, self.home, self.python)
                target = getattr(self, name)
                moved = target.with_name('moved-away')
                os.rename(target, moved)
                if name == 'shared':
                    target.mkdir()
                else:
                    os.symlink(str(self.shared), target)
                self.assertEqual('BLOCKED', plan_skills(kit, self.root, self.home)['status'])
                with unittest.mock.patch('subprocess.run') as connector:
                    with self.assertRaises(ValueError):
                        apply_skills(kit, self.root, self.home, self.python)
                connector.assert_not_called()
                if name == 'shared':
                    self.assertEqual([], os.listdir(self.shared))

    def test_connector_argv_and_silent_success(self):
        import subprocess
        calls = []
        def silent(argv, **kw):
            calls.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0, '', '')
        with unittest.mock.patch('subprocess.run', side_effect=silent):
            with self.assertRaises(ValueError):
                apply_skills(kit, self.root, self.home, self.python)
        self.assertEqual(1, len(calls))
        argv, kw = calls[0]
        self.assertEqual(['sh', str(self.root / 'tools' / 'connect-skills.sh'),
                          '--python', self.python, str(self.shared)], argv)
        self.assertEqual({'HOME': str(self.home), 'PATH': '/usr/bin:/bin'}, kw['env'])
        self.assertIs(subprocess.DEVNULL, kw['stdin'])

    def test_recorded_stage_with_both_names_blocks_and_alone_resumes(self):
        apply_skills(kit, self.root, self.home, self.python)
        rec = self.owned()[str(self.shared)]
        stage = self.shared.parent / rec['stage']
        ino = os.lstat(self.shared).st_ino
        os.rename(self.shared, stage)
        self.shared.mkdir()
        self.assertEqual('BLOCKED', plan_skills(kit, self.root, self.home)['status'])
        self.shared.rmdir()
        self.assertEqual('READY', plan_skills(kit, self.root, self.home)['status'])
        apply_skills(kit, self.root, self.home, self.python)
        self.assertEqual(ino, os.lstat(self.shared).st_ino)
        self.assertFalse(os.path.lexists(stage))

if __name__ == '__main__':
    unittest.main()
