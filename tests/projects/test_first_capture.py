"""`project capture --enable` and the first capture registration after phase 1 (T52 phase 2, S3).

The archive is the real local factory server of test_project_archive.py (no databases, random loopback port, synthetic
operator token) and launchctl its recording fake. The end-to-end cases run the command line in a temporary home.
"""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import export_release  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


AR = load('first_capture_archive_base', ROOT / 'tests/projects/test_project_archive.py')
BH = load('first_capture_bootstrap_base', ROOT / 'tests/bootstrap/test_bootstrap_host.py')
T, P, A, k, git_init = AR.T, AR.P, AR.A, AR.k, AR.git_init


@unittest.skipUnless(AR.GO, 'Go toolchain is not available')
class Enable(unittest.TestCase):
    def setUp(self):
        self.fx = AR.Archive(); self.fx.setUp(); self.addCleanup(self.fx.doCleanups)
        self.fx.configure()
        self.vault = self.fx.base / 'vault'; (self.vault / '.obsidian').mkdir(parents=True)
        self.project, out = self.fx.install('beta', '--no-capture', '--obsidian-vault', str(self.vault), '--obsidian-port', '27123')
        self.fx.ok('group', '--project', str(self.project), '--group', 'team', '--apply')
        self.ident = out['project']['id']
        self.credential = self.fx.capture_dir / 'beta.cred.json'
        self.plist = self.fx.agents / 'local.ai-factory.capture.beta.plist'

    def entry(self, name='beta'):
        return next(e for e in json.loads(self.fx.list_path.read_text())['projects'] if e['name'] == name)

    def argv(self, *extra, project=None):
        return ('capture', '--project', str(project or self.project), '--enable', *extra)

    def plan_id(self): return self.fx.ok(*self.argv())['plan_id']

    def files(self):
        return self.fx.snapshot(self.fx.list_path, self.fx.mapping, self.fx.routes, self.credential, self.plist,
                                self.project / 'AGENTS.local.md', self.project / 'CLAUDE.local.md')

    def accepted(self, cap):
        return self.fx.whoami(self.ident, 'capture', cap['principal_id'], cap['epoch'], cap['secret']) == 200

    def assert_on(self, before):
        after = self.entry(); rec, old = after['archive'], before['archive']
        for key in ('id', 'name', 'root', 'group'): self.assertEqual(before[key], after[key])
        self.assertEqual({**before['capabilities'], 'capture': {'enabled': True, 'channel': 'global'}}, after['capabilities'])
        self.assertEqual({**old['principals'], 'capture': f'p-{self.ident}-capture'}, rec['principals'])
        self.assertEqual(old['alias'], rec['alias'])
        self.assertEqual({**old['files'], 'capture_credential': str(self.credential), 'plist': str(self.plist)}, rec['files'])
        cap, (epoch, secret) = self.fx.creds('beta')
        self.assertTrue(self.accepted(cap))
        self.assertEqual(403, self.fx.whoami(self.ident, 'search', cap['principal_id'], cap['epoch'], cap['secret']))
        self.assertEqual(200, self.fx.whoami(self.ident, 'search', f'p-{self.ident}-search', epoch, secret))
        [row] = [r for r in json.loads(self.fx.mapping.read_text())['projects'] if r['project'] == self.ident]
        self.assertEqual((str(self.project), str(self.credential)), (row['root'], row['credential_file']))
        self.assertTrue(A.worker_loaded(rec['worker']))
        self.assertEqual('NOOP', self.fx.ok(*self.argv())['status'])
        self.assertEqual('NOOP', self.fx.ok('install', '--project', str(self.project), '--apply')['status'])

    def test_plan_writes_nothing_apply_keeps_everything_else_and_second_run_is_noop(self):
        before, entry, routes = self.files(), self.entry(), self.fx.routes.read_bytes()
        plan = self.fx.ok(*self.argv())
        self.assertTrue(plan['status'].startswith('PLANNED'), plan)
        self.assertEqual([f'p-{self.ident}-capture'], plan['archive']['will_issue'])
        self.assertEqual(before, self.files())
        done = self.fx.ok(*self.argv('--apply', '--plan-id', plan['plan_id']))
        self.assertEqual(('APPLIED', 'started'), (done['status'], done['archive']['worker']))
        self.assert_on(entry)
        self.assertEqual(27123, self.entry()['capabilities']['obsidian']['port'])
        self.assertEqual(routes, self.fx.routes.read_bytes())
        cap, (_, search) = self.fx.creds('beta')
        self.fx.assert_no_secret([plan, done], cap['secret'], search)
        self.assertEqual(0o600, self.credential.stat().st_mode & 0o777)
        files = self.files()
        self.assertEqual('NOOP', self.fx.ok(*self.argv('--apply', '--plan-id', plan['plan_id']))['status'])
        self.assertEqual(files, self.files())
        removed = self.fx.ok('remove', '--project', str(self.project), '--apply')
        self.assertEqual(2, len(removed['archive']['revoke'])); self.assertFalse(self.accepted(cap))
        self.assertFalse(self.credential.exists() or self.plist.exists())

    def test_install_alone_never_turns_capture_on(self):
        before = self.files()
        self.assertEqual('NOOP', self.fx.ok('install', '--project', str(self.project), '--apply')['status'])
        out = self.fx.blocked('install', '--project', str(self.project), '--capture-credential', str(self.fx.credential('x')), '--apply')
        self.assertIn('project capture --enable', out['reason'])
        self.assertEqual(before, self.files())

    def test_apply_needs_the_current_plan_id(self):
        before, old = self.files(), self.plan_id()
        self.assertIn('plan', self.fx.blocked(*self.argv('--apply'))['reason'])
        self.assertIn('stale', self.fx.blocked(*self.argv('--apply', '--plan-id', '0' * 64))['reason'])
        self.assertEqual(before, self.files())
        self.fx.install('gamma', '--no-capture'); before = self.files()
        self.assertIn('stale', self.fx.blocked(*self.argv('--apply', '--plan-id', old))['reason'])
        self.assertEqual(before, self.files())

    def test_refusals_change_nothing(self):
        def refused(reason, *argv):
            before = self.files()
            self.assertIn(reason, self.fx.blocked(*(argv or self.argv()))['reason'])
            self.assertEqual(before, self.files())
        refused('not in the list', *self.argv(project=git_init(self.fx.base / 'other')))
        self.credential.write_text('{}'); refused('already exist: capture_credential'); self.credential.unlink()
        (self.fx.fake / 'loaded').write_text('local.ai-factory.capture.beta\n'); refused('already loaded'); (self.fx.fake / 'loaded').unlink()
        config = self.fx.kit / k.STATE / A.CONFIG; raw = config.read_bytes()
        config.unlink(); refused('archive configuration is absent')
        plain = git_init(self.fx.base / 'plain'); self.fx.ok('install', '--project', str(plain), '--no-capture', '--apply')
        k.atomic(config, raw); refused('no kit-managed archive access', *self.argv(project=plain))
        reg = self.fx.kit / k.STATE / P.CAPTURE_REG; raw = reg.read_bytes()
        reg.unlink(); refused('not registered'); k.atomic(reg, raw)
        mapping = self.fx.mapping.read_bytes(); self.fx.mapping.write_text('{}'); refused('mapping differs'); self.fx.mapping.write_bytes(mapping)
        self.assertEqual(200, self.fx.operator('/v1/grants/revoke', {'principal_id': f'p-{self.ident}-search'}))
        refused('not accepted')
        self.fx.stop_server(); refused('not reachable')

    def test_project_local_hook_is_refused(self):
        doc = json.loads(self.fx.list_path.read_text())
        entry = next(e for e in doc['projects'] if e['name'] == 'beta')
        entry['capabilities']['capture'] = {'enabled': True, 'channel': 'project-local'}
        k.atomic(self.fx.list_path, k.encode(doc)); before = self.files()
        self.assertIn('project-local hook', self.fx.blocked(*self.argv())['reason'])
        self.assertEqual(before, self.files())

    @staticmethod
    def own_hook(project, file='.claude/settings.json', script='/x/claude-code-stop-hook.sh', event='Stop'):
        path = Path(project) / file; path.parent.mkdir(exist_ok=True)
        command = f'AF_CAPTURE_PROJECT={uuid.uuid4()} {script}'  # another archive id than the listed one
        path.write_text(json.dumps({'hooks': {event: [{'hooks': [{'type': 'command', 'command': command}]}]}}))
        return path

    def assert_own_hook(self, path, out):
        self.assertIn(f'its own Claude capture hook in {path}:', out['reason'])
        self.assertIn('Remove that hook, then repeat this command', out['reason'])

    def test_own_capture_hook_is_refused_until_it_is_removed(self):
        new = git_init(self.fx.base / 'new')
        credential = str(self.fx.credential('own'))
        config = self.fx.kit / k.STATE / A.CONFIG; raw = config.read_bytes()
        config.unlink(); plain = git_init(self.fx.base / 'plain')
        self.fx.ok('install', '--project', str(plain), '--no-capture', '--apply'); k.atomic(config, raw)
        commands = {self.project: self.argv(), new: ('install', '--project', str(new)),
                    plain: ('install', '--project', str(plain), '--capture-credential', credential)}
        for project, argv in commands.items():
            for file, script, event in (('.claude/settings.json', '/x/claude-code-stop-hook.sh', 'Stop'),
                                        ('.claude/settings.local.json', '/x/claude-code-stop-hook.sh', 'Stop'),
                                        ('.claude/settings.json', '/x/capture_bridge.py', 'SessionEnd'),
                                        ('.codex/hooks.json', '/x/claude_capture_dispatcher.py', 'Stop')):
                with self.subTest(project=project.name, file=file, script=script):
                    path, before = self.own_hook(project, file, script, event), self.files()
                    self.assert_own_hook(path, self.fx.blocked(*argv))
                    self.assert_own_hook(path, self.fx.blocked(*argv, '--apply'))
                    self.assertEqual(before, self.files()); path.unlink()
            both = [self.own_hook(project, f'.claude/settings{x}.json') for x in ('', '.local')]
            self.assertIn(f'{both[0]} and {both[1]}', self.fx.blocked(*argv)['reason'])
            for path in both: path.write_text('{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/x/other.sh"}]}]}}')
            self.fx.ok(*argv)  # a hook that captures nothing is not in the way
        # Without capture the project's own hook may stay.
        path = self.own_hook(new)
        self.assertEqual('APPLIED', self.fx.ok('install', '--project', str(new), '--no-capture', '--apply')['status'])
        self.assertEqual('NOOP', self.fx.ok('install', '--project', str(new), '--apply')['status'])
        self.assertTrue(path.exists())

    def test_own_capture_hook_of_a_captured_project_changes_nothing(self):
        self.fx.ok(*self.argv('--apply', '--plan-id', self.plan_id()))
        plain = git_init(self.fx.base / 'plain'); credential = str(self.fx.credential('own'))
        with_credential = ('install', '--project', str(plain), '--capture-credential', credential, '--apply')
        self.fx.ok(*with_credential)
        for project in (self.project, plain): self.own_hook(project)
        for argv in (self.argv(), ('install', '--project', str(self.project), '--apply'), with_credential):
            self.assertEqual('NOOP', self.fx.ok(*argv)['status'])

    def test_blank_settings_hold_no_hook(self):
        new = git_init(self.fx.base / 'new')
        for project, argv in ((self.project, self.argv()), (new, ('install', '--project', str(new)))):
            for file in P.PROJECT_HOOK_FILES:
                for raw in ('', ' \n', '{"hooks": null}', '{"hooks": []}', '{}'):
                    with self.subTest(project=project.name, file=file, raw=raw):
                        path = project / file; path.parent.mkdir(exist_ok=True); path.write_text(raw)
                        self.assertTrue(self.fx.ok(*argv)['status'].startswith('PLANNED'))
                        self.assertEqual([], P.local_hook_ids(project)); path.unlink()

    def test_a_user_level_hook_of_another_origin_is_refused(self):
        settings = Path(json.loads((self.fx.kit / k.STATE / P.CAPTURE_REG).read_text())['spec']['home']) / '.claude/settings.json'
        own = settings.read_bytes()
        self.assertTrue(P.hook_commands(settings, *P.CLAUDE_HOOKS))  # the hook this kit registered does not count
        new, plain = git_init(self.fx.base / 'new'), git_init(self.fx.base / 'plain')
        config = self.fx.kit / k.STATE / A.CONFIG; raw = config.read_bytes()
        config.unlink(); self.fx.ok('install', '--project', str(plain), '--no-capture', '--apply'); k.atomic(config, raw)
        commands = (self.argv(), ('install', '--project', str(new)),
                    ('install', '--project', str(plain), '--capture-credential', str(self.fx.credential('own'))))
        registered = json.loads(own)['hooks']['Stop'][0]['hooks'][0]['command']
        def foreign(command):
            doc = json.loads(own); doc['hooks'].setdefault('SessionEnd', []).append({'hooks': [{'type': 'command', 'command': command}]})
            settings.write_text(json.dumps(doc))
        for argv in commands:
            for command in ('/x/claude-code-stop-hook.sh', registered.replace(str(self.fx.kit), '/other/kit'), registered + ' --mapping /x'):
                with self.subTest(argv=argv[0], command=command):
                    foreign(command); before = self.files()
                    for extra in ((), ('--apply',)):
                        reason = self.fx.blocked(*argv, *extra)['reason']
                        self.assertIn(f'{settings} holds a Claude capture hook that this kit did not register', reason)
                    self.assertEqual(before, self.files())
            settings.write_bytes(own)
            self.assertTrue(self.fx.ok(*argv)['status'].startswith('PLANNED'))
        self.assertIn('did not register', self.under_the_lock(lambda: foreign('/x/capture_bridge.py')))
        self.assertEqual('APPLIED', self.fx.ok('install', '--project', str(new), '--no-capture', '--apply')['status'])  # capture stays off
        settings.write_bytes(own)
        self.fx.ok(*self.argv('--apply', '--plan-id', self.plan_id()))
        foreign('/x/claude-code-stop-hook.sh')
        self.assertEqual('NOOP', self.fx.ok(*self.argv())['status'])  # captured already: nothing is turned on

    def test_settings_that_cannot_be_read_are_refused(self):
        new = git_init(self.fx.base / 'new')
        target = self.own_hook(self.fx.base / 'capture'); folder = target.parent
        def text(raw): return lambda path: path.write_text(raw)
        def closed(path): path.write_text('{}'); path.parent.chmod(0)
        broken = {'not JSON': text('{'), 'array': text('[]'), 'null': text('null'), 'hooks array': text('{"hooks": [{}]}'),
                  'hooks false': text('{"hooks": false}'), 'hooks text': text('{"hooks": ""}'),
                  'event object': text('{"hooks": {"Stop": {}}}'), 'group without hooks': text('{"hooks": {"Stop": [{}]}}'),
                  'command list': text('{"hooks": {"Stop": [{"hooks": [{"command": ["/x/capture_bridge.py"]}]}]}}'),
                  'link': lambda path: path.symlink_to(target), 'dangling link': lambda path: path.symlink_to('/nowhere/x'),
                  'folder': lambda path: path.mkdir(), 'closed folder': closed}
        for project, argv in ((self.project, self.argv()), (new, ('install', '--project', str(new)))):
            for file in ('settings.json', 'settings.local.json'):
                for name, make in broken.items():
                    with self.subTest(project=project.name, file=file, broken=name):
                        path = project / '.claude' / file; path.parent.mkdir(exist_ok=True); before = self.files()
                        make(path)
                        try:
                            self.assertIn(f"the hooks in {path.parent / 'settings.json' if name == 'closed folder' else path} cannot be read",
                                          self.fx.blocked(*argv, '--apply')['reason'])
                            self.assertEqual(before, self.files())
                        finally:
                            path.parent.chmod(0o700)
                            path.rmdir() if path.is_dir() and not path.is_symlink() else path.unlink()
            (project / '.claude').rmdir(); (project / '.claude').symlink_to(folder)
            self.assertIn('symlink refused', self.fx.blocked(*argv)['reason'])
            (project / '.claude').unlink()

    def test_own_capture_hook_added_after_the_plan_is_refused_under_the_lock(self):
        self.assert_own_hook(self.project / '.claude/settings.json', {'reason': self.under_the_lock(lambda: self.own_hook(self.project))})
        new, real = git_init(self.fx.base / 'new'), P.operation
        @contextmanager
        def operation(*args):
            with real(*args) as restored: self.own_hook(new); yield restored
        before = self.files()
        with patch.object(P, 'operation', operation), patch.object(A.Server, 'operator', side_effect=AssertionError('asked')):
            self.assert_own_hook(new / '.claude/settings.json', self.fx.blocked('install', '--project', str(new), '--apply'))
        self.assertEqual(before, self.files())
        self.assertNotIn('unfinished_installs', self.fx.ok('list'))

    def under_the_lock(self, change):
        """Run the planned command while `change` happens between its plan and its locked check."""
        plan_id, real, seen = self.plan_id(), P.operation, []
        @contextmanager
        def operation(*args):
            with real(*args) as restored:
                change(); seen.append(self.files()); yield restored
        with patch.object(P, 'operation', operation):
            out = self.fx.blocked(*self.argv('--apply', '--plan-id', plan_id))
        self.assertEqual(seen, [self.files()])
        # No grant was issued: the server knows no such principal to revoke.
        self.assertNotEqual(200, self.fx.operator('/v1/grants/revoke', {'principal_id': f'p-{self.ident}-capture'}))
        return out['reason']

    def test_list_changed_after_the_plan_is_refused_under_the_lock(self):
        def regroup():
            doc = json.loads(self.fx.list_path.read_text()); doc['projects'][-1]['group'] = 'other'
            k.atomic(self.fx.list_path, k.encode(doc))
        self.assertIn('project list changed while planning', self.under_the_lock(regroup))

    def test_credential_file_created_after_the_plan_is_refused_under_the_lock(self):
        def appear(): self.credential.write_text('mine'); self.credential.chmod(0o600)
        self.assertIn('appeared while planning', self.under_the_lock(appear))
        self.assertEqual('mine', self.credential.read_text())

    def test_failure_in_the_write_revokes_restores_and_the_same_command_finishes(self):
        before, entry, plan_id, made = self.files(), self.entry(), self.plan_id(), []
        real = A.new_secret
        for step in ('credentials', 'surface', 'mapping', 'list', 'clear'):
            with self.subTest(step=step):
                P.FAULT = ('before-' + step, RuntimeError('injected'))
                with patch.object(A, 'new_secret', side_effect=lambda: made.append(real()) or made[-1]):
                    out = self.fx.blocked(*self.argv('--apply', '--plan-id', plan_id))
                P.FAULT = None
                self.assertIn('issued grants were revoked', out['reason']); self.fx.assert_no_secret(out, *made)
                self.assertEqual(before, self.files())
                for epoch in range(1, 2 * len(made) + 1):
                    self.assertEqual(403, self.fx.whoami(self.ident, 'capture', f'p-{self.ident}-capture', epoch, made[-1]))
        self.assertEqual('APPLIED', self.fx.ok(*self.argv('--apply', '--plan-id', plan_id))['status'])
        self.assert_on(entry)

    def test_stop_at_each_point_is_finished_by_the_same_command(self):
        bootstrap = A.bootstrap
        def started(plist): bootstrap(plist); raise T.Killed()
        points = {'grant': lambda: patch.object(P, 'commit', side_effect=T.Killed()),  # issued, its secret is lost
                  'before-bootstrap': lambda: patch.object(P, 'start_worker', side_effect=T.Killed()),
                  'bootstrap': lambda: patch.object(A, 'bootstrap', side_effect=started)}
        for step in ('credentials', 'surface', 'mapping', 'list', 'clear'):
            points[step] = lambda step=step: patch.object(P, 'FAULT', ('before-' + step, T.Killed()))
        for point, stop in points.items():
            with self.subTest(point=point):
                entry, plan_id, made, real = self.entry(), self.plan_id(), [], A.new_secret
                with stop(), patch.object(A, 'new_secret', side_effect=lambda: made.append(real()) or made[-1]), self.assertRaises(T.Killed):
                    self.fx.run_cli(*self.argv('--apply', '--plan-id', plan_id))
                out = self.fx.ok(*self.argv('--apply', '--plan-id', plan_id))
                self.assertEqual('NOOP' if point == 'bootstrap' else 'APPLIED', out['status'], out)
                self.assertEqual(point in ('credentials', 'surface', 'mapping', 'list', 'clear'), 'restored_first' in out)
                self.assert_on(entry)
                cap, _ = self.fx.creds('beta')
                if cap['secret'] != made[0]:  # replaced by the retry: the lost grant is dead
                    for epoch in range(1, cap['epoch'] + 1):
                        self.assertEqual(403, self.fx.whoami(self.ident, 'capture', cap['principal_id'], epoch, made[0]))
                self.fx.ok('remove', '--project', str(self.project), '--apply')
                self.fx.install('beta', '--no-capture', '--id', self.ident)

    def test_failed_worker_start_is_retried_by_the_same_command(self):
        entry, plan_id = self.entry(), self.plan_id()
        (self.fx.fake / 'fail-bootstrap').write_text('')
        self.assertIn('rerun this command', self.fx.ok(*self.argv('--apply', '--plan-id', plan_id))['archive']['worker'])
        (self.fx.fake / 'fail-bootstrap').unlink()
        self.assertEqual('started', self.fx.ok(*self.argv('--apply', '--plan-id', plan_id))['archive']['worker'])
        self.assert_on(entry)


@AR.native_trust
@unittest.skipUnless(AR.GO and sys.version_info >= (3, 13), 'requires Go and Python 3.13 or newer')
class SetupOrder(unittest.TestCase):
    """The order `setup` will use, on the command line: phase 1, components, projects, registration, capture."""
    COMPONENTS = ('core', 'skills', 'capture-bridge', 'search-client')

    def setUp(self):
        self.bh = BH.BootstrapHostTests()
        self.bh.full_release = BH.needs_full_release(self)
        self.addCleanup(self.bh.doCleanups)
        self.bh.setUp()
        self.base, self.home, self.kit = self.bh.base, self.bh.H, self.bh.K
        self.pkg = self.base / 'release'; export_release.export(self.bh.C, self.pkg)
        self.env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.home), 'LC_ALL': 'C', 'PYTHONDONTWRITEBYTECODE': '1'}
        self.srv = AR.Archive(); self.addCleanup(self.srv.doCleanups)
        self.srv.base = self.base
        ops = self.private_dir('ops'); self.srv.token = ops / 'operator.json'
        self.srv.token.write_text(json.dumps({'id': 'op-test', 'secret': 'synthetic-operator-secret-0123456789'})); self.srv.token.chmod(0o600)
        self.srv.start_server()
        self.assertNotEqual(A.ENDPOINT, self.srv.endpoint)
        self.capture_dir, self.search_dir = self.private_dir('capture'), self.private_dir('search')
        self.outputs = []

    def private_dir(self, name):
        path = self.base / name; path.mkdir(mode=0o700); return path

    def cli(self, *argv, tool=None):
        r = subprocess.run([sys.executable, '-I', '-B', str(tool or self.kit / 'tools/kit.py'), *map(str, argv)],
                           capture_output=True, text=True, env=self.env, cwd=self.home)
        self.outputs.append(r.stdout + r.stderr)
        out = json.loads(r.stdout)
        self.assertNotEqual('BLOCKED', out['status'], out); self.assertEqual(0, r.returncode)
        return out

    def update(self, *extra, components=COMPONENTS, action='update'):
        """Plan, then execute; returns the status of the executed step."""
        argv = [action, '--package', self.pkg, '--root', self.kit, *(x for c in components for x in ('--component', c)), *extra]
        plan = self.cli(*argv, tool=self.pkg / 'tools/kit.py')
        if plan['status'] == 'NOOP': return plan
        return self.cli(*argv, '--execute', '--exclusive-window', '--plan-id', plan['plan_id'], tool=self.pkg / 'tools/kit.py')

    def project(self, command, *argv): return self.cli('project', command, '--root', self.kit, *argv)

    def phase1(self):
        code, out = self.bh.preview_then_apply()
        self.assertEqual((0, 'APPLIED'), (code, out['status']), out)

    def archive(self):
        return self.project('archive', '--endpoint', self.srv.endpoint, '--operator-secret-file', self.srv.token,
                            '--capture-dir', self.capture_dir, '--search-dir', self.search_dir, '--search-routes',
                            self.kit / 'runtime/storage/deploy/search-client/search-routes.json', '--worker', 'none', '--apply')

    def install(self, name, *extra):
        root = git_init(self.home / 'work' / name)
        return root, self.project('install', '--project', root, *extra, '--apply')

    def register(self):
        reg = self.base / 'capture-registration'
        spec = self.base / 'ops/capture-spec.json'
        spec.write_text(json.dumps({'schema': 1, 'home': str(self.home), 'managed_root': str(self.kit), 'registration_root': str(reg),
                                    'mapping_path': str(reg / 'map.json'), 'projects': [],
                                    'python': json.loads((self.kit / k.STATE / 'host.json').read_text())['python']['path']}))
        spec.chmod(0o600)
        return self.update('--capture-spec', spec)

    def enable(self, root):
        plan = self.project('capture', '--project', root, '--enable')
        if plan['status'] == 'NOOP': return plan
        return self.project('capture', '--project', root, '--enable', '--apply', '--plan-id', plan['plan_id'])

    def listed(self): return {e['name']: e for e in json.loads((self.kit / k.STATE / P.LIST).read_text())['projects']}

    def hook(self, root):
        """Run the registered Stop hook as Claude would, for a turn without a transcript; returns its report line."""
        [group] = json.loads((self.home / '.claude/settings.json').read_text())['hooks']['Stop']
        event = {'hook_event_name': 'Stop', 'cwd': str(root), 'session_id': str(uuid.uuid4()), 'transcript_path': str(Path(root) / 'none.jsonl')}
        r = subprocess.run(shlex.split(group['hooks'][0]['command']), input=json.dumps(event), capture_output=True, text=True, env=self.env)
        self.assertEqual(0, r.returncode)
        return r.stderr

    def assert_captured(self, entry):
        self.assertEqual({'enabled': True, 'channel': 'global'}, entry['capabilities']['capture'])
        cap = json.loads(Path(entry['archive']['files']['capture_credential']).read_text())
        self.assertEqual(200, self.srv.whoami(entry['id'], 'capture', cap['principal_id'], cap['epoch'], cap['secret']))
        self.assertIn('bridge_returned', self.hook(entry['root']))
        self.outputs_hold_no(cap['secret'])

    def outputs_hold_no(self, *secrets):
        for secret in (*secrets, 'synthetic-operator-secret-0123456789'): self.assertNotIn(secret, ''.join(self.outputs))

    def test_new_host(self):
        self.phase1()
        self.assertEqual('APPLIED', self.update()['status'])
        self.archive()
        root, _ = self.install('alpha', '--no-capture')
        done = self.register(); self.assertEqual('APPLIED', done['status'])
        self.assertEqual([('alpha', 'OK')], [(r['project'], r['status']) for r in done['projects']])
        self.assertNotIn('bridge_returned', self.hook(root))
        self.assertEqual('APPLIED', self.enable(root)['status'])
        self.assert_captured(self.listed()['alpha'])
        _, new = self.install('beta')  # a later project gets capture from install itself
        self.assertTrue(new['project']['capabilities']['capture']['enabled'])
        # The second run changes nothing.
        state = {p: p.read_bytes() for p in (self.home / '.claude/settings.json', self.base / 'capture-registration/map.json',
                                             self.kit / k.STATE / P.LIST, self.kit / k.STATE / P.CAPTURE_REG)}
        self.assertEqual('NOOP', self.update()['status']); self.assertEqual('NOOP', self.archive()['status'])
        self.assertEqual('NOOP', self.project('install', '--project', root, '--apply')['status'])
        self.assertEqual('NOOP', self.register()['status']); self.assertEqual('NOOP', self.enable(root)['status'])
        self.assertEqual(state, {p: p.read_bytes() for p in state})

    def test_host_with_two_listed_projects_capture_off_and_obsidian(self):
        old = ('core', 'search-client')
        self.update(components=old, action='install'); self.archive()
        vault = self.base / 'vault'; (vault / '.obsidian').mkdir(parents=True)
        one, _ = self.install('one', '--no-capture')
        two, _ = self.install('two', '--no-capture', '--obsidian-vault', str(vault), '--obsidian-port', '27123')
        before = self.listed(); config = (self.kit / k.STATE / A.CONFIG).read_bytes()
        self.phase1()
        self.assertEqual('APPLIED', self.update()['status'])
        done = self.register(); self.assertEqual('APPLIED', done['status'])
        self.assertIn('a backlog does not shrink by itself', self.project('capture', '--project', one, '--enable')['supervise'])
        self.assertEqual(['OK', 'OK'], [r['status'] for r in done['projects']])
        self.assertEqual(before, self.listed())
        self.assertEqual('APPLIED', self.enable(two)['status'])
        self.assertEqual(before['one'], self.listed()['one'])  # only the named project changes
        self.assertEqual('APPLIED', self.enable(one)['status'])
        after = self.listed()
        for name in ('one', 'two'):
            self.assert_captured(after[name])
            for key in ('id', 'name', 'root', 'group'): self.assertEqual(before[name][key], after[name][key])
            self.assertEqual(before[name]['capabilities'].get('obsidian'), after[name]['capabilities'].get('obsidian'))
            self.assertEqual(before[name]['archive']['principals']['search'], after[name]['archive']['principals']['search'])
            self.assertLessEqual(before[name]['archive']['files'].items(), after[name]['archive']['files'].items())
        self.assertEqual(config, (self.kit / k.STATE / A.CONFIG).read_bytes())
        self.assertEqual(['NOOP'] * 4, [x['status'] for x in (self.update(), self.register(), self.enable(one), self.enable(two))])


if __name__ == '__main__':
    unittest.main()
