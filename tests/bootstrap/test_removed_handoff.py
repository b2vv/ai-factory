"""The native handoff was removed (T52): a kit that has it installed updates, rolls back, and is refused while a hook
still runs a script the update deletes.

AI_FACTORY_HANDOFF_RELEASE names a real exported release that still has the handoff; without it the old release is this
one plus the handoff files.
"""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import bootstrap_host as host  # noqa: E402
import export_release  # noqa: E402
import projects as P  # noqa: E402
kit = host.kit

NATIVE, GUARD, LEGACY = 'runtime/session-size/native.py', 'runtime/session-size/session_guard.py', 'runtime/legacy/session-size/session_guard.py'
HOOK_FILES = ('.claude/settings.json', '.codex/hooks.json')


def bootstrap_fixture():
    spec = importlib.util.spec_from_file_location('_removed_handoff_fixture', Path(__file__).with_name('test_bootstrap_host.py'))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module.BootstrapHostTests('test_preview_writes_nothing')


def hooks(*commands):
    """A hooks file with one group per command; None is the empty group that keeps the position of a removed one."""
    return {'hooks': {'Stop': [{'hooks': [] if c is None else [{'type': 'command', 'command': c}]} for c in commands]}}


class Base(unittest.TestCase):
    def private(self, path, data):
        for parent in reversed(path.relative_to(self.base).parents):
            (self.base / parent).mkdir(mode=0o700, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data)); path.chmod(0o600)
        return path

    def files(self):
        return {str(p): p.read_bytes() for top in (self.home, self.root) for p in top.rglob('*') if p.is_file() and p.name != 'lock'}

    def run_json(self, *argv):
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.home), 'PYTHONDONTWRITEBYTECODE': '1', 'TMPDIR': tempfile.gettempdir()}
        r = subprocess.run([sys.executable, '-B', *map(str, argv)], capture_output=True, text=True, env=env, cwd=self.base,
                           stdin=subprocess.DEVNULL)
        self.assertTrue(r.stdout, r.stderr)
        return {**json.loads(r.stdout), 'exit': r.returncode}

    def cli(self, package, action, *argv):
        """Plan, then execute with the tool of that release."""
        command = [package / 'tools/kit.py', action, '--root', self.root, *argv]
        out = self.run_json(*command)
        if out['status'] != 'PLANNED': return out
        return self.run_json(*command, '--execute', '--exclusive-window', '--plan-id', out['plan_id'])

    def update(self, *components):
        return self.cli(self.new, 'update', '--package', self.new, *[x for c in components for x in ('--component', c)])

    def refused(self, reason, *paths):
        before = self.files()
        plan = [self.new / 'tools/kit.py', 'update', '--root', self.root, '--package', self.new]
        for argv in (plan, plan + ['--execute', '--exclusive-window', '--plan-id', '0' * 64]):
            out = self.run_json(*argv)
            self.assertEqual((1, 'BLOCKED', reason), (out['exit'], out['status'], out['reason'].split(':')[0]), out)
            for path in paths: self.assertIn(str(path), out['reason'])
        self.assertEqual(before, self.files())
        return out['reason']

    def leftover_hook(self, name=NATIVE):
        return shlex.join([sys.executable, '-I', '-B', str(self.root / name), 'hook', '--profile', '/x/profile.json', '--host', 'claude'])


class Guard(Base):
    """A small release with the scripts and one without them, on the plain update route."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve(); self.home, self.root = self.base / 'home', self.base / 'home/kit'
        self.home.mkdir()
        core = {n: (ROOT / n).read_text() for n in ('tools/kit.py', 'tools/projects.py', 'tools/project_archive.py',
                                                    'tools/project_dashboard.py', 'tools/interpreter_trust.py')}
        self.old = self.release('old', {**{n: ('core', t) for n, t in core.items()}, NATIVE: ('session-guard', 'native'),
                                        GUARD: ('session-guard', 'guard'), LEGACY: ('legacy-runtime', 'legacy')})
        self.new = self.release('new', {**{n: ('core', t) for n, t in core.items()}, 'more.md': ('legacy-runtime', 'x')})
        out = self.cli(self.old, 'install', '--package', self.old, '--component', 'session-guard', '--component', 'legacy-runtime')
        self.assertEqual('APPLIED', out['status'], out)
        self.project = self.base / 'work/alpha'
        self.private(self.root / kit.STATE / P.LIST, {'schema': 1, 'routes': {}, 'projects': [
            {'id': '11111111-1111-4111-8111-111111111111', 'name': 'alpha', 'root': str(self.project), 'group': None,
             'capabilities': {'capture': {'enabled': False, 'channel': None}}}]})

    def release(self, name, files):
        package = self.base / name
        for path, (_, text) in files.items():
            (package / path).parent.mkdir(parents=True, exist_ok=True); (package / path).write_text(text)
        digest = lambda n: kit.digest((package / n).read_bytes())
        (package / 'release-manifest.json').write_bytes(kit.encode({
            'schema_version': 2, 'version': name, 'components': {c: {} for c, _ in files.values()},
            'files': [{'path': n, 'component': c, 'sha256': digest(n)} for n, (c, _) in files.items()]}))
        (package / 'checksums.sha256').write_text(''.join('%s  %s\n' % (digest(n), n) for n in [*files, 'release-manifest.json']))
        return package

    def test_update_noop_and_rollback(self):
        before = {n: (self.root / n).read_bytes() for n in kit.current(self.root)['files']}
        done = self.update('legacy-runtime')
        self.assertEqual('APPLIED', done['status'], done)
        self.assertEqual(['core', 'legacy-runtime'], kit.current(self.root)['components'])
        for name in (NATIVE, GUARD, LEGACY): self.assertFalse((self.root / name).exists())
        self.assertEqual('NOOP', self.update('legacy-runtime')['status'])
        back = self.cli(self.new, 'rollback', '--transaction', done['transaction'])
        self.assertEqual('ROLLED_BACK', back['status'], back)
        self.assertEqual(before, {n: (self.root / n).read_bytes() for n in kit.current(self.root)['files']})
        self.assertIn('session-guard', kit.current(self.root)['components'])

    def test_a_named_component_is_refused_with_its_own_reason(self):
        for name in kit.REMOVED:
            out = self.update(name)
            self.assertEqual(('BLOCKED', 'COMPONENT_REMOVED'), (out['status'], out['reason'].split(':')[0]))
            self.assertIn('component %s was removed' % name, out['reason'])
            self.assertNotIn('package now', out['reason'])
        self.assertIn('COMPONENT_IS_A_PACKAGE', self.update('scanners')['reason'])
        self.assertIn('INVALID_PACKAGE', self.update('other')['reason'])

    def test_every_leftover_hook_stops_the_update_and_is_named(self):
        spaced = 'python3 "%s"' % (self.root / GUARD)
        nested = "sh -c 'exec python3 -I \"$HOME/kit/%s\" hook'" % LEGACY
        loader = self.private(self.home / '.agents/ai-factory/session-size/session_guard.py', '_p = %r\n' % str(self.root / NATIVE))
        cases = [(self.home / '.claude/settings.json', self.leftover_hook()), (self.home / '.codex/hooks.json', nested),
                 (self.home / '.codex/hooks.json', spaced), (self.home / '.claude/settings.json', 'python3 ~/kit/' + NATIVE),
                 (self.home / '.claude/settings.json', 'python3 %s --event Stop' % loader),
                 (self.home / '.claude/settings.json', 'sh %s/runtime/session-size-docker/dispatch.sh' % self.root)]
        # The unfinished quote defeats shlex. Only the word scan expands ~ here.
        cases.append((self.home / '.codex/hooks.json', "python3 ~/kit/" + GUARD + " '"))
        cases += [(self.project / name, self.leftover_hook(GUARD)) for name in P.PROJECT_HOOK_FILES]
        for path, command in cases:
            with self.subTest(path=path.name, command=command):
                self.private(path, hooks('echo other', command, 'echo last'))
                reason = self.refused('HANDOFF_HOOKS_REMAIN', path)
                self.assertNotIn('--profile', reason)  # files, never a command
                path.unlink()
        paths = [self.home / name for name in HOOK_FILES]
        for path in paths: self.private(path, hooks(self.leftover_hook()))
        self.refused('HANDOFF_HOOKS_REMAIN', *paths)  # all of them at once
        # Removed by hand as the documentation says: the group stays, empty, and the update runs.
        for path in paths: self.private(path, hooks(None, 'echo last'))
        self.assertEqual('APPLIED', self.update('legacy-runtime')['status'])

    def test_shell_quoted_kit_paths(self):
        for folder in ("kit's", "kit space"):
            old = self.root
            self.root = self.home / folder
            old.rename(self.root)
            script = str(self.root / NATIVE)
            cmd = shlex.join(['python3', script]) if "'" in folder else 'python3 ' + script.replace(' ', '\\ ')
            for name in HOOK_FILES:
                path = self.private(self.home / name, hooks(cmd))
                self.refused('HANDOFF_HOOKS_REMAIN', path)
                path.unlink()
            self.root.rename(old)
            self.root = old

    def test_a_linked_settings_file_is_read(self):
        real = self.private(self.base / 'dotfiles/settings.json', hooks(self.leftover_hook()))
        (self.home / '.claude').mkdir(); (self.home / '.claude/settings.json').symlink_to(real)
        self.refused('HANDOFF_HOOKS_REMAIN', self.home / '.claude/settings.json')
        self.private(real, hooks('echo other'))
        self.assertEqual('APPLIED', self.update('legacy-runtime')['status'])

    def test_what_cannot_be_read_is_not_an_absent_hook(self):
        for path in (self.home / '.claude/settings.json', self.project / '.codex/hooks.json'):
            self.private(path, '{"hooks')
            self.refused('HANDOFF_HOOKS_UNKNOWN', path)
            path.unlink()
        self.private(self.root / kit.STATE / P.LIST, '{')
        self.refused('HANDOFF_HOOKS_UNKNOWN')

    def test_other_hooks_do_not_stop_it(self):
        other = self.private(self.base / 'other/runtime/session-size/native.py', 'another kit')
        own = self.private(self.home / '.agents/ai-factory/session-size/session_guard.py', 'a copy with its own code')
        backup = '/backup%s' % (self.root / NATIVE)
        self.private(self.home / '.claude/settings.json', hooks('python3 %s' % other, 'python3 %s' % own, 'python3 ' + backup,
                                                                'python3 %s' % (self.root / 'tools/dashboard_reminder.py')))
        self.assertEqual('APPLIED', self.update('legacy-runtime')['status'])
        # Nothing of the handoff is left to delete, so later updates do not look for hooks at all.
        self.private(self.home / '.claude/settings.json', '{"hooks')
        self.assertEqual('NOOP', self.update('legacy-runtime')['status'])

    def test_a_leftover_record_breaks_no_command(self):
        for data in ({'schema': 1, 'profile': str(self.base / 'gone.json')}, 'null', '{"broken'):
            record = self.private(self.root / kit.STATE / 'handoff.json', data)
            raw = record.read_bytes()
            for command in (('list',), ('group', '--project', self.project, '--group', 'g'),
                            ('move-root', '--project', self.project, '--to', self.project)):
                out = self.run_json(self.new / 'tools/kit.py', 'project', command[0], '--root', self.root, *command[1:])
                self.assertNotIn('handoff', json.dumps(out))
            self.assertEqual('OK', self.run_json(self.new / 'tools/kit.py', 'project', 'list', '--root', self.root)['status'])
        self.assertEqual('APPLIED', self.update('legacy-runtime')['status'])
        self.assertEqual(raw, record.read_bytes())


@unittest.skipIf(sys.version_info < (3, 13), 'setup pins Python 3.13 or newer')
class InstalledKit(Base):
    """The whole old release with the handoff installed and the entry files registered, then this release."""

    def setUp(self):
        fixture = bootstrap_fixture()
        fixture.full_release = True  # Exercise removal against the complete installed kit.
        self.addCleanup(fixture.doCleanups); fixture.setUp()
        self.base, self.home, self.root, self.clone = fixture.base, fixture.H, fixture.K, fixture.C
        self.new, self.old = self.base / 'new-release', self.base / 'old-release'
        export_release.export(self.clone, self.new)
        previous = os.environ.get('AI_FACTORY_HANDOFF_RELEASE')
        if previous: shutil.copytree(previous, self.old)
        else: self.synthetic()
        names = [x for c in ('skills', 'session-guard', 'session-guard-docker', 'legacy-runtime', 'capture-bridge') for x in ('--component', c)]
        out = self.cli(self.old, 'install', '--package', self.old, *names)
        self.assertEqual('APPLIED', out['status'], out)
        spec = self.private(self.base / 'private/spec.json', host.seed_spec(SimpleNamespace(home=self.home, kit=self.root)))
        out = self.cli(self.old, 'update', '--package', self.old, '--instruction-spec', spec, *names)
        self.assertEqual('APPLIED', out['status'], out)
        self.assertTrue((self.root / NATIVE).is_file())
        self.private(self.root / kit.STATE / 'handoff.json', {'schema': 1, 'profile': str(self.base / 'gone.json')})

    def synthetic(self):
        shutil.copytree(self.new, self.old)
        manifest = json.loads((self.old / 'release-manifest.json').read_text())
        for name, component in ((NATIVE, 'session-guard'), (GUARD, 'session-guard'), (LEGACY, 'legacy-runtime'),
                                ('runtime/session-size-docker/guard.py', 'session-guard-docker')):
            path = self.old / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text('# ' + name)
            manifest['components'].setdefault(component, {'dependencies': ['core']})
            manifest['files'].append({'path': name, 'component': component, 'sha256': kit.digest(path.read_bytes())})
        (self.old / 'release-manifest.json').write_bytes(kit.encode(manifest))
        names = [f['path'] for f in manifest['files']] + ['release-manifest.json']
        (self.old / 'checksums.sha256').write_text(''.join('%s  %s\n' % (kit.digest((self.old / n).read_bytes()), n) for n in names))

    def setup_command(self, *argv):
        return self.run_json(self.clone / 'tools/bootstrap_host.py', 'setup', '--home', self.home, '--kit', self.root,
                             '--python', sys.executable, '--json', *argv)

    def rows(self, out, module):
        return [r for r in out['modules'] if r['module'] == module]

    def assert_gone(self):
        have = kit.current(self.root)
        self.assertEqual([], [c for c in have['components'] if c in kit.REMOVED])
        self.assertEqual([], [n for n in have['files'] if n.startswith(kit.HANDOFF_DIRS)])
        self.assertFalse((self.root / 'runtime/session-size').is_dir() and any((self.root / 'runtime/session-size').iterdir()))

    def test_update_through_registered_instructions(self):
        path = self.private(self.home / '.claude/settings.json', hooks(self.leftover_hook()))
        self.refused('HANDOFF_HOOKS_REMAIN', path)
        path.unlink()
        before = {n: (self.root / n).read_bytes() for n in kit.current(self.root)['files']}
        names = host.selection(self.root)
        done = self.update(*names)
        self.assertEqual('APPLIED', done['status'], done)
        self.assert_gone()
        self.assertEqual('NOOP', self.update(*names)['status'])
        back = self.cli(self.new, 'rollback', '--transaction', done['transaction'])
        self.assertEqual('ROLLED_BACK', back['status'], back)
        self.assertEqual(before, {n: (self.root / n).read_bytes() for n in kit.current(self.root)['files']})
        self.assertIn('session-guard', host.installed_components(self.root))

    def test_setup_and_phase1_stop_before_they_write_and_then_drop_it(self):
        path = self.private(self.home / '.codex/hooks.json', hooks(self.leftover_hook(), 'echo last'))
        before = self.files()
        out = self.setup_command()
        [row] = self.rows(out, 'handoff')
        self.assertEqual('CONFLICT', row['state'])
        self.assertIn('~/.codex/hooks.json', row['reason'])
        self.assertIn('by hand', row['action'])
        self.assertIn('component session-guard was removed', self.rows(out, 'kit')[0]['reason'])
        self.assertEqual([], out['actions'])
        self.assertRegex(' '.join(out['reasons']), r'nothing can run: HANDOFF_HOOKS_REMAIN: hooks in ~/.codex/hooks.json .*The removed native handoff')
        out = self.setup_command('--apply', '--exclusive-window', '--preview-id', out['preview_id'])
        self.assertNotIn(out['status'], ('APPLIED', 'NOOP'))
        phase1 = self.run_json(self.clone / 'tools/bootstrap_host.py', 'phase1', '--home', self.home, '--kit', self.root,
                               '--source', self.clone, '--python', sys.executable)
        self.assertIn(str(path), json.dumps(phase1))
        self.assertEqual(before, self.files())
        self.private(path, hooks(None, 'echo last'))
        out = self.setup_command()
        self.assertEqual([], self.rows(out, 'handoff'))
        self.assertNotIn('session-guard', json.dumps(out['actions']))
        out = self.setup_command('--apply', '--exclusive-window', '--preview-id', out['preview_id'])
        self.assertEqual('APPLIED', out['status'], out)
        self.assert_gone()
        self.assertEqual([], self.setup_command()['actions'])


if __name__ == '__main__':
    unittest.main()
