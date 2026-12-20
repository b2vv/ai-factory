"""Tests for bootstrap_host.py phase1 (P8 base)."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get('AI_FACTORY_SOURCE') or REPO).resolve()


class BootstrapHostTests(unittest.TestCase):

    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)

        self.H = self.base / 'home'
        self.H.mkdir()
        self.K = self.base / 'kit'  # deliberately not created
        self.C = self.base / 'clone'

        self._build_clone()

    def _build_clone(self):
        manifest = json.loads((SRC / 'release-manifest.json').read_text())
        names = {e['path'] for e in manifest['files']} | {'release-manifest.json', 'checksums.sha256'}

        import export_release
        archive_path = Path(str(export_release.ARCHIVE))
        if not archive_path.is_absolute():
            archive_path = SRC / archive_path
        archive_manifest = json.loads(archive_path.read_text())
        archive_names = set(archive_manifest['files'])

        for name in archive_names:
            if not (SRC / name).exists():
                self.skipTest('archive inventory files not present (installed package)')

        for name in names | archive_names:
            src = SRC / name
            dst = self.C / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    def make_agents(self):
        d = self.base / 'agents'
        d.mkdir()
        os.chmod(d, 0o700)
        contents = {
            'gate-reviewer.md': '# Gate reviewer\nReviews gate specs.\n',
            'spec-author.md': '# Spec author\nWrites specs.\n',
            'log-reader.md': '# Log reader\nReads logs.\n',
        }
        for name, text in contents.items():
            (d / name).write_text(text)
        self._rewrite_sha256sums(d, contents)
        return d

    def _rewrite_sha256sums(self, d, contents=None):
        lines = []
        for name in ('gate-reviewer.md', 'spec-author.md', 'log-reader.md'):
            digest = hashlib.sha256((d / name).read_bytes()).hexdigest()
            lines.append(digest + '  ' + name)
        (d / 'SHA256SUMS').write_text('\n'.join(lines) + '\n')

    def bootstrap(self, *extra, agents=None):
        cmd = [sys.executable, '-B', str(REPO / 'tools' / 'bootstrap_host.py'),
               'phase1', '--home', str(self.H), '--kit', str(self.K),
               '--source', str(self.C), '--python', sys.executable]
        if agents is not None:
            cmd += ['--agents', str(agents)]
        cmd += list(extra)
        env = dict(os.environ)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(REPO))
        return proc.returncode, json.loads(proc.stdout)

    def preview_then_apply(self, agents=None):
        _, preview = self.bootstrap(agents=agents)
        return self.bootstrap('--apply', '--preview-id', preview['preview_id'],
                              '--exclusive-window', agents=agents)

    def snapshot(self, path):
        if not path.is_dir():
            return {}
        out = {}
        for root, dirs, files in os.walk(str(path), followlinks=False):
            rel_root = os.path.relpath(root, str(path))
            for name in dirs + files:
                rel = os.path.normpath(os.path.join(rel_root, name))
                p = os.path.join(root, name)
                if os.path.islink(p):
                    out[rel] = ('link', os.readlink(p))
                elif os.path.isdir(p):
                    out[rel] = (True, None)
                else:
                    out[rel] = (False, hashlib.sha256(open(p, 'rb').read()).hexdigest())
        return out

    def test_preview_writes_nothing(self):
        before_h = self.snapshot(self.H)
        before_k = self.snapshot(self.K)
        before_c = self.snapshot(self.C)
        _, preview = self.bootstrap()
        self.assertEqual(preview['status'], 'PREVIEW')
        self.assertIn('preview_id', preview)
        self.assertEqual(preview['steps']['agents'], 'SKIPPED')
        self.assertEqual(self.snapshot(self.H), before_h)
        self.assertEqual(self.snapshot(self.K), before_k)
        self.assertEqual(self.snapshot(self.C), before_c)

    def test_wrong_preview_id_refused(self):
        rc, apply = self.bootstrap('--apply', '--preview-id', '0' * 64, '--exclusive-window')
        self.assertEqual(rc, 1)
        self.assertEqual(apply['status'], 'BLOCKED')
        self.assertFalse(self.K.exists())

    def test_home_bound_to_other_kit_blocked(self):
        bound = self.H / '.agents' / '.ai-factory-instructions'
        bound.mkdir(parents=True)
        (bound / 'owner.json').write_text('{"root": "/elsewhere"}')
        _, preview = self.bootstrap()
        self.assertEqual(preview['status'], 'BLOCKED')
        self.assertTrue(any('another kit' in reason for reason in preview['reasons']))

    def test_extra_file_in_source_blocked(self):
        (self.C / 'extra.txt').write_text('not in the release manifest\n')
        _, preview = self.bootstrap()
        self.assertEqual(preview['status'], 'BLOCKED')
        self.assertTrue(any('source export scope' in reason for reason in preview['reasons']))

    # slow test
    def test_fresh_apply_then_second_run_noop(self):
        agents = self.make_agents()
        rc, apply = self.preview_then_apply(agents=agents)
        self.assertEqual(rc, 0)
        self.assertEqual(apply['status'], 'APPLIED')
        for step in ('agents', 'install', 'python', 'seed', 'skills', 'routing'):
            self.assertEqual(apply['steps'][step], 'DONE')

        self.assertTrue((self.K / '.ai-factory-state' / 'host.json').exists())
        self.assertTrue((self.H / '.agents' / 'AGENTS.md').exists())
        self.assertTrue((self.H / '.claude' / 'CLAUDE.md').exists())
        self.assertTrue((self.H / '.codex' / 'AGENTS.md').exists())
        self.assertTrue((self.H / '.claude' / 'skills').is_symlink())
        self.assertTrue(any(p.is_symlink() for p in (self.H / '.agents' / 'skills').iterdir()))
        self.assertEqual((self.H / '.claude' / 'agents' / 'gate-reviewer.md').read_bytes(),
                         (agents / 'gate-reviewer.md').read_bytes())

        run_record = json.loads((self.K / '.ai-factory-state' / 'bootstrap-run.json').read_text())
        self.assertTrue(all(value == 'DONE' for value in run_record['steps'].values()))

        _, second_preview = self.bootstrap(agents=agents)
        rc2, second_apply = self.bootstrap('--apply', '--preview-id', second_preview['preview_id'],
                                           '--exclusive-window', agents=agents)
        self.assertEqual(rc2, 0)
        self.assertEqual(second_apply['status'], 'NOOP')

    def test_agents_changed_after_preview_refused(self):
        agents = self.make_agents()
        _, preview = self.bootstrap(agents=agents)
        (agents / 'spec-author.md').write_text('# Spec author\nTotally rewritten.\n')
        self._rewrite_sha256sums(agents)
        rc, apply = self.bootstrap('--apply', '--preview-id', preview['preview_id'],
                                   '--exclusive-window', agents=agents)
        self.assertEqual(rc, 1)
        self.assertEqual(apply['status'], 'BLOCKED')
        self.assertFalse(self.K.exists())

    # slow test
    def test_failed_step_is_rerun(self):
        self.preview_then_apply()
        record_path = self.K / '.ai-factory-state' / 'bootstrap-run.json'
        record = json.loads(record_path.read_text())
        record['steps']['routing'] = 'FAILED'
        record_path.write_text(json.dumps(record))
        os.chmod(record_path, 0o600)
        (self.K / '.ai-factory-state' / 'model-routing.json').unlink()
        rc, apply = self.preview_then_apply()
        self.assertEqual(rc, 0)
        self.assertEqual(apply['status'], 'APPLIED')
        self.assertEqual(apply['steps']['routing'], 'DONE')
        self.assertTrue((self.K / '.ai-factory-state' / 'model-routing.json').exists())

    def test_kit_equal_to_home_blocked(self):
        self.K = self.H
        rc, out = self.bootstrap()
        self.assertEqual(rc, 1)
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertFalse((self.H / '.ai-factory-state').exists())

    def test_foreign_entry_file_blocked(self):
        (self.H / '.agents').mkdir()
        (self.H / '.agents' / 'AGENTS.md').write_text('mine\n')
        rc, out = self.bootstrap()
        self.assertEqual(rc, 1)
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertIn('entry file already present', json.dumps(out))
        self.assertEqual((self.H / '.agents' / 'AGENTS.md').read_text(), 'mine\n')

    def test_extra_component_is_kept(self):
        self.preview_then_apply()
        record = json.loads((self.K / '.ai-factory-state' / 'bootstrap-run.json').read_text())
        pkg = record['package']
        kp = Path(pkg) / 'tools' / 'kit.py'
        argv = [sys.executable, '-B', str(kp), 'update', '--package', pkg,
                '--root', str(self.K), '--component', 'core',
                '--component', 'skills', '--component', 'planning']
        env = {'HOME': str(self.H), 'PATH': '/usr/bin:/bin'}
        plan = subprocess.run(argv, env=env, capture_output=True, text=True)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        plan_id = json.loads(plan.stdout)['plan_id']
        run = subprocess.run(argv + ['--execute', '--plan-id', plan_id,
                                     '--exclusive-window'],
                             env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('planning',
                      json.loads((self.K / '.ai-factory-state' / 'installed.json')
                                 .read_text())['components'])
        rc, out = self.preview_then_apply()
        self.assertEqual(rc, 0)
        self.assertIn('planning',
                      json.loads((self.K / '.ai-factory-state' / 'installed.json')
                                 .read_text())['components'])

    def test_recreated_skill_link_reports_done(self):
        self.preview_then_apply()
        skills = self.H / '.agents' / 'skills'
        victim = sorted(skills.iterdir())[0]
        victim.unlink()
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED')
        self.assertEqual(out['steps']['skills'], 'DONE')
        self.assertTrue(victim.is_symlink())

    def test_python_trailing_slash_blocked(self):
        # A trailing-slash --python spelling must be refused, not normalised into a valid id.
        cmd = [sys.executable, '-B', str(REPO / 'tools' / 'bootstrap_host.py'),
               'phase1', '--home', str(self.H), '--kit', str(self.K),
               '--source', str(self.C), '--python', sys.executable + '/']
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(REPO))
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(json.loads(proc.stdout)['status'], 'BLOCKED')

    def test_codex_override_blocked(self):
        (self.H / '.codex').mkdir()
        (self.H / '.codex' / 'AGENTS.override.md').write_text('x')
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertIn('AGENTS.override.md', json.dumps(out))
        self.assertFalse(self.K.exists())

    def test_broken_checksums_blocked(self):
        path = self.C / 'checksums.sha256'
        original = path.read_text().splitlines()[0].split('  ', 1)[1]
        path.write_text('0' * 64 + '  ' + original + '\n')
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertIn('checksums.sha256', json.dumps(out))

    def test_history_and_ids_kept(self):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED')
        record1 = json.loads((self.K / '.ai-factory-state' / 'bootstrap-run.json').read_text())
        self.assertTrue(record1['children']['install']['plan_id'])
        self.assertTrue(record1['children']['install']['transaction'])
        self.assertIn('pin', record1['children']['python'])
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'NOOP')
        record2 = json.loads((self.K / '.ai-factory-state' / 'bootstrap-run.json').read_text())
        self.assertEqual(
            record2['history'][-1]['children']['install']['transaction'],
            record1['children']['install']['transaction'],
        )

    def test_rolled_back_root_installs_again(self):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED')
        rec = json.loads((self.K / '.ai-factory-state' / 'bootstrap-run.json').read_text())
        tx = rec['children']['install']['transaction']
        pkg = rec['package']
        kp = str(Path(pkg) / 'tools' / 'kit.py')
        env = {'HOME': str(self.H), 'PATH': '/usr/bin:/bin'}
        for tid in (rec['children']['seed']['transaction'], tx):
            plan = json.loads(
                subprocess.run(
                    [sys.executable, '-B', kp, 'rollback', '--root', str(self.K),
                     '--transaction', tid],
                    env=env, capture_output=True, text=True,
                ).stdout
            )
            proc = subprocess.run(
                [sys.executable, '-B', kp, 'rollback', '--root', str(self.K),
                 '--transaction', tid,
                 '--execute', '--plan-id', plan['plan_id'], '--exclusive-window'],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(json.loads(proc.stdout)['status'], 'ROLLED_BACK')
        rc, out = self.preview_then_apply()
        self.assertEqual(rc, 0)
        self.assertEqual(out['steps']['install'], 'DONE')


    def test_extra_checksum_row_blocked(self):
        path = self.C / 'checksums.sha256'
        path.write_text(path.read_text() + '0' * 64 + '  extra/file.txt\n')
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertIn('checksums.sha256', json.dumps(out))
        self.assertFalse(self.K.exists())

    def test_untouched_root_with_empty_dir_blocked(self):
        (self.K / 'something').mkdir(parents=True)
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertFalse((self.K / '.ai-factory-state').exists())

    def test_empty_codex_entry_is_accepted(self):
        (self.H / '.codex').mkdir()
        p = self.H / '.codex' / 'AGENTS.md'
        p.touch()
        os.chmod(p, 0o600)
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'PREVIEW')

    def test_existing_skills_directory_blocked(self):
        (self.H / '.claude' / 'skills').mkdir(parents=True)
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertIn('skills folder', json.dumps(out))

    def test_kit_registered_for_other_home_blocked(self):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED')
        other = self.H.parent / 'home2'
        other.mkdir()
        self.H = other
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertIn('another home', json.dumps(out))


    def test_unowned_agent_destination_blocked(self):
        agents = self.make_agents()
        d = self.H / '.claude' / 'agents'
        d.mkdir(parents=True)
        (d / 'gate-reviewer.md').write_bytes((agents / 'gate-reviewer.md').read_bytes())
        rc, out = self.bootstrap(agents=agents)
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertIn('agents destination', json.dumps(out))
        self.assertFalse(self.K.exists())

    def test_hardlinked_codex_entry_blocked(self):
        (self.H / '.codex').mkdir()
        p = self.H / '.codex' / 'AGENTS.md'
        p.touch()
        os.chmod(p, 0o600)
        os.link(p, self.H / '.codex' / 'second')
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertFalse(self.K.exists())

    def test_state_only_root_blocked(self):
        (self.K / '.ai-factory-state').mkdir(parents=True, mode=0o700)
        (self.K / '.ai-factory-state' / 'unrelated.txt').write_text('x')
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertFalse((self.K / '.ai-factory-state' / 'bootstrap-run.json').exists())


if __name__ == '__main__':
    unittest.main()
