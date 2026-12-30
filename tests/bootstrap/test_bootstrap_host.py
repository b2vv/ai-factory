"""Tests for bootstrap_host.py phase1 (P8 base)."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get('AI_FACTORY_SOURCE') or REPO).resolve()


class DriveMountTests(unittest.TestCase):
    """SIMULATED Linux: the preflight part that refuses Windows drive mounts."""

    def setUp(self):
        import bootstrap_host
        self.host = bootstrap_host
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home, self.kit = self.base / 'home', self.base / 'kit'
        self.home.mkdir()
        self.mounts = {'/': 'ext4'}

        def file_system(path):
            for folder in [Path(path), *Path(path).parents]:
                if str(folder) in self.mounts:
                    kind = self.mounts[str(folder)]
                    if kind is None:
                        raise PermissionError(13, 'Permission denied')
                    return kind
        for target, name, value in ((self.host.interpreter_trust, 'file_system', file_system), (sys, 'platform', 'linux')):
            change = patch.object(target, name, value)
            change.start()
            self.addCleanup(change.stop)

    def reasons(self, **mounts):
        self.mounts = {'/': 'ext4', **mounts}
        return self.host.preflight_drives(SimpleNamespace(home=self.home, kit=self.kit))

    def test_linux_file_system_passes(self):
        self.assertEqual([], self.reasons())

    def test_home_kit_and_managed_folders(self):
        self.kit = self.base / 'drive' / 'new' / 'kit'  # not created yet: its nearest existing parent decides
        (self.base / 'drive').mkdir()
        self.assertEqual('kit, kit state: on a Windows drive or host share mount (9p), must be on the Linux file system',
                         self.reasons(**{str(self.base / 'drive'): '9p'})[0])
        self.kit = self.base / 'kit'
        self.kit.mkdir()
        (self.home / '.codex').mkdir()
        for label, folder in (('home', self.home), ('home/.codex', self.home / '.codex'), ('kit', self.kit)):
            for kind in ('drvfs', '9p', 'virtiofs'):
                with self.subTest(folder=label, kind=kind):
                    found = self.reasons(**{str(folder): kind})
                    self.assertEqual(1, len(found), found)
                    self.assertTrue(found[0].startswith(label), found)
                    self.assertIn('(%s)' % kind, found[0])

    def test_name_of_the_folder_does_not_matter(self):
        self.home = self.base / 'mnt' / 'c'
        self.home.mkdir(parents=True)
        self.assertEqual([], self.reasons())

    def test_symbolic_link_into_a_drive(self):
        drive = self.base / 'drive'
        drive.mkdir()
        (self.home / '.claude').symlink_to(drive)
        self.assertIn('home/.claude', self.reasons(**{str(drive): '9p'})[0])

    def test_only_drvfs_is_called_a_windows_drive(self):
        self.assertIn('on a Windows drive mount (drvfs)', self.reasons(**{str(self.home): 'drvfs'})[0])
        self.assertIn('on a Windows drive or host share mount (virtiofs)', self.reasons(**{str(self.home): 'virtiofs'})[0])

    def test_unknown_file_system_blocks(self):
        self.assertIn('cannot be determined', self.reasons(**{str(self.home): None})[0])

    def test_recorded_secrets_and_queues(self):
        import projects
        state = self.kit / self.host.kit.STATE
        state.mkdir(parents=True, mode=0o700)
        drive = self.base / 'drive'
        drive.mkdir()
        config = state / projects.A.CONFIG
        for name in ('operator_secret_file', 'capture_dir', 'search_dir'):
            with self.subTest(name=name):
                config.write_text(json.dumps({name: str(drive / 'x')}))
                config.chmod(0o600)
                self.assertIn(name.replace('_', ' '), self.reasons(**{str(drive): '9p'})[0])
        with patch.object(projects, 'load', return_value={'projects': [], 'routes': {'p': {
                'credential_file': '/a', 'queue_dir': str(drive / 'q'), 'status_file': '/b'}}}):
            config.unlink()
            self.assertIn('capture queue dir: on a Windows', self.reasons(**{str(drive): '9p'})[0])
        config.write_text('{"broken')
        config.chmod(0o644)
        self.assertIn('cannot be read: archive.json must be private (0600)', self.reasons()[0])
        config.chmod(0o600)
        self.assertIn('cannot be read: unreadable or unexpected data (JSONDecodeError)', self.reasons()[0])

    def test_phase1_preflight_uses_it(self):
        self.mounts[str(self.home)] = '9p'
        args = SimpleNamespace(home=self.home, kit=self.kit, source=self.base / 'clone', python=Path(sys.executable), agents=None)
        with patch.object(self.host.kit, 'interpreter_identity', side_effect=ValueError('not judged here')):
            reasons, _ = self.host.preflight(args)
        self.assertTrue(any('host share mount (9p)' in r for r in reasons), reasons)

    def test_other_platforms_are_not_asked(self):
        with patch.object(sys, 'platform', 'darwin'):
            self.assertEqual([], self.reasons(**{'/': '9p'}))


def full_release(method):
    method.full_release = True
    return method


def needs_full_release(case):
    method = getattr(case, case._testMethodName, None)
    return getattr(method, 'full_release', False)


def small_payload(name):
    return ('/' not in name or name.startswith((
        'tools/', 'rules/', 'ai-factory/', 'provenance/', 'adapters/legacy-planning/',
        'skills/ship/handoff/', 'skills/adversarial/', 'skills/debate/', 'skills/graphify-local/',
    )) or (name.startswith('runtime/') and not name.startswith('runtime/web-to-md/')))


def write_small_release(root, manifest):
    """Keep the clone's inventories consistent with the files selected for export."""
    def save(name, data):
        (root / name).write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n')

    names = {item['path'] for item in manifest['files']}
    source = json.loads((root / 'provenance/source-map.json').read_text())
    source['files'] = [row for row in source['files'] if row['destination'] in names]
    for bundle in source['bundles']:
        if bundle['status'] == 'INCLUDED' and bundle['destination'] not in names:
            bundle['status'] = 'OMITTED_FROM_FIXTURE'
    source['aliases'] = [row for row in source['aliases'] if not row['target'] or
                         (root / row['target'] / 'SKILL.md').is_file()]
    source['links'] = [row for row in source['links'] if row['file'] in names and
                       (row['status'] != 'RESOLVED' or ((root / row['file']).parent / row['target']).exists())]
    save('provenance/source-map.json', source)

    additions = json.loads((root / 'provenance/authorized-additions.json').read_text())
    for key in ('files', 'adaptations'):
        additions[key] = [row for row in additions[key] if row['destination'] in names]
    save('provenance/authorized-additions.json', additions)

    exceptions = json.loads((root / 'provenance/link-exceptions.json').read_text())
    refs = [row for row in exceptions['references'] if row['file'] in names]
    for name in sorted(names):
        page = root / name
        if page.suffix != '.md':
            continue
        for link in re.findall(r'\]\(([^)]+)\)', page.read_text()):
            target = link.split('#')[0]
            if target and '://' not in target and not target.startswith('mailto:') and not (page.parent / target).exists():
                if not any(row['file'] == name and row['target'] == link for row in refs):
                    refs.append({'file': name, 'target': link, 'reason': 'Outside the small fixture.'})
    exceptions['references'] = refs
    save('provenance/link-exceptions.json', exceptions)

    for item in manifest['files']:
        item['sha256'] = hashlib.sha256((root / item['path']).read_bytes()).hexdigest()
    save('release-manifest.json', manifest)
    sums = [item['sha256'] + '  ' + item['path'] for item in manifest['files']]
    sums.append(hashlib.sha256((root / 'release-manifest.json').read_bytes()).hexdigest() + '  release-manifest.json')
    (root / 'checksums.sha256').write_text('\n'.join(sums) + '\n')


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
        sys.path.insert(0, str(REPO / 'tests'))
        from storage_source import copy_storage
        copy_storage(self.C)
        manifest = json.loads((SRC / 'release-manifest.json').read_text())

        import export_release
        archive_path = Path(str(export_release.ARCHIVE))
        if not archive_path.is_absolute():
            archive_path = SRC / archive_path
        archive_manifest = json.loads(archive_path.read_text())
        archive_names = set(archive_manifest['files'])

        for name in archive_names:
            if not (SRC / name).exists():
                self.skipTest('archive inventory files not present (installed package)')

        self.full_release = (getattr(self, 'full_release', False) or needs_full_release(self)
                             or os.environ.get('AI_FACTORY_WRITE_TABLE') == 'full')
        if not self.full_release:
            manifest['files'] = [row for row in manifest['files'] if small_payload(row['path'])]
        names = {row['path'] for row in manifest['files']} | {'release-manifest.json', 'checksums.sha256'}
        for name in names | archive_names:
            src = SRC / name
            dst = self.C / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        if not self.full_release:
            write_small_release(self.C, manifest)

    def assert_full_release(self):
        original = json.loads((SRC / 'release-manifest.json').read_text())['files']
        cloned = json.loads((self.C / 'release-manifest.json').read_text())['files']
        self.assertCountEqual([row['path'] for row in original], [row['path'] for row in cloned])
        for row in original:
            self.assertTrue((self.C / row['path']).is_file(), row['path'])

    def test_small_release(self):
        import export_release
        import host_detect
        import verify_release

        _, preview = self.bootstrap()
        self.assertEqual('PREVIEW', preview['status'], preview)
        self.assertFalse(preview.get('reasons'))
        package = self.base / 'export'
        export_release.export(self.C, package)
        result = verify_release.verify(package)
        self.assertEqual('PASS', result['status'], result)
        rows = json.loads((package / 'release-manifest.json').read_text())['files']
        self.assertLessEqual(set(host_detect.COMPONENTS) | {'planning'}, {row['component'] for row in rows})
        skills = {Path(row['path']).parent for row in rows if row['path'].startswith('skills/')
                  and row['path'].endswith('/SKILL.md')}
        aliases = json.loads((package / 'provenance/source-map.json').read_text())['aliases']
        self.assertTrue(any(len(skill.parts) == 3 and any(a['target'] == str(skill) for a in aliases)
                            for skill in skills))
        self.assertTrue(any(len(skill.parts) == 2 for skill in skills))
        original = json.loads((SRC / 'release-manifest.json').read_text())['files']
        for row in original:
            name = row['path']
            if name.startswith(('tools/', 'runtime/storage/deploy')):
                self.assertEqual((SRC / name).read_bytes(), (package / name).read_bytes(), name)
        folders = {Path(row['path']).parts[0] for row in rows if '/' in row['path']}
        self.assertLessEqual({'tools', 'rules', 'ai-factory', 'provenance', 'adapters', 'skills', 'runtime'}, folders)
        if os.environ.get('AI_FACTORY_WRITE_TABLE') == 'full':
            self.assert_full_release()
        else:
            self.assertLess(len(rows), len(original) // 2)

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
                    out[rel] = (False, hashlib.sha256(Path(p).read_bytes()).hexdigest())
        return out

    def test_preview_writes_nothing(self):
        from storage_source import FOLDER, SOURCE
        manifest = FOLDER / 'release-manifest.json'
        if (SOURCE / manifest).is_file():
            self.assertEqual((self.C / manifest).read_bytes(), (SOURCE / manifest).read_bytes())
        (self.C / '.env').write_text('KIT=' + str(self.K) + '\n')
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

    def in_process(self):
        sys.path[:0] = [p for p in (str(REPO / 'tools'),) if p not in sys.path]
        import bootstrap_host
        return bootstrap_host, SimpleNamespace(home=self.H, kit=self.K, source=self.C, python=sys.executable, agents=None)

    def test_reasons_name_the_module_they_concern(self):
        host, args = self.in_process()
        (self.H / '.claude/skills').mkdir(parents=True)
        (self.H / '.claude/CLAUDE.md').write_text('mine')
        (self.H / '.codex').mkdir()
        (self.H / '.codex/AGENTS.override.md').write_text('mine')
        reasons, state = host.preflight(args)
        self.assertEqual(('fresh', {'instructions', 'skills'}), (state, {getattr(r, 'module', None) for r in reasons}), reasons)
        self.assertEqual(3, len(reasons), reasons)
        _, preview = self.bootstrap()  # phase1 still refuses on every one of them
        self.assertEqual(('BLOCKED', list(reasons)), (preview['status'], preview['reasons']))
        self.H.chmod(0o777)
        self.assertIn(None, {getattr(r, 'module', None) for r in host.preflight(args)[0]})
        self.H.chmod(0o755)

    def test_selected_steps_only(self):
        """Unselected steps are saved as SKIPPED and an ordinary run finishes the rest."""
        host, args = self.in_process()
        (self.H / '.claude').mkdir()
        (self.H / '.claude/CLAUDE.md').write_text('mine')
        released = []
        def export():
            released.append(self.base / 'fixed'); host.export_release.export(self.C, released[0]); return released[0]
        out, _ = host.run_steps(args, host.collect_inputs(args), host.selection(self.K), ('export', 'install', 'python'), export)
        self.assertEqual('APPLIED', out['status'], out)
        steps = self.run_record()['steps']
        self.assertEqual({'export': 'DONE', 'install': 'DONE', 'python': 'DONE', 'seed': 'SKIPPED', 'skills': 'SKIPPED',
                          'agents': 'SKIPPED', 'routing': 'SKIPPED'}, steps)
        self.assertEqual(str(released[0]), self.run_record()['package'])
        self.assertEqual('mine', (self.H / '.claude/CLAUDE.md').read_text())
        self.assertFalse((self.H / '.agents').exists())
        (self.H / '.claude/CLAUDE.md').unlink()
        rc, out = self.preview_then_apply()
        self.assertEqual(('APPLIED', 'NOOP', 'DONE'), (out['status'], out['steps']['install'], out['steps']['seed']), out)

    # slow test
    @full_release  # Exercise a complete install and its no-op.
    def test_fresh_apply_then_second_run_noop(self):
        self.assert_full_release()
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
        self.assertTrue(record2['history'][-1]['changed'])
        self.assertFalse(record2['changed'])
        # Further unchanged runs do not push the run that changed something out of history.
        for _ in range(2):
            rc, out = self.preview_then_apply()
            self.assertEqual(out['status'], 'NOOP')
        record3 = json.loads((self.K / '.ai-factory-state' / 'bootstrap-run.json').read_text())
        self.assertEqual(record2['history'], record3['history'])

    def test_resumed_update_stays_in_history_after_noop_runs(self):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.bump_release()
        # The update committed, but the run died before its result and later steps were saved.
        self.interrupted_apply(lambda kind, p: kind == 'returned', match=self.registered_update)
        current = json.loads((self.K / '.ai-factory-state' / 'instruction-current.json').read_text())['id']
        for _ in range(3):
            rc, out = self.preview_then_apply()
            self.assertIn(out['status'], ('APPLIED', 'NOOP'), out)
        record = self.run_record()
        kept = [h['children'].get('install', {}).get('transaction') for h in record['history']]
        self.assertIn(current, kept, record)

    def test_update_saved_then_run_died_stays_in_history(self):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.bump_release()
        _, preview = self.bootstrap()
        pid = os.fork()
        if pid == 0:
            try:
                sys.path[:0] = [str(REPO / 'tools'), str(REPO / 'runtime' / 'onboarding')]
                import bootstrap_host as bh
                bh.STEP_FUNCS['python'] = lambda a, ctx: os._exit(0)  # dies right after install DONE is saved
                bh.main(['phase1', '--home', str(self.H), '--kit', str(self.K), '--source', str(self.C),
                         '--python', sys.executable, '--apply', '--preview-id', preview['preview_id'],
                         '--exclusive-window'])
            finally:
                os._exit(3)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(0, os.waitstatus_to_exitcode(status))
        updated = self.run_record()['children']['install']['transaction']
        self.assertTrue(updated)
        for _ in range(2):
            rc, out = self.preview_then_apply()
            self.assertEqual(out['status'], 'NOOP', out)
        kept = [h['children'].get('install', {}).get('transaction') for h in self.run_record()['history']]
        self.assertIn(updated, kept)

    @full_release  # Reinstall after rolling back the entire payload.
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


    def interrupted_apply(self, stop, seed=False, match=None):
        """Apply phase1 in a forked child whose kit install dies (os._exit(0), no cleanup) where stop(kind, path) returns True."""
        _, preview = self.bootstrap()
        pid = os.fork()
        if pid == 0:
            try:
                from unittest import mock
                sys.path[:0] = [str(REPO / 'tools'), str(REPO / 'runtime' / 'onboarding')]
                import bootstrap_host as bh
                km = bh.kit
                original_run = bh.run_child

                def run_child(argv, home, extra_env=None):
                    names = [str(x) for x in argv]
                    if match is not None:
                        wanted = match(names)
                    else:
                        wanted = (names[1:2] == ['update'] and '--instruction-spec' in names) if seed else names[1:2] == ['install']
                    if wanted and '--execute' in names:
                        # Same environment the real child gets.
                        os.environ['HOME'] = str(home)
                        os.environ.update(extra_env or {})
                        oa, orn, orep = km.atomic, km.rename_exclusive, os.replace

                        def atomic(p, *a, **kw):
                            r = oa(p, *a, **kw)
                            if stop('atomic', Path(p)):
                                os._exit(0)
                            return r

                        def rename(s, d):
                            r = orn(s, d)
                            if stop('rename', Path(d)):
                                os._exit(0)
                            return r

                        def replace(s, d):
                            if stop('before-replace', Path(d)): os._exit(0)
                            r = orep(s, d)
                            if stop('after-replace', Path(d)): os._exit(0)
                            return r

                        with mock.patch.object(km, 'atomic', atomic), \
                                mock.patch.object(km, 'rename_exclusive', rename), \
                                mock.patch('os.replace', replace), \
                                mock.patch.object(sys, 'argv', ['kit.py'] + names[1:]):
                            km.main()
                        if stop('returned', None):
                            os._exit(0)
                        os._exit(5)
                    return original_run(argv, home, extra_env)

                with mock.patch.object(bh, 'run_child', run_child):
                    bh.main(['phase1', '--home', str(self.H), '--kit', str(self.K),
                             '--source', str(self.C), '--python', sys.executable,
                             '--apply', '--preview-id', preview['preview_id'],
                             '--exclusive-window'])
            finally:
                os._exit(3)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(0, os.waitstatus_to_exitcode(status))

    def record_points(self, match=None, seed=False):
        """Run the child once without stopping and return its write events as (kind, path) pairs."""
        log = self.base / 'points.log'
        def record(kind, p):
            if kind == 'returned':
                return True
            with open(log, 'a') as f:
                f.write(json.dumps([kind, str(p)]) + '\n')
            return False
        self.interrupted_apply(record, seed=seed, match=match)
        points = [tuple(json.loads(line)) for line in log.read_text().splitlines()]
        log.unlink()
        return points

    def control_points(self, points):
        """First and last write of each kind (kind, folder role); payload writes repeat per file. Then the lost result."""
        def role(p):
            p = Path(p)
            if p.is_relative_to(self.K) and not p.is_relative_to(self.K / '.ai-factory-state'):
                return 'payload'
            return str(p.parent.relative_to(self.base)) if p.is_relative_to(self.base) else str(p.parent)
        first, last = {}, {}
        for i, (kind, p) in enumerate(points):
            if kind == 'after-replace':
                continue
            key = (kind, role(p), Path(p).name if role(p) != 'payload' and not Path(p).parent.name.endswith(('receipts', 'objects', 'instruction-updates')) else '')
            first.setdefault(key, i); last[key] = i
        if os.environ.get('AI_FACTORY_WRITE_TABLE') == 'full':
            return sorted(set(first.values()) | set(last.values())) + [len(points)]
        # Default: four first-of-kind writes spread over the transaction, then the lost result.
        kinds = sorted(first.values())
        step = max(1, len(kinds) // 4)
        return kinds[::step][:4] + [len(points)]

    def leftovers(self):
        """'.kit-*' temporaries under the kit and the home's managed folders."""
        found = []
        for top in (self.K, self.H / '.agents', self.H / '.claude', self.H / '.codex'):
            if top.exists():
                found += [str(p) for p in top.rglob('.kit-*')]
        return found

    def write_point_table(self, name, prepare, match=None, seed=False):
        """Stop the child at each control write in a fresh fixture, then require one ordinary run to finish.

        The default run takes four first-of-kind writes and the lost result per child (about 5 minutes in all);
        AI_FACTORY_WRITE_TABLE=full takes the first and last write of every kind (about 21 minutes).
        """
        prepare()
        points = self.record_points(match=match, seed=seed)
        chosen = self.control_points(points)
        print(name, len(points), 'writes,', len(chosen), 'points', file=sys.stderr)
        for n in chosen:
            with self.subTest(child=name, point=n, write=(points[n] if n < len(points) else 'result')):
                self.setUp()
                prepare()
                self.interrupted_apply(self.nth(n), seed=seed, match=match)
                state = self.K / '.ai-factory-state'
                marker = state / ('pending.json' if name == 'install' else 'instruction-update-pending.json')
                interrupted = json.loads(marker.read_text())['id'] if marker.exists() else None
                pending = {json.loads((state / m).read_text())['id'] for m in ('pending.json', 'instruction-update-pending.json')
                           if (state / m).exists()}
                kept = self.receipts(state)
                temps = self.leftovers()
                rc, preview = self.bootstrap()
                if preview['status'] == 'BLOCKED':
                    # The documented manual step: the refusal names each temporary by its exact path; the owner
                    # removes exactly those. Any other refusal is a failure.
                    reasons = preview.get('reasons', [])
                    named = set()
                    for r in reasons:
                        # Each reason lists whole paths after ': ' (kit-relative or absolute); the only other
                        # reason is the kit-state consequence of them.
                        if r == 'kit root is neither fresh nor installed':
                            continue
                        self.assertIn(': ', r, preview)
                        for entry in r.split(': ', 1)[1].split(', '):
                            named.add(str(Path(entry) if Path(entry).is_absolute() else self.K / entry))
                    self.assertTrue(named, preview)
                    self.assertLessEqual(named, set(temps), preview)
                    for t in sorted(named):
                        os.unlink(t)
                rc, out = self.preview_then_apply()
                self.assertEqual(out['status'], 'APPLIED', out)
                for m in ('pending.json', 'instruction-update-pending.json'):
                    self.assertFalse((state / m).exists(), m)
                self.assertEqual([], self.leftovers())
                after = self.receipts(state)
                for key, raw in kept.items():
                    self.assertIn(key, after)
                    if key[1] not in pending:
                        self.assertEqual(raw, after[key], key)  # immutable history
                    else:
                        # A pending receipt records its rollback: still a valid receipt of the same transaction.
                        if str(REPO / 'tools') not in sys.path:
                            sys.path.insert(0, str(REPO / 'tools'))
                        import kit
                        rec = kit.read_tx(state / key[0] / (key[1] + '.json'))
                        self.assertEqual(key[1], rec['id'])
                        self.assertEqual(json.loads(raw)['plan'], rec['plan'])
                        self.assertEqual('ROLLED_BACK', rec['status'], key)
                record = self.run_record()
                rows = record['children'].get('recovered', [])
                ids = [r['transaction'] for r in rows]
                self.assertEqual(len(ids), len(set(ids)), ids)
                if interrupted is not None:
                    self.assertEqual(1, ids.count(interrupted), rows)
                    self.assertIn(('instruction-updates' if name != 'install' else 'receipts', interrupted), after)
                if n == len(points):
                    step = 'seed' if name == 'seed' else 'install'
                    pointer = (json.loads((state / 'installed.json').read_text())['latest'] if name == 'install'
                               else json.loads((state / 'instruction-current.json').read_text())['id'])
                    self.assertEqual(pointer, record['children'][step]['transaction'], record)
                    rc, again = self.preview_then_apply()
                    self.assertEqual(again['status'], 'NOOP', again)

    @staticmethod
    def receipts(state):
        """Kit and instruction receipts by (folder, id), with their bytes."""
        out = {}
        for folder in ('receipts', 'instruction-updates'):
            if (state / folder).exists():
                for p in (state / folder).glob('*.json'):
                    out[(folder, p.stem)] = p.read_bytes()
        return out

    @staticmethod
    def nth(n):
        seen = []
        def stop(kind, p):
            if kind == 'returned':
                return len(seen) == n
            seen.append(1)
            return len(seen) == n + 1
        return stop

    def first(self, kind, test):
        """Stop function that fires once, on the first call where kind matches and test(path) is true."""
        fired = []

        def stop(kind_arg, path):
            if fired:
                return False
            if kind_arg == kind and test(path):
                fired.append(True)
                return True
            return False

        return stop

    def test_stop_after_receipt_before_marker(self):
        self.interrupted_apply(self.first('atomic', lambda p: p.parent.name == 'receipts'))
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertIn(out['steps']['install'], ('DONE', 'NOOP'))

    def test_stop_after_pending_marker(self):
        self.interrupted_apply(self.first('atomic', lambda p: p.name == 'pending.json'))
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertIn(out['steps']['install'], ('DONE', 'NOOP'))

    @full_release  # Recover the interrupted install with a full-size receipt.
    def test_stop_after_first_payload_file(self):
        self.interrupted_apply(self.first('rename', lambda p: True))
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertIn(out['steps']['install'], ('DONE', 'NOOP'))

    def test_stop_after_installed_record(self):
        self.interrupted_apply(self.first('atomic', lambda p: p.name == 'installed.json'))
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertIn(out['steps']['install'], ('DONE', 'NOOP'))

    def test_stop_after_commit_before_marker_removal(self):
        seen = []

        def stop(kind, path):
            if kind == 'atomic' and path.name == 'installed.json':
                seen.append(True)
                return False
            if kind == 'atomic' and path.parent.name == 'receipts' and seen:
                return True
            return False

        self.interrupted_apply(stop)
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertIn(out['steps']['install'], ('DONE', 'NOOP'))

    def test_stop_after_child_returned(self):
        stop = lambda kind, p: kind == 'returned'
        self.interrupted_apply(stop)
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertEqual(out['steps']['install'], 'DONE')
        record = json.loads((self.K / '.ai-factory-state' / 'bootstrap-run.json').read_text())
        install = record['history'][-1]['children']['install'] if 'install' not in record['children'] else record['children']['install']
        latest = json.loads((self.K / '.ai-factory-state' / 'installed.json').read_text())['latest']
        self.assertEqual(install['transaction'], latest)

    def test_temporary_bytes_before_replace_blocked_then_completed(self):
        stop = self.first('before-replace', lambda p: p.name == 'pending.json')
        self.interrupted_apply(stop)
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED', out)
        temps = sorted((self.K / '.ai-factory-state').glob('.kit-*'))
        self.assertTrue(temps)
        self.assertIn(temps[0].name, json.dumps(out))
        for t in temps:
            t.unlink()
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)

    @full_release  # The planted file must be inside a payload folder (docs/).
    def test_unrelated_file_blocks_recovery(self):
        self.interrupted_apply(self.first('atomic', lambda p: p.name == 'pending.json'))
        (self.K / 'docs').mkdir(exist_ok=True)
        (self.K / 'docs' / 'planted.txt').write_text('x')
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED', out)

    def test_first_receipt_temporary_blocked_then_clean_completes(self):
        self.interrupted_apply(self.first('before-replace',
                                          lambda p: p.parent.name == 'receipts'))
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        temps = sorted((self.K / '.ai-factory-state' / 'receipts').glob('.kit-*'))
        self.assertTrue(temps)
        self.assertIn(temps[0].name, json.dumps(out))
        for t in temps:
            t.unlink()
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertEqual(out['steps']['install'], 'DONE')

    def test_two_stops_before_marker_then_completes(self):
        for _ in range(2):
            self.interrupted_apply(self.first('atomic',
                                              lambda p: p.parent.name == 'receipts'))
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertEqual(out['steps']['install'], 'DONE')

    def test_interrupted_rollback_marker_is_cleared(self):
        self.interrupted_apply(self.first('atomic',
                                          lambda p: p.name == 'pending.json'))
        # Roll the pending transaction back in-process and die after the
        # ROLLED_BACK receipt is written, before the marker is removed.
        pid = os.fork()
        if pid == 0:
            try:
                from unittest import mock
                sys.path[:0] = [str(REPO / 'tools'),
                                str(REPO / 'runtime' / 'onboarding')]
                import kit as km
                ident = km.pending(self.K)
                oa = km.atomic

                def atomic(p, *a, **kw):
                    r = oa(p, *a, **kw)
                    if (Path(p).parent.name == 'receipts'
                            and km.read_tx(Path(p))['status'] == 'ROLLED_BACK'):
                        os._exit(0)
                    return r

                with mock.patch.object(km, 'atomic', atomic):
                    plan = km.rollback_plan(self.K, ident)
                    km.rollback(self.K, ident, plan.get('plan_id'))
            finally:
                os._exit(3)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(0, os.waitstatus_to_exitcode(status))

        self.assertTrue((self.K / '.ai-factory-state' / 'pending.json').exists())
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertFalse((self.K / '.ai-factory-state' / 'pending.json').exists())

    def test_unrecorded_stage_named_in_refusal(self):
        self.interrupted_apply(self.first('rename', lambda p: True))
        record = json.loads((self.K / '.ai-factory-state'
                             / 'bootstrap-run.json').read_text())
        self.assertIsInstance(record, dict)
        published = [f for f in sorted(self.K.rglob('*'))
                     if f.is_file() and '.ai-factory-state' not in f.relative_to(self.K).parts]
        self.assertTrue(published)
        stray = published[0].parent / '.kit-stray'
        stray.write_text('x')
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertIn('.kit-stray', json.dumps(out))


    def seed_recovers(self, stop):
        self.interrupted_apply(stop, seed=True)
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertEqual(out['steps']['seed'], 'DONE')
        self.assertFalse((self.K / '.ai-factory-state'
                          / 'instruction-update-pending.json').exists())
        self.assertFalse((self.K / '.ai-factory-state' / 'pending.json').exists())
        return out

    def test_seed_stop_after_receipt_before_marker(self):
        self.seed_recovers(self.first('atomic',
                                      lambda p: p.parent.name
                                      == 'instruction-updates'))

    def test_seed_stop_after_marker(self):
        self.seed_recovers(self.first('atomic',
                                      lambda p: p.name
                                      == 'instruction-update-pending.json'))

    def test_seed_stop_after_first_publication(self):
        self.seed_recovers(self.first('rename', lambda p: True))

    def test_seed_stop_after_current_record(self):
        self.seed_recovers(self.first('rename',
                                      lambda p: p.name == 'instruction-current.json'))

    def test_seed_stop_after_commit_before_marker_removal(self):
        seen = []

        def stop(kind, path):
            if kind == 'rename' and path.name == 'instruction-current.json':
                seen.append(True)
                return False
            if kind == 'atomic' and path.parent.name == 'instruction-updates':
                return bool(seen)
            return False

        self.seed_recovers(stop)

    def test_seed_stop_after_child_returned(self):
        out = self.seed_recovers(lambda kind, p: kind == 'returned')
        record = json.loads((self.K / '.ai-factory-state'
                             / 'bootstrap-run.json').read_text())
        seed = (record['children']['seed'] if 'seed' in record['children']
                else record['history'][-1]['children']['seed'])
        current = json.loads((self.K / '.ai-factory-state'
                              / 'instruction-current.json').read_text())
        self.assertEqual(seed['transaction'], current['id'])


    def test_seed_stop_after_agents_entry_published(self):
        self.seed_recovers(self.first('rename', lambda p: p.name == 'AGENTS.md' and p.parent.name == '.agents'))

    def test_seed_stop_after_claude_entry_published(self):
        self.seed_recovers(self.first('rename', lambda p: p.name == 'CLAUDE.md'))

    def test_seed_interrupted_rollback_marker_is_cleared(self):
        self.interrupted_apply(self.first('atomic', lambda p: p.name == 'instruction-update-pending.json'), seed=True)
        pid = os.fork()
        if pid == 0:
            try:
                from unittest import mock
                sys.path[:0] = [str(REPO / 'tools'), str(REPO / 'runtime' / 'onboarding')]
                os.environ['HOME'] = str(self.H)
                os.environ['CODEX_HOME'] = str(self.H / '.codex')
                import kit as km
                import instruction_update as iu
                ident = json.loads((self.K / '.ai-factory-state' / 'instruction-update-pending.json').read_text())['id']
                plan = iu.rollback_plan(km, self.K, ident)
                with mock.patch.object(iu, 'clear_pending', lambda *a, **kw: os._exit(0)):
                    iu.rollback(km, self.K, ident, plan['plan_id'], True)
            finally:
                os._exit(3)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(0, os.waitstatus_to_exitcode(status))
        self.assertTrue((self.K / '.ai-factory-state' / 'instruction-update-pending.json').exists())
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertFalse((self.K / '.ai-factory-state' / 'instruction-update-pending.json').exists())

    def test_seed_unrecorded_owner_stage_named_then_completes(self):
        seen = []

        def stop(kind, p):
            if kind == 'atomic' and p is not None and p.name == 'instruction-update-pending.json':
                seen.append(1)
                return False
            return bool(seen) and kind == 'before-replace' and p is not None and p.parent.name == 'instruction-updates'

        self.interrupted_apply(stop, seed=True)
        owner_dir = self.H / '.agents' / '.ai-factory-instructions'
        stages = sorted(owner_dir.glob('.kit-*'))
        temps = sorted((self.K / '.ai-factory-state' / 'instruction-updates').glob('.kit-*'))
        self.assertTrue(stages)
        self.assertTrue(temps)
        journal = (self.K / '.ai-factory-state' / 'bootstrap-run.json').read_bytes()
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED')
        self.assertEqual(journal, (self.K / '.ai-factory-state' / 'bootstrap-run.json').read_bytes())
        text = json.dumps(out)
        for f in stages + temps:
            self.assertIn(f.name, text)
        self.assertTrue(stages[0].exists())
        for f in stages + temps:
            f.unlink()
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)


    def test_seed_stop_after_codex_entry_replaced(self):
        # The seed replaces an empty Codex entry in place (no creation record); a death right
        # after that replace must still recover, through the exact planned after signature.
        codex = self.H / '.codex'
        codex.mkdir()
        entry = codex / 'AGENTS.md'
        entry.touch()
        os.chmod(entry, 0o600)
        self.seed_recovers(self.first('after-replace', lambda p: p == entry))
        self.assertTrue(entry.read_text())

    def test_installed_kit_temporary_refused_at_preview(self):
        # An ordinary update of an installed kit that died before its first receipt rename
        # leaves a receipt temporary; preview must refuse before any write, naming it.
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        temp = self.K / '.ai-factory-state' / 'receipts' / '.kit-interrupted'
        temp.write_text('{}')
        journal = (self.K / '.ai-factory-state' / 'bootstrap-run.json').read_bytes()
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertIn(temp.name, json.dumps(out))
        self.assertEqual(journal, (self.K / '.ai-factory-state' / 'bootstrap-run.json').read_bytes())
        temp.unlink()
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'NOOP', out)


    def run_record(self):
        return json.loads((self.K / '.ai-factory-state' / 'bootstrap-run.json').read_text())

    def write_run_record(self, record):
        path = self.K / '.ai-factory-state' / 'bootstrap-run.json'
        path.write_text(json.dumps(record))
        os.chmod(path, 0o600)

    def test_pending_kit_transaction_with_other_plan_id_is_not_rolled_back(self):
        # The pending receipt's plan id must be one this run recorded; a changed saved plan id
        # (another run's transaction) is refused without a rollback.
        self.interrupted_apply(self.first('atomic', lambda p: p.name == 'pending.json'))
        record = self.run_record()
        record['children']['install']['plan_id'] = '0' * 64
        self.write_run_record(record)
        receipts = self.K / '.ai-factory-state' / 'receipts'
        before = {f.name: f.read_bytes() for f in receipts.glob('*.json')}
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertEqual(out.get('step'), 'install', out)
        self.assertIn('not started by this run', out['reason'])
        self.assertEqual(before, {f.name: f.read_bytes() for f in receipts.glob('*.json')})
        self.assertTrue((self.K / '.ai-factory-state' / 'pending.json').exists())

    def test_pending_kit_transaction_in_saved_baseline_is_refused(self):
        # A pending transaction already present when the attempt saved its baseline is not new.
        self.interrupted_apply(self.first('atomic', lambda p: p.name == 'pending.json'))
        record = self.run_record()
        receipts = self.K / '.ai-factory-state' / 'receipts'
        record['children']['install']['baseline'] = sorted(f.stem for f in receipts.glob('*.json'))
        self.write_run_record(record)
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertIn('not started by this run', out['reason'])
        self.assertTrue((self.K / '.ai-factory-state' / 'pending.json').exists())

    def test_pin_changed_outside_unfinished_run_blocked(self):
        self.interrupted_apply(self.first('atomic', lambda p: p.name == 'pending.json'))
        host = self.K / '.ai-factory-state' / 'host.json'
        self.assertFalse(host.exists())
        host.write_text(json.dumps({'schema': 1, 'python': {
            'path': '/elsewhere/python3', 'resolved': '/elsewhere/python3',
            'sha256': '1' * 64, 'approved_at': '2026-01-01T00:00:00Z'}}))
        os.chmod(host, 0o600)
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertTrue(any('pin changed outside this run' in r for r in out['reasons']), out)

    def test_run_record_with_unknown_step_value_blocked(self):
        self.interrupted_apply(self.first('atomic', lambda p: p.name == 'pending.json'))
        record = self.run_record()
        record['steps']['install'] = 'MAYBE'
        self.write_run_record(record)
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertIn('invalid run record', out['reasons'])

    def test_kit_temporary_named_while_instruction_marker_present(self):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        temp = self.K / '.ai-factory-state' / 'receipts' / '.kit-delegated'
        temp.write_text('{}')
        marker = self.K / '.ai-factory-state' / 'instruction-update-pending.json'
        marker.write_text('{}')
        os.chmod(marker, 0o600)
        journal = (self.K / '.ai-factory-state' / 'bootstrap-run.json').read_bytes()
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertIn(temp.name, json.dumps(out))
        self.assertEqual(journal, (self.K / '.ai-factory-state' / 'bootstrap-run.json').read_bytes())


    def bump_release(self):
        """Change README.md in the fixture clone and its manifest and checksum rows (a new release)."""
        readme = self.C / 'README.md'
        readme.write_text(readme.read_text() + '\nFixture release change.\n')
        sha = lambda f: hashlib.sha256(f.read_bytes()).hexdigest()
        mpath = self.C / 'release-manifest.json'
        manifest = json.loads(mpath.read_text())
        for e in manifest['files']:
            if e['path'] == 'README.md':
                e['sha256'] = sha(readme)
        mpath.write_text(json.dumps(manifest, indent=2) + '\n')
        sums = self.C / 'checksums.sha256'
        rows = []
        for line in sums.read_text().splitlines():
            digest, name = line.split('  ', 1)
            if name in ('README.md', 'release-manifest.json'):
                digest = sha(self.C / name)
            rows.append(digest + '  ' + name)
        sums.write_text('\n'.join(rows) + '\n')

    @staticmethod
    def registered_update(names):
        return names[1:2] == ['update'] and '--instruction-spec' not in names

    def registered_update_recovers(self, stop):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.bump_release()
        self.interrupted_apply(stop, match=self.registered_update)
        rc, preview = self.bootstrap()
        self.assertEqual(preview['status'], 'PREVIEW', preview)
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertFalse((self.K / '.ai-factory-state' / 'pending.json').exists())
        self.assertFalse((self.K / '.ai-factory-state' / 'instruction-update-pending.json').exists())
        self.assertIn('Fixture release change.', (self.K / 'README.md').read_text())
        return self.run_record()

    def test_registered_update_stop_after_outer_marker(self):
        record = self.registered_update_recovers(
            self.first('atomic', lambda p: p.name == 'instruction-update-pending.json'))
        self.assertTrue(any(r['step'] == 'install' for r in record['children'].get('recovered', [])), record)

    def test_registered_update_stop_after_delegated_kit_marker(self):
        record = self.registered_update_recovers(self.first('atomic', lambda p: p.name == 'pending.json'))
        self.assertTrue(any(r['step'] == 'install' for r in record['children'].get('recovered', [])), record)

    def test_registered_update_lost_result_records_commit(self):
        record = self.registered_update_recovers(self.first('returned', lambda p: True))
        current = json.loads((self.K / '.ai-factory-state' / 'instruction-current.json').read_text())
        self.assertEqual(record['children']['install']['transaction'], current['id'])

    @staticmethod
    def receipt_stop(folder, test):
        """Stop right after a receipt in folder is saved whose content passes test."""
        def stop(kind, p):
            if kind != 'atomic' or p is None or p.parent.name != folder or p.suffix != '.json':
                return False
            try:
                return test(json.loads(p.read_text()))
            except (OSError, ValueError):
                return False
        return stop

    def test_registered_update_stop_after_delegating(self):
        record = self.registered_update_recovers(
            self.receipt_stop('instruction-updates', lambda r: r.get('status') == 'DELEGATING'))
        self.assertTrue(any(r['step'] == 'install' for r in record['children'].get('recovered', [])), record)

    def test_registered_update_stop_after_delegated_backup_object(self):
        record = self.registered_update_recovers(self.first('atomic', lambda p: p.parent.name == 'objects'))
        self.assertTrue(any(r['step'] == 'install' for r in record['children'].get('recovered', [])), record)

    def test_registered_update_stop_after_zero_progress_kit_receipt(self):
        record = self.registered_update_recovers(self.receipt_stop(
            'receipts', lambda r: r.get('status') == 'APPLYING' and r.get('applied') == []))
        self.assertTrue(any(r['step'] == 'install' for r in record['children'].get('recovered', [])), record)

    def test_registered_update_interrupted_recovery_resumes(self):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.bump_release()
        self.interrupted_apply(self.receipt_stop(
            'receipts', lambda r: r.get('status') == 'APPLYING' and r.get('applied') == []),
            match=self.registered_update)
        self.interrupted_apply(self.receipt_stop('instruction-updates', lambda r: r.get('status') == 'RESTORED'),
                               match=lambda names: names[1:2] == ['rollback'])
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertFalse((self.K / '.ai-factory-state' / 'instruction-update-pending.json').exists())
        self.assertIn('Fixture release change.', (self.K / 'README.md').read_text())

    def test_write_point_table_first_install(self):
        self.write_point_table('install', lambda: None)

    def test_write_point_table_first_seed(self):
        self.write_point_table('seed', lambda: None, seed=True)

    def test_write_point_table_registered_update(self):
        def prepare():
            rc, out = self.preview_then_apply()
            self.assertEqual(out['status'], 'APPLIED', out)
            self.bump_release()
        self.write_point_table('update', prepare, match=self.registered_update)

    def seed_stage_stop(self, target):
        """Stop the first seed right after the receipt recording target's creation stage is saved."""
        def stop(kind, p):
            if kind != 'atomic' or p is None or p.parent.name != 'instruction-updates':
                return False
            try:
                creations = json.loads(p.read_text()).get('creations', {})
            except (OSError, ValueError):
                return False
            return any(Path(name).name == target for name in creations)
        return stop

    def test_seed_stop_before_registration_rename_recovers(self):
        self.seed_recovers(self.seed_stage_stop('instruction-registration.json'))

    def test_seed_stop_before_current_rename_recovers(self):
        self.seed_recovers(self.seed_stage_stop('instruction-current.json'))


    def test_orphan_home_stage_refused_at_preview(self):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        orphan = self.H / '.claude' / '.kit-orphan'
        orphan.mkdir()
        journal = (self.K / '.ai-factory-state' / 'bootstrap-run.json').read_bytes()
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertIn(orphan.name, json.dumps(out))
        self.assertEqual(journal, (self.K / '.ai-factory-state' / 'bootstrap-run.json').read_bytes())
        orphan.rmdir()
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'NOOP', out)

    def test_recorded_link_stage_is_admitted_and_resumed(self):
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        owned = json.loads((self.K / '.ai-factory-state' / 'bootstrap-owned.json').read_text())['objects']
        link = self.H / '.claude' / 'skills'
        stage = link.parent / owned[str(link)]['stage']
        os.rename(link, stage)
        rc, out = self.preview_then_apply()
        self.assertEqual(out['status'], 'APPLIED', out)
        self.assertTrue(link.is_symlink())
        self.assertFalse(os.path.lexists(stage))

    def test_agents_input_inside_managed_home_folder_blocked(self):
        agents = self.make_agents()
        inner = self.H / '.claude' / 'my-agents'
        inner.parent.mkdir(parents=True)
        shutil.move(str(agents), str(inner))
        rc, out = self.bootstrap(agents=inner)
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertTrue(any('agents input overlaps home/.claude' in r for r in out['reasons']), out)


    def test_kit_inside_agents_input_blocked_before_writes(self):
        agents = self.make_agents()
        self.K = agents / 'child-kit'
        rc, out = self.bootstrap(agents=agents)
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertTrue(any('agents input overlaps the kit' in r for r in out['reasons']), out)
        self.assertFalse(self.K.exists())
        self.assertEqual(sorted(os.listdir(agents)),
                         ['SHA256SUMS', 'gate-reviewer.md', 'log-reader.md', 'spec-author.md'])

    def test_agents_input_case_alias_of_managed_folder_blocked(self):
        (self.H / '.agents').mkdir()
        alias = self.H / '.AGENTS'
        if not alias.exists() or not os.path.samefile(alias, self.H / '.agents'):
            self.skipTest('case-sensitive volume')
        agents = self.make_agents()
        inner = alias / 'private-agents'
        shutil.move(str(agents), str(inner))
        rc, out = self.bootstrap(agents=inner)
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertTrue(any('agents input overlaps home/.agents' in r for r in out['reasons']), out)
        self.assertFalse(self.K.exists())

    def test_nested_orphan_on_fresh_home_refused(self):
        orphan = self.H / '.claude' / 'agents' / '.kit-orphan'
        orphan.parent.mkdir(parents=True)
        orphan.write_text('x')
        rc, out = self.bootstrap()
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertIn(orphan.name, json.dumps(out))
        self.assertFalse(self.K.exists())


    def test_export_base_inside_agents_input_blocked(self):
        agents = self.make_agents()
        env = dict(os.environ)
        cmd = [sys.executable, '-B', str(REPO / 'tools' / 'bootstrap_host.py'),
               'phase1', '--home', str(self.H), '--kit', str(self.K),
               '--source', str(self.C), '--python', sys.executable, '--agents', str(agents)]
        env['TMPDIR'] = str(agents)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(REPO))
        out = json.loads(proc.stdout)
        self.assertEqual(out['status'], 'BLOCKED', out)
        self.assertTrue(any('inside the agents input' in r for r in out['reasons']), out)
        self.assertFalse(self.K.exists())
        self.assertEqual(sorted(os.listdir(agents)),
                         ['SHA256SUMS', 'gate-reviewer.md', 'log-reader.md', 'spec-author.md'])


if __name__ == '__main__':
    unittest.main()
