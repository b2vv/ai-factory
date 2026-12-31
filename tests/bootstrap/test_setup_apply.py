"""`bootstrap_host.py setup --apply` in a temporary home (T52 phase 2, S8a).

The archive is the real local factory server of test_project_archive.py, docker and launchctl are fakes, and the clone is a
copy whose tools/kit.py can kill itself and its caller with SIGKILL after a chosen durable write. AI_FACTORY_WRITE_TABLE=full
stops at every durable write instead of a few.
"""
import hashlib
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from types import SimpleNamespace
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


AR = load('setup_apply_archive_base', ROOT / 'tests/projects/test_project_archive.py')
AI = load('setup_apply_docker_base', ROOT / 'tests/bootstrap/test_archive_init.py')
CW = load('setup_apply_worker_base', ROOT / 'tests/projects/test_capture_worker.py')
BH = load('setup_apply_bootstrap_base', ROOT / 'tests/bootstrap/test_bootstrap_host.py')
P, A, k, git_init = AR.P, AR.A, AR.k, AR.git_init
OPERATOR = 'synthetic-operator-secret-0123456789'
OLD_PYTHON = Path('/usr/bin/python3')  # Apple's 3.9; another system may have a newer one there
if not OLD_PYTHON.exists() or subprocess.run([OLD_PYTHON, '-I', '-B', '-c', 'import sys; sys.exit(sys.version_info >= (3, 13))']).returncode:
    OLD_PYTHON = None
FULL = os.environ.get('AI_FACTORY_WRITE_TABLE') == 'full'

# Counts durable writes (or another call, while the path in `while` exists) of the matching command; at the chosen one kills
# the caller (setup) and itself.
KILLER = """
import signal as _signal
if not hasattr(os, '_real_fsync'):
    os._real_fsync = os.fsync
    def _tick(event):
        try: plan = json.loads(Path({plan!r}).read_text())
        except OSError: return
        if event != plan.get('event', 'fsync') or not os.path.lexists(plan.get('while', '/')): return
        if not all(word in ' '.join(sys.argv) for word in plan['words']): return
        with open(plan['log'], 'a') as log: log.write('x')
        if os.path.getsize(plan['log']) == plan['at']:
            if plan.get('caller', True) and 'bootstrap_host.py' not in sys.argv[0]: os.kill(os.getppid(), _signal.SIGKILL)
            os.kill(os.getpid(), _signal.SIGKILL)
    def _counted(event, real):
        def call(*args, **kw):
            result = real(*args, **kw)
            _tick(event)
            return result
        return call
    for _event in ('fsync', 'rename', 'unlink', 'mkdir'): setattr(os, _event, _counted(_event, getattr(os, _event)))
"""


@AR.native_trust
class ArchiveExport(unittest.TestCase):
    def test_export_is_protected_until_build_and_cleanup(self):
        import setup_host as setup
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            owner = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit'))
            action = {'kind': 'create', 'target': {}}
            stale = owner.base / '.kit-storage-old'
            owner.base.mkdir(mode=0o700)
            stale.mkdir(parents=True, mode=0o700)

            def export(root, package, kind):
                self.assertFalse(stale.exists())
                self.assertFalse(list(owner.base.glob(".kit-storage-*/package")))
                package.mkdir()
                with self.assertRaisesRegex(setup.archive_init.Blocked, 'another setup is working on the archive'):
                    owner.do_archive(action)
                self.assertTrue(package.exists())

            def build(home, folder, root, package, target):
                self.assertTrue(package.exists())
                with self.assertRaisesRegex(setup.archive_init.Blocked, 'another setup is working on the archive'):
                    with setup.archive_init.locked(home):
                        pass
                return {'notes': []}

            with unittest.mock.patch.object(setup.export_release, 'export', side_effect=OSError(28, 'export failed')):
                with self.assertRaisesRegex(ValueError, 'export failed'):
                    owner.do_archive(action)
            with unittest.mock.patch.object(setup.export_release, 'export', side_effect=export), \
                    unittest.mock.patch.object(setup.archive_init, 'build', side_effect=build) as built:
                owner.do_archive(action)
                built.assert_called_once()
            self.assertEqual([], list(owner.base.glob('.kit-storage-*')))
            with setup.archive_init.locked(home):
                pass


@unittest.skipUnless(AR.GO and sys.version_info >= (3, 13), 'requires Go and Python 3.13 or newer')
class Apply(unittest.TestCase):
    def setUp(self):
        self.bh = BH.BootstrapHostTests()
        self.bh.full_release = BH.needs_full_release(self)
        self.addCleanup(self.bh.doCleanups)
        self.bh.setUp()
        self.base, self.home, self.kit, self.clone = self.bh.base, self.bh.H, self.bh.K, self.bh.C
        self.state, self.own = self.kit / k.STATE, self.home / '.ai-factory-host'
        self.fake = self.private_dir('fake')
        self.kill_plan, self.kill_log = self.fake / 'kill.json', self.fake / 'kill.log'
        tool = self.clone / 'tools/kit.py'; text = tool.read_text()
        self.assertEqual(1, text.count("\nif __name__=='__main__'"))
        tool.write_text(text.replace("\nif __name__=='__main__'", KILLER.format(plan=str(self.kill_plan)) + "\nif __name__=='__main__'"))
        self.script('launchctl', AR.FAKE_LAUNCHCTL.format(d=self.fake))
        tool = self.clone / 'tools/project_archive.py'; text = tool.read_text()
        self.assertEqual(1, text.count("LAUNCHCTL = '/bin/launchctl'"))
        tool.write_text(text.replace("LAUNCHCTL = '/bin/launchctl'", 'LAUNCHCTL = %r' % str(self.fake / 'launchctl')))
        self.sd = self.private_dir('systemd'); (self.sd / 'booted').mkdir(); (self.sd / 'linger').mkdir()
        self.script('systemctl', CW.FAKE_SYSTEMCTL.format(d=self.sd))
        on_linux = '(sys.platform == "darwin" and not os.path.exists(%r))' % str(self.sd / 'linux')  # self.linux() makes this file
        for name, changes in (('project_archive', (("'/usr/bin/systemctl'", repr(str(self.fake / 'systemctl'))), ("'/run/systemd/system'", repr(str(self.sd / 'booted'))),
                                                   ("'/var/lib/systemd/linger'", repr(str(self.sd / 'linger'))), ("if sys.platform == 'darwin' else 'systemd'", 'if %s else "systemd"' % on_linux),
                                                   ('return pwd.getpwuid(os.getuid()).pw_dir', 'return %r' % str(self.home)))),
                              ('host_detect', (("if self.config else sys.platform == 'darwin'", 'if self.config else ' + on_linux),)),
                              ('archive_init', (("    if sys.platform != 'darwin':\n        return out", '    if not %s:\n        return out' % on_linux),))):
            tool = self.clone / 'tools' / (name + '.py'); text = tool.read_text()
            for old, new in changes: self.assertEqual(1, text.count(old), old); text = text.replace(old, new)
            tool.write_text(text)
        tool = self.clone / 'tools/host_detect.py'; text = tool.read_text()
        self.assertEqual(1, text.count("which('codex', path=search_path(self.home))"))  # a Codex of this machine is none of the temporary home
        tool.write_text(text.replace("which('codex', path=search_path(self.home))", "which('codex', path=os.environ['PATH'])"))
        self.rehash()
        self.script('docker', "#!/bin/sh\n[ \"$1\" = context ] && printf 'remote\\tssh://user@host.test\\n'\n")
        self.env = {'PATH': '%s:/usr/bin:/bin' % self.fake, 'HOME': str(self.home), 'LC_ALL': 'C', 'PYTHONDONTWRITEBYTECODE': '1',
                    'TMPDIR': str(self.private_dir('tmp'))}
        self.outputs, self.srv, self.world = [], None, None

    def tearDown(self):
        text = ''.join(self.outputs)
        secrets = [OPERATOR] + (self.world.secrets() if self.world and set(self.world.engine['volumes']) >= AI.VOLUMES else [])
        own = self.home / '.ai-factory-archive'
        for folder in (self.base / 'capture', self.base / 'search', own / 'capture', own / 'search'):
            for path in folder.glob('*'):
                raw = path.read_text() if path.is_file() else ''
                secrets += [json.loads(raw)['secret']] if path.name.endswith('.cred.json') else [raw.strip()] if path.suffix == '.secret' else []
        for secret in secrets: self.assertNotIn(secret, text)

    # --- fixture ---

    def linux(self):
        """From now on the worker and the new archive are set up as on Linux, with the fake systemctl."""
        (self.sd / 'linux').write_text('')

    def is_linux(self): return sys.platform != 'darwin' or (self.sd / 'linux').exists()

    def kit_worker(self):
        """The last step of a new host: without a LaunchAgent per project the Claude queues need the one worker of the kit."""
        return ['worker'] if self.is_linux() else []

    def private_dir(self, name):
        path = self.base / name; path.mkdir(mode=0o700); return path

    def script(self, name, text):
        path = self.fake / name; path.write_text(text); path.chmod(0o755)

    def rehash(self):
        """A new release from the edited clone."""
        digest = lambda p: hashlib.sha256((self.clone / p).read_bytes()).hexdigest()
        path = self.clone / 'release-manifest.json'; manifest = json.loads(path.read_text())
        for e in manifest['files']: e['sha256'] = digest(e['path'])
        path.write_text(json.dumps(manifest, indent=2) + '\n')
        sums = self.clone / 'checksums.sha256'
        sums.write_text(''.join('%s  %s\n' % (digest(n), n) for n in (line.split('  ', 1)[1] for line in sums.read_text().splitlines())))

    def new_release(self):
        with (self.clone / 'README.md').open('a') as f: f.write('\nFixture release change.\n')
        self.rehash()

    def run_json(self, argv, code=None):
        r = subprocess.run([str(x) for x in argv], capture_output=True, text=True, env=self.env, cwd=self.home, stdin=subprocess.DEVNULL)
        self.outputs.append(r.stdout + r.stderr)
        if code is not None: self.assertEqual(code, r.returncode, r.stdout + r.stderr)
        return {**json.loads(r.stdout), 'exit': r.returncode} if r.returncode in (0, 1, 3) else {'status': 'KILLED'}

    dashboard = False

    def setup_command(self, *argv, runner=None):
        if not self.dashboard:
            argv = ('--no-dashboard', *argv)
        return self.run_json([runner or sys.executable, '-B', self.clone / 'tools/bootstrap_host.py', 'setup', '--home', self.home,
                              '--kit', self.kit, '--json', *argv])

    def preview(self, *argv, **kw):
        out = self.setup_command(*argv, **kw)
        self.assertEqual('PREVIEW', out['status'], out)
        return out

    def apply(self, *argv, **kw):
        out = self.setup_command(*argv, '--apply', '--exclusive-window', '--preview-id', self.preview(*argv, **kw)['preview_id'], **kw)
        # No worker runs here, and a test may take longer than the three minutes that a new installation has for its first sign of life.
        if (self.state / A.WORKERS).exists() and not (self.state / 'capture.worker').exists(): self.sign(86400)
        return out

    def applied(self, *argv, **kw):
        out = self.apply(*argv, **kw)
        self.assertEqual('APPLIED', out['status'], (out.get('stopped'), out['reasons'], out.get('done')))
        return out

    def noop(self, *argv, **kw):
        before = self.settled_files()
        out = self.apply(*argv, **kw)
        self.assertEqual(('NOOP', 0, []), (out['status'], out['exit'], out['done']), out)
        self.assertEqual(before, self.settled_files())

    def waits(self, *argv, done=(), **kw):
        """The run did what it could and says what still waits; returns those lines as one text."""
        before = self.settled_files()
        out = self.apply(*argv, **kw)
        self.assertEqual(('INCOMPLETE', 3, list(done)), (out['status'], out['exit'], self.kinds({'done': out['done']})), out)
        if not done: self.assertEqual(before, self.settled_files())
        self.assertTrue(out['waiting'])
        self.last = out
        return '\n'.join(out['waiting'])

    def settled_files(self):
        return {str(p): (p.lstat().st_mtime_ns, None if p.is_symlink() else p.read_bytes()) for top in (self.home, self.kit) for p in top.rglob('*')
                if (p.is_symlink() or p.is_file()) and p != self.state / 'capture.worker'}

    def kinds(self, out):
        return [x['kind'] + (':' + x['project'] if 'project' in x else '') for x in out.get('actions', out.get('done'))]

    def row(self, out, module, project=None):
        [row] = [r for r in out['modules'] if r['module'] == module and r.get('project') == project]
        return row

    def kit_cli(self, *argv): return self.run_json([sys.executable, '-I', '-B', self.kit / 'tools/kit.py', *argv], 0)

    def project(self, command, *argv): return self.kit_cli('project', command, '--root', self.kit, *argv)

    def archive(self, worker='none'):
        """Start the server once and record it, as the owner does."""
        if self.srv is None:
            self.srv = AR.Archive(); self.addCleanup(self.srv.doCleanups); self.srv.base = self.base
            self.srv.token = self.private_dir('ops') / 'operator.json'
            self.srv.token.write_text(json.dumps({'id': 'op-test', 'secret': OPERATOR})); self.srv.token.chmod(0o600)
            self.srv.start_server()
            for name in ('capture', 'search', 'agents', 'logs'): self.private_dir(name)
        extra = ['--agents-dir', self.base / 'agents', '--log-dir', self.base / 'logs'] if worker == 'launchd' else []
        return self.project('archive', '--endpoint', self.srv.endpoint, '--operator-secret-file', self.srv.token, '--capture-dir',
                            self.base / 'capture', '--search-dir', self.base / 'search', '--search-routes',
                            self.kit / A.SEARCH_CLIENT.replace('archive_search.py', 'search-routes.json'), '--worker', worker, *extra, '--apply')

    def engine(self):
        """A docker command with one empty engine; its archive is the real server behind a health report with databases."""
        w = self.world = AI.World.__new__(AI.World)
        w.base, w.home, w.kit, w.fake = self.base, self.home, self.kit, self.private_dir('engine')
        w.install(self.fake / 'docker'); w.edit(lambda s: s.update(server=str(AR.factory_binary())))
        self.addCleanup(lambda: [w.end(c) for e in w.read()['engines'].values() for c in e['containers'].values()])
        self.srv = AR.Archive(); self.srv.endpoint = 'http://127.0.0.1:%d' % w.port
        return w

    def checkout(self, name): return git_init(self.home / 'work' / name)

    def ready(self, worker='none'):
        """Phase 1 by setup itself, then the owner's archive step."""
        self.applied(); self.archive(worker)

    def listed(self): return {e['name']: e for e in json.loads((self.state / P.LIST).read_text())['projects']}

    def assert_captured(self, *names):
        listed = self.listed()
        self.assertEqual(set(names), {n for n, e in listed.items() if e['capabilities']['capture']['enabled']})
        [group] = json.loads((self.home / '.claude/settings.json').read_text())['hooks']['Stop']
        for name in names:
            e = listed[name]
            cap = json.loads(Path(e['archive']['files']['capture_credential']).read_text())
            self.assertEqual(200, self.srv.whoami(e['id'], 'capture', cap['principal_id'], cap['epoch'], cap['secret']))
            event = {'hook_event_name': 'Stop', 'cwd': e['root'], 'session_id': str(uuid.uuid4()), 'transcript_path': e['root'] + '/none.jsonl'}
            for _ in range(3):  # the hook gives up quickly on a busy machine
                r = subprocess.run(shlex.split(group['hooks'][0]['command']), input=json.dumps(event), capture_output=True, text=True, env=self.env)
                if 'TimeoutExpired' not in r.stderr: break
            self.assertIn('bridge_returned', r.stderr)

    def killed(self, words, at, *argv, **plan):
        """Run setup and kill it and the matching child at its `at`-th durable write. False: it has fewer writes."""
        ident = self.preview(*argv)['preview_id']
        self.kill_log.write_text('')
        self.kill_plan.write_text(json.dumps({'words': words, 'log': str(self.kill_log), 'at': at, **plan}))
        try:
            out = self.setup_command(*argv, '--apply', '--exclusive-window', '--preview-id', ident)
        finally:
            self.kill_plan.unlink()
        self.count = self.kill_log.stat().st_size
        if out['status'] == 'KILLED': return True
        self.assertEqual('APPLIED', out['status'], out)
        return False

    def points(self, count, few=4):
        return range(1, count + 1) if FULL else sorted({1 + round(i * (count - 1) / (few - 1)) for i in range(few)})

    def clear_named(self, *argv):
        """The one manual step setup may ask for after a kill: remove temporary files that it names itself."""
        out = self.preview(*argv)
        named = [n for n in out['notes'] if 'by hand' in n]
        if any('unproven' in r or 'temporary files' in r for r in out['reasons']):
            self.assertTrue(named, out)
            for path in named[0].split('by hand: ', 1)[1].split(', '):
                Path(path.replace('<kit>', str(self.kit)).replace('~', str(self.home))).unlink()
            out = self.preview(*argv)
        return out

    def finish(self, *argv):
        self.clear_named(*argv)
        return self.applied(*argv)

    # --- cases ---

    def dashboard_engine(self, archive=False, unavailable=False):
        """Keep the fake Docker objects between setup processes. The archive still uses its own CLI."""
        fixture = load('setup_docker_dashboard', ROOT / 'tests/bootstrap/test_dashboard_init.py')
        tool = self.clone / 'tools/dashboard_init.py'
        with tool.open('a') as f:
            f.write("""
import subprocess
m = sys.modules[__name__]
""" + inspect.getsource(fixture.Docker) + """
real_run = archive.Engine.run
def fake_run(self, *args, data=None, limit=None):
    if self.folder.name != FOLDER:
        return real_run(self, *args, data=data, limit=limit)
    state = self.home / 'dashboard-engine.json'
    cli = Docker()
    cli.engine = 'engine-1'
    if state.exists():
        vars(cli).update(json.loads(state.read_text()))
        if cli.image:
            cli.image = tuple(cli.image)
            cli.images = {key: tuple(value) for key, value in cli.images.items()}
    result = cli.run('', self.home, args, self.context, data, limit, {'BUILDX_CONFIG': str(self.folder / 'buildx')})
    if args[:2] == ('buildx', 'build') and 'publisher' in args:
        (Path(args[args.index('--output') + 1].split('dest=')[1]) / 'factory-dashboard').write_text('#!/bin/sh\\nexit 0\\n')
    if args and args[0] == 'run' and (self.home / 'interrupt').exists():
        os._exit(90)
    if args in cli.writes:
        state.write_text(json.dumps(vars(cli), default=str))
    return result

archive.Engine.run = fake_run
healthy = lambda ids: True
detect.port_problem = lambda port: None
""")
            if unavailable:
                f.write("detect.docker_facts = lambda home, chosen: dict(problem='no docker', cli=None, chosen=chosen, contexts=[])\n")
            elif not archive:
                f.write("""
archive.endpoints = lambda home: {'local': 'unix:///run/docker.sock'}
detect.docker_facts = lambda home, chosen: dict(problem=None, cli='docker', chosen=chosen,
    contexts=[dict(name='local', endpoint='unix:///run/docker.sock', answered=True, answer='local', matches=[], candidates=[], dashboards=[])])
""")
        self.rehash()
        self.dashboard = True

    def test_dashboard_list(self):
        self.dashboard_engine()
        self.dashboard = False
        self.applied()
        one, two = self.checkout('Alpha'), self.checkout('alpha.two')
        for path in (one, two):
            self.project('install', '--project', path, '--no-capture', '--apply')
        self.dashboard = True
        out = self.apply()
        self.assertEqual('APPLIED', out['status'], out.get('stopped'))
        self.assertEqual(['dashboard', 'pointer:Alpha', 'pointer:alpha.two'], self.kinds(out), out)
        self.assertEqual('PRESENT', self.row(out, 'dashboard')['state'])
        self.assertEqual(['alpha', 'alpha-two'], [e['capabilities']['dashboard']['id'] for e in self.listed().values()])
        self.noop()
        self.project('install', '--project', one, '--no-dashboard', '--apply')
        self.assertEqual('OUTDATED', self.row(self.preview(), 'dashboard')['state'])
        self.assertEqual(['dashboard'], self.kinds(self.applied()))
        self.assertNotIn('dashboard', self.listed()['Alpha']['capabilities'])
        self.noop()
        self.project('remove', '--id', self.listed()['alpha.two']['id'], '--apply')
        self.assertEqual(['dashboard'], self.kinds(self.applied()))
        self.noop()

    def test_dashboard_refresh_after_permission_approval(self):
        self.dashboard_engine()
        self.applied()
        self.project('install', '--project', self.checkout('one'), '--no-capture', '--apply')
        self.applied()
        settings = self.home / '.claude/settings.json'
        config = json.loads(settings.read_text())
        config.setdefault('permissions', {}).setdefault('allow', []).append('Read(./fixture)')
        settings.write_text(json.dumps(config))
        self.project('install', '--project', self.checkout('two'), '--no-capture', '--dashboard-id', 'two', '--apply')
        self.assertEqual(['dashboard'], self.kinds(self.applied()))
        self.assertEqual(config, json.loads(settings.read_text()))
        self.noop()

    def test_dashboard_refresh_without_reminder(self):
        self.dashboard_engine()
        self.applied()
        self.project('install', '--project', self.checkout('one'), '--no-capture', '--apply')
        self.applied()
        self.project('dashboard', '--no-reminder', '--home', self.home, '--apply')
        self.project('install', '--project', self.checkout('two'), '--no-capture', '--dashboard-id', 'two', '--apply')
        self.assertEqual(['dashboard'], self.kinds(self.applied()))
        self.assertFalse((self.state / P.REMINDER_REG).exists())
        self.noop()

    def test_dashboard_in_one_run_with_archive(self):
        self.dashboard_engine(archive=True)
        world = self.engine()
        alpha, beta = self.checkout('Alpha.X'), self.checkout('alpha_X')
        args = ('--project', alpha, '--project', beta, '--archive-port', world.port, '--python', sys.executable)
        out = self.applied(*args)
        self.assertEqual(['create', 'install:Alpha.X', 'install:alpha_X', 'dashboard', 'pointer:Alpha.X', 'pointer:alpha_X'],
                         [kind for kind in self.kinds(out) if kind.split(':')[0] in ('create', 'install', 'dashboard', 'pointer')])
        from dashboard_init import FOLDER, RECORD
        self.assertEqual('default', k.read_json(self.home / FOLDER / RECORD)['context'])
        self.assertEqual('alpha-x-2', self.listed()['alpha_X']['capabilities']['dashboard']['id'])
        self.noop(*args)
        more = self.checkout('alpha.more')
        self.applied('--project', more)
        self.assertEqual('alpha-more', self.listed()['alpha.more']['capabilities']['dashboard']['id'])
        self.noop()
        self.dashboard = False
        old = self.checkout('Old')
        self.project('install', '--project', old, '--no-capture', '--apply')
        self.dashboard = True
        self.assertNotIn('dashboard', self.listed()['Old']['capabilities'])
        self.noop()

    def test_dashboard_recovery(self):
        self.dashboard_engine()
        self.applied()
        one, two = self.checkout('one'), self.checkout('two')
        for path in (one, two):
            self.project('install', '--project', path, '--no-capture', '--apply')
        self.assertTrue(self.killed(['dashboard-import', '--apply'], 1))
        self.assertTrue(self.killed(['project dashboard ', '--apply'], 1))
        self.assertTrue((self.state / P.DB.GENERATED).is_file())
        self.assertFalse((self.state / P.DB.CONFIG).exists())
        marker = self.home / 'interrupt'
        marker.touch()
        self.assertEqual('KILLED', self.apply()['status'])
        marker.unlink()
        self.assertTrue(self.killed(['project install', str(two), '--apply'], 1))
        self.assertEqual(['pointer:two'], self.kinds(self.applied()))
        self.noop()
        generated = self.state / P.DB.GENERATED
        saved = generated.read_bytes()
        generated.write_bytes(b'[]')
        self.assertIn('Delete', str(self.apply()))
        generated.unlink()
        self.applied()
        self.assertEqual(saved, generated.read_bytes())
        self.project('dashboard', '--remove', '--apply')
        self.assertEqual(['dashboard'], self.kinds(self.applied()))
        self.noop()
        block = one / 'AGENTS.local.md'
        previous = block.read_text()
        block.write_text(previous.replace('Dashboard status for this project: id `one`', 'Dashboard status for this project: id `other`'))
        self.assertNotEqual(previous, block.read_text())
        (one / 'CLAUDE.local.md').unlink()
        (one / 'CLAUDE.local.md').symlink_to(block)
        out = self.apply()
        self.assertEqual(0, out['exit'])
        self.assertEqual('NOOP', out['status'])
        self.assertEqual([], out['done'])
        self.assertIn('project install', ' '.join(out['notes']))
        self.assertIn('pointer:one', self.kinds(self.preview()))

    def test_dashboard_waits_for_docker(self):
        self.dashboard_engine(unavailable=True)
        self.dashboard = False
        self.applied()
        self.project('install', '--project', self.checkout('one'), '--no-capture', '--apply')
        self.dashboard = True
        out = self.apply()
        self.assertEqual(3, out['exit'], out)
        self.assertEqual('WAITING_OWNER', self.row(out, 'dashboard')['state'])
        self.assertNotIn('dashboard', self.listed()['one']['capabilities'])
        self.dashboard = False
        self.noop()

    def test_archive_build_from_package(self):
        from storage_source import FOLDER, SERVER
        w = self.engine()
        args = ('--archive-port', w.port)
        package = self.clone / FOLDER
        manifest = package / 'release-manifest.json'
        release = hashlib.sha256(manifest.read_bytes()).hexdigest()
        self.own.mkdir(mode=0o700, exist_ok=True)
        abandoned = self.own / '.kit-storage-interrupted'
        abandoned.mkdir(mode=0o700)
        (abandoned / 'partial').touch()
        self.applied(*args)
        self.assertEqual([], list(self.own.glob('.kit-storage-*')))
        build, = [argv for name, argv in w.calls() if name == 'buildx build']
        self.assertIn('.kit-storage-', build[-1])
        self.assertFalse(Path(build[-1]).exists())
        self.assertTrue(build[-1].endswith(str(SERVER)))
        self.assertEqual(w.record()['release'], release)
        self.assertNotEqual(release, hashlib.sha256((self.clone / 'release-manifest.json').read_bytes()).hexdigest())
        self.assertEqual(w.record()['images']['server']['tag'], build[build.index('-t') + 1])
        self.assertIn(release[:12], build[build.index('-t') + 1])
        self.assertIn(release, build[build.index('--label') + 1])

    def test_archive_preview_needs_checkout(self):
        from storage_source import FOLDER
        w = self.engine()
        shutil.rmtree(self.clone / FOLDER)
        wanted = ('--archive-port', w.port, '--project', self.checkout('alpha'))
        out = self.preview(*wanted)
        self.assertEqual(['phase1'], self.kinds(out))
        self.assertIn('checkout', self.row(out, 'archive')['action'])
        self.assertIn('archive', self.row(out, 'project', 'alpha')['action'])
        self.assertIn('checkout', ' '.join(out['reasons']))
        self.assertIn('checkout', self.waits(*wanted, done=['phase1']))
        self.assertEqual([], w.writes())

    def test_new_host_with_a_new_archive_in_one_run(self):
        w, alpha = self.engine(), self.checkout('alpha')
        runner = OLD_PYTHON or sys.executable
        wanted = ('--project', alpha, '--capture', alpha, '--archive-port', w.port, '--python', sys.executable)
        before = self.settled_files()
        out = self.preview(*wanted, runner=runner)
        self.assertEqual((before, False, []), (self.settled_files(), self.kit.exists(), w.writes()))
        steps = ['phase1', 'create', 'configure', 'install:alpha', 'register', 'enable:alpha'] + self.kit_worker()
        self.assertEqual(steps, self.kinds(out))
        for text in ('in Docker context default on port %d' % w.port, 'needs the network', 'run bootstrap_host.py backup'):
            self.assertIn(text, out['actions'][1]['what'])
        self.assertEqual('after the actions listed before it', self.row(out, 'project', 'alpha')['action'])
        self.assertNotIn('waits for: archive', self.row(out, 'claude capture', 'alpha')['action'])
        out = self.applied(*wanted, runner=runner)
        self.assertEqual(steps, self.kinds(out))
        self.assertEqual((['PRESENT', 'PRESENT'], []), ([self.row(out, m)['state'] for m in ('archive', 'archive configuration')], w.problems()))
        for text in ('compose -p ai-factory-storage -f ~/.ai-factory-archive/compose.json down', 'run bootstrap_host.py backup', 'ai-factory-storage-pgdata'):
            self.assertIn(text, ' '.join(out['notes']))
        self.assert_captured('alpha')
        config = k.read_json(self.state / 'archive.json')
        self.assertEqual((self.srv.endpoint, 'none' if self.is_linux() else 'launchd'), (config['endpoint'], config['worker']['kind']))
        if self.is_linux(): self.assert_worker_runs()
        else: self.assertEqual([A.LABEL.format(name='alpha')], (self.fake / 'loaded').read_text().split())
        values = w.secrets()
        kept = [p for top in (self.home, self.kit, Path(self.env['TMPDIR'])) for p in top.rglob('*') if p.is_file() and not p.is_symlink()
                and any(v.encode() in p.read_bytes() for v in values)]
        self.assertEqual([w.folder / 'operator.json'], kept)
        start = len(w.calls())
        self.noop(*wanted, runner=runner)
        self.assertEqual([], w.writes(start))
        # Start still uses the recorded image from an older release without its source.
        from storage_source import FOLDER
        shutil.rmtree(self.clone / FOLDER)
        # The archive is stopped: the same command starts it, then goes on.
        w.down()
        beta = self.checkout('beta')
        self.assertEqual(['start', 'install:beta', 'enable:beta'], self.kinds(self.applied('--project', beta)))
        self.assert_captured('alpha', 'beta')
        self.assertEqual([], w.problems())
        # Its containers are gone and Docker is off: nothing runs and nothing is replaced.
        w.down(); w.edit(lambda s: s['contexts']['default'].__setitem__(1, None))
        self.assertIn('project [gamma] is MISSING', self.waits('--project', self.checkout('gamma')))
        self.assertIn('does not answer', self.row(self.last, 'archive')['reason'])
        config = (self.state / 'archive.json').rename(self.base / 'kept.json')
        waiting = self.waits()  # also when nothing else was asked for
        self.assertTrue(waiting.startswith('archive is STOPPED: ') and 'does not answer' in waiting, waiting)
        self.assertEqual([], self.preview()['actions'])  # the kit is not connected to an archive that does not answer
        config.rename(self.state / 'archive.json')
        w.edit(lambda s: s['contexts']['default'].__setitem__(1, 'engine-1'))
        # Started again only where it is, and only in the state that was approved.
        out = self.preview('--context', 'other')
        self.assertEqual([], out['actions']); self.assertIn('is in Docker context default, not in other', ' '.join(out['reasons']))
        self.assertIn('use it there', self.waits('--context', 'other'))
        out = self.preview()
        self.assertEqual('start the archive in Docker context default on port %d again' % w.port, out['actions'][0]['what'])
        self.assertEqual(['start'], self.kinds(self.applied()))
        self.assertIn('use it there', self.waits('--context', 'other'))  # also while it works
        # Without the record the same archive is one of the owner, as an older release of setup sees it.
        (w.folder / 'archive-init.json').unlink()
        out = self.preview()
        self.assertEqual(('EXTERNAL', []), (self.row(out, 'archive')['state'], out['actions']))

    def forget(self, w):
        """Back to a kit without an archive; only for a test."""
        w.down(); w.edit_engine(lambda e: e.update(volumes={}, images={}))
        shutil.rmtree(w.folder, ignore_errors=True); shutil.rmtree(self.state / P.BACKUPS, ignore_errors=True)
        for path in (self.state / 'archive.json', self.state / P.MARKER, w.fake / 'server-token'): path.unlink(missing_ok=True)
        shutil.rmtree(w.fake / 'server-state', ignore_errors=True)

    def test_kill_between_the_archive_actions(self):
        """In the setup process while it creates, in the child that connects the kit, and in the first project after both."""
        w = self.engine(); port = ('--archive-port', w.port)
        self.applied_phase1(port)
        own = {'while': str(w.folder / 'archive-init.json')}
        self.assertFalse(self.killed(['bootstrap_host.py'], 0, *port, **own))
        inside = self.count
        self.forget(w)
        self.assertFalse(self.killed(['project archive', '--apply'], 0, *port))
        connect, seen = self.count, set()
        self.assertGreater(min(inside, connect), 3)
        for words, points, more in ((['bootstrap_host.py'], self.points(inside), own), (['project archive', '--apply'], self.points(connect), {})):
            for at in points:
                with self.subTest(words=words, write=at):
                    self.forget(w)
                    self.assertTrue(self.killed(words, at, *port, **more))
                    out = self.clear_named(*port)
                    state, kinds = self.row(out, 'archive')['state'], self.kinds(out)
                    seen.add(state)
                    self.assertIn((state, [x for x in kinds if x != 'restore']), (
                        ('PARTIAL', ['finish', 'configure']), ('PRESENT', ['configure']), ('PRESENT', [])))
                    if state == 'PARTIAL':
                        self.assertEqual('finish the interrupted archive in Docker context default on port %d; if it does not start, delete its '
                                         'containers and volumes (nothing was stored in it) and create it again on port %d' % (w.port, w.port),
                                         out['actions'][0]['what'])
                    if kinds: self.applied(*port)
                    self.noop(*port)
                    self.assertEqual([], w.problems())
        self.assertEqual({'PARTIAL', 'PRESENT'}, seen)
        for number, words in enumerate((['--capture-spec', '--execute'], ['project install', '--apply'], ['project capture', '--apply'])):
            with self.subTest(words=words):
                wanted = ('--project', self.checkout('p%d' % number))
                self.assertTrue(self.killed(words, 4, *wanted)); self.finish(*wanted)
        self.assert_captured(*self.listed())
        self.noop()

    def applied_phase1(self, argv):
        """Phase 1 while no engine answers, so that no archive is created yet."""
        self.world.edit(lambda s: s['contexts']['default'].__setitem__(1, None))
        self.assertEqual(['phase1'], self.kinds(self.applied(*argv)))
        self.world.edit(lambda s: s['contexts']['default'].__setitem__(1, 'engine-1'))

    def test_an_archive_that_waits_or_changes(self):
        w = self.engine(); port, alpha = ('--archive-port', w.port), self.checkout('alpha')
        wanted = ('--project', alpha, *port)
        first = self.preview(*wanted)
        for argv in ((*wanted, '--new-archive'), ('--project', alpha, '--archive-port', AI.free_port())):
            self.assertNotEqual(first['preview_id'], self.preview(*argv)['preview_id'])
        # The same context leads to another engine: the text is the same, the approved target is not.
        w.context('default', 'engine-2')
        again = self.preview(*wanted)
        self.assertEqual((first['actions'], False), (again['actions'], first['preview_id'] == again['preview_id']))
        out = self.setup_command(*wanted, '--apply', '--exclusive-window', '--preview-id', first['preview_id'])
        self.assertEqual(('BLOCKED', []), (out['status'], out['done']))
        w.context('second', 'engine-1')
        waits = self.waits(*wanted, done=['phase1'])
        for text in ('choose one with --context', 'project [alpha] is MISSING'): self.assertIn(text, waits)
        self.assertEqual([], w.writes())
        # A refused step keeps its reason, and the next command finishes the archive, here on another port.
        chosen = ('--project', alpha, '--context', 'second')
        w.edit(lambda s: s.update(fail=['compose -p']))
        out = self.apply(*chosen, *port)
        self.assertEqual(('BLOCKED', 1, []), (out['status'], out['exit'], out['done']))
        self.assertIn('docker compose up failed', out['stopped'])
        self.assertNotIn('did not become healthy', out['stopped'])
        w.edit(lambda s: s.update(fail=[]))
        old = w.port
        w.port = AI.free_port(); self.srv.endpoint = 'http://127.0.0.1:%d' % w.port; (w.fake / 'server-token').unlink(missing_ok=True)
        one, other = (self.preview(*chosen, '--archive-port', p) for p in (old, w.port))
        for out, port_now in ((one, old), (other, w.port)):
            self.assertIn('context second on port %d; ' % old, out['actions'][0]['what'])
            self.assertTrue(out['actions'][0]['what'].endswith('create it again on port %d' % port_now))
        self.assertNotEqual(one['preview_id'], other['preview_id'])
        out = self.applied(*chosen, '--archive-port', w.port)
        self.assertEqual(['finish', 'configure', 'install:alpha', 'register', 'enable:alpha'] + self.kit_worker(), self.kinds(out))
        self.assertEqual((w.port, []), (w.record()['port'], w.problems()))
        self.assert_captured('alpha')

    def test_an_unfinished_archive_of_another_run(self):
        w = self.engine(); port = ('--archive-port', w.port)
        self.applied_phase1(port)
        w.edit(lambda s: s.update(fail=['compose -p']))
        self.assertEqual('BLOCKED', self.apply(*port)['status'])
        first, run = self.preview(*port), w.record()['run']
        self.assertEqual('BLOCKED', self.apply(*port)['status'])  # another setup leaves another unfinished one
        self.assertNotEqual(run, w.record()['run'])
        w.edit(lambda s: s.update(fail=[]))
        self.assertEqual(first['actions'], self.preview(*port)['actions'])
        start, record = len(w.calls()), w.record()
        out = self.setup_command(*port, '--apply', '--exclusive-window', '--preview-id', first['preview_id'])
        self.assertEqual(('BLOCKED', [], [], record), (out['status'], out['done'], w.writes(start), w.record()))
        self.assertIn('something changed since the preview', out['stopped'])
        # Another engine is chosen: nothing at all runs, and the owner is told where the archive is.
        w.context('second', 'engine-2'); alpha = self.checkout('alpha')
        waits = self.waits('--project', alpha, '--context', 'second')
        self.assertEqual('left out: see the reasons', self.row(self.last, 'archive')['action'])
        for text in ('unfinished archive of this kit is in Docker context default, not in second', 'finish it there', 'archive is PARTIAL'):
            self.assertIn(text, waits)
        # Its engine is off: a step of the owner is needed.
        w.edit(lambda s: s['contexts']['default'].__setitem__(1, None))
        self.assertIn('archive is PARTIAL', self.waits(*port))
        self.assertEqual((record, []), (w.record(), w.writes(start)))
        w.edit(lambda s: s['contexts']['default'].__setitem__(1, 'engine-1'))
        self.assertEqual(['finish', 'configure'], self.kinds(self.applied(*port)))
        self.assertEqual([], w.problems())

    def test_no_archive_for_a_kit_that_waits(self):
        w = self.engine(); self.applied_phase1(('--archive-port', w.port))
        (self.kit / 'README.md').write_text('mine')
        out = self.preview('--archive-port', w.port)
        self.assertEqual([], out['actions'])
        for module in ('archive', 'archive configuration'): self.assertEqual('waits for: kit', self.row(out, module)['action'])
        self.assertIn('archive is MISSING', self.waits('--archive-port', w.port, '--new-archive'))
        self.assertEqual([], w.writes())

    def test_an_unexpected_error_of_the_archive_stops_the_run(self):
        from unittest.mock import patch
        import setup_host
        s = setup_host.Setup.__new__(setup_host.Setup)
        s.home, s.root, s.run_notes = self.home, self.kit, []
        for error, expected in ((AttributeError(OPERATOR), setup_host.Stop), (setup_host.archive_init.Blocked('why'), setup_host.archive_init.Blocked), (None, None)):
            s.docker = 'facts of before'
            with patch.object(setup_host.archive_init, 'start', side_effect=error, return_value={'notes': ['n']}):
                if expected:
                    with self.assertRaises(expected) as caught: s.do_start({'kind': 'start', 'target': {}})
                    self.assertNotIn(OPERATOR, str(caught.exception))
                else:
                    s.do_start({'kind': 'start', 'target': {}})
            self.assertIsNone(s.docker)
        self.assertEqual(['n'], s.run_notes)

    @BH.full_release  # Cover setup with the complete release.
    def test_new_host_in_two_runs(self):
        self.bh.assert_full_release()
        before = self.settled_files()
        out = self.preview()
        self.assertEqual((before, False), (self.settled_files(), self.kit.exists()))
        self.assertEqual(['phase1'], self.kinds(out))
        self.assertEqual(['kit', 'python pin', 'instructions', 'skills', 'routing'], out['actions'][0]['modules'])
        self.assertIn('close every running', ' '.join(out['notes']))
        for argv in (('--apply',), ('--apply', '--exclusive-window', '--preview-id', '0' * 64)):
            self.assertEqual('BLOCKED', self.setup_command(*argv)['status'])
        self.assertEqual((before, False), (self.settled_files(), self.kit.exists()))
        done = self.applied()
        for module in ('kit', 'python pin', 'instructions', 'skills', 'routing'):
            self.assertEqual('PRESENT', self.row(done, module)['state'], self.row(done, module))
        self.assertEqual({'core', 'skills', 'graphify', 'capture-bridge', 'codex-capture', 'search-client'},
                         set(k.read_json(self.state / 'installed.json')['components']))
        alpha, beta = self.checkout('alpha'), self.checkout('beta')
        wanted = ('--project', alpha, '--project', beta)
        out = self.preview(*wanted)
        self.assertEqual([], out['actions'])  # no archive yet
        self.assertIn('waits for: archive', self.row(out, 'project', 'alpha')['action'])
        self.assertIn('kit.py project archive', self.row(out, 'archive configuration')['action'])
        waits = self.waits(*wanted)
        for text in ('project [alpha] is MISSING', 'claude capture [beta] is MISSING', 'waits for: archive'): self.assertIn(text, waits)
        self.archive()
        out = self.applied(*wanted)
        self.assertEqual(['install:alpha', 'install:beta', 'register', 'enable:alpha', 'enable:beta', 'worker'], self.kinds(out))
        self.assert_captured('alpha', 'beta')
        self.assertEqual(0o600, (self.own / 'capture-spec.json').stat().st_mode & 0o777)
        self.assertEqual(0o700, self.own.stat().st_mode & 0o777)
        self.noop(*wanted)
        self.assertEqual(['install:gamma', 'enable:gamma'], self.kinds(self.applied('--project', self.checkout('gamma'))))
        self.assert_captured('alpha', 'beta', 'gamma')
        self.srv.stop_server()
        self.noop()  # an archive of the owner that is stopped is no step of this command
        delta = self.checkout('delta')
        out = self.preview('--project', delta)
        self.assertEqual([], out['actions'])
        self.assertIn('waits for: archive', self.row(out, 'project', 'delta')['action'])
        self.assertIn('project [delta] is MISSING', self.waits('--project', delta))
        self.assertIn('no listed project has this name', self.waits('--capture', 'nobody'))

    @BH.full_release  # Upgrade an older kit to the complete release.
    def test_older_kit_two_listed_projects_and_an_old_runner(self):
        """The PC: an older kit of two components, an archive on another port, two projects with capture off, Python 3.9 as runner."""
        package = self.base / 'older'
        import export_release
        export_release.export(self.clone, package)
        argv = ['install', '--package', package, '--root', self.kit, '--component', 'core', '--component', 'search-client']
        tool = [sys.executable, '-I', '-B', package / 'tools/kit.py']
        plan = self.run_json([*tool, *argv], 0)
        self.run_json([*tool, *argv, '--execute', '--exclusive-window', '--plan-id', plan['plan_id']], 0)
        self.archive()
        one, two = self.checkout('one'), self.checkout('two')
        for root in (one, two): self.project('install', '--project', root, '--no-capture', '--apply')
        before = self.listed()
        self.new_release()
        runner = OLD_PYTHON
        # An interpreter that is too old: nothing at all is written.
        files = self.settled_files()
        if runner:
            self.assertIn('not Python 3.13 or newer', self.waits('--capture', 'one', '--python', runner, runner=runner))
            self.assertEqual('WAITING_OWNER', self.row(self.last, 'python pin')['state'])
            self.assertEqual(files, self.settled_files())
        argv = ('--capture', 'one', '--python', sys.executable)
        out = self.preview(*argv, runner=runner)
        self.assertEqual(['phase1', 'register', 'enable:one', 'worker'], self.kinds(out))
        self.assertIn('replace', out['actions'][0]['what'])
        self.assertIn('may be older', out['releases']['relation'])
        self.applied(*argv, runner=runner)
        self.assert_captured('one')
        self.assertEqual(before['two'], self.listed()['two'])
        self.noop(*argv, runner=runner)
        self.assertEqual(['enable:two'], self.kinds(self.applied('--capture', two)))
        self.assert_captured('one', 'two')

    # --- Codex capture ---

    def codex(self, *argv): return self.project('codex', *argv)

    def codex_ran(self, *events):
        """What Codex does after the owner's review: it runs the registered commands."""
        hooks = json.loads((self.home / '.codex/hooks.json').read_text())['hooks']
        for name in events:
            text = {'prompt': 'question'} if name == 'UserPromptSubmit' else {'last_assistant_message': 'answer', 'stop_hook_active': False}
            event = {'session_id': 's', 'turn_id': 't', 'cwd': str(self.home), 'hook_event_name': name, **text}
            subprocess.run(['/bin/sh', '-c', hooks[name][-1]['hooks'][0]['command']], input=json.dumps(event), text=True, check=True,
                           capture_output=True, env=self.env, timeout=30)

    def test_codex_from_an_empty_home(self):
        """One preview and one apply; what is left is the owner's review in Codex. After both hooks ran nothing is left."""
        w, alpha = self.engine(), self.checkout('alpha')
        self.script('codex', '#!/bin/sh\nexit 97\n')
        wanted = ('--project', alpha, '--capture', alpha, '--archive-port', w.port, '--python', sys.executable)
        before = self.settled_files()
        out = self.preview(*wanted)
        steps = ['phase1', 'create', 'configure', 'install:alpha', 'register', 'enable:alpha', 'codex:alpha', 'worker']
        self.assertEqual((before, steps), (self.settled_files(), self.kinds(out)))
        self.assertIn('only after you trust them', out['actions'][-2]['what']); self.assertIn('systemd user service' if self.is_linux() else 'LaunchAgent', out['actions'][-1]['what'])
        waits = self.waits(*wanted, done=steps)
        self.assertEqual(1, len(self.last['waiting']), waits)
        for text in ('codex capture [alpha] is WAITING_OWNER', 'not run yet: UserPromptSubmit, Stop', 'open /hooks in Codex', '"AI Factory Codex capture"'):
            self.assertIn(text, waits)
        self.assert_captured('alpha')
        self.waits(*wanted)  # says so again and does nothing
        self.codex_ran('Stop')
        self.assertIn('not run yet: UserPromptSubmit', self.waits(*wanted))
        self.codex_ran('UserPromptSubmit')
        self.noop(*wanted)
        self.assertIn('both hooks have run', self.row(self.preview(*wanted), 'codex capture', 'alpha')['reason'])
        beta = self.checkout('beta')  # the hooks are the same, so nothing has to be reviewed again
        self.assertEqual(['install:beta', 'enable:beta', 'codex:beta'], self.kinds(self.applied('--project', beta)))
        self.noop('--project', beta, *wanted)

    def test_codex_states_of_a_listed_project(self):
        self.applied(); alpha, beta = self.checkout('alpha'), self.checkout('beta'); wanted = ('--project', alpha)
        uses = self.home / '.codex/config.toml'; uses.write_text(''); out = self.preview(*wanted); uses.unlink()
        self.assertEqual([], self.kinds(out))  # it waits with the capture it needs
        self.assertIn('waits for: ', self.row(out, 'codex capture', 'alpha')['action']); self.archive()
        self.assertEqual(['install:alpha', 'register', 'enable:alpha', 'worker'], self.kinds(self.applied(*wanted)))  # Codex is not used here
        self.assertIn('Codex was not found', self.row(self.preview(*wanted), 'codex capture', 'alpha')['reason']); self.noop(*wanted)
        uses.write_text('')
        self.assertEqual([], self.kinds(self.preview()))  # not asked for
        self.assertEqual('OFF', self.row(self.preview(), 'codex capture', 'alpha')['state'])
        self.waits(*wanted, done=['codex:alpha']); self.noop()
        self.env['CODEX_HOME'] = str(self.base / 'elsewhere')
        self.assertIn('CODEX_HOME is set to', self.row(self.preview(*wanted), 'codex capture', 'alpha')['reason']); del self.env['CODEX_HOME']
        self.codex_ran('Stop', 'UserPromptSubmit'); self.noop(*wanted)
        hooks = self.home / '.codex/hooks.json'; good = hooks.read_bytes()
        # The hooks are gone, changed or doubled: never repaired without the owner, and never silent.
        doc = json.loads(good); del doc['hooks']['Stop']; hooks.write_text(json.dumps(doc))
        text = self.waits(*wanted); self.assertIn('the Stop hook is missing', text); self.assertIn('kit.py project codex --project', text)
        doc = json.loads(good); doc['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': '/x/codex-capture-hook.sh'}]})
        hooks.write_text(json.dumps(doc)); self.assertIn('captured twice', self.waits(*wanted))
        hooks.write_text('{'); self.assertIn('cannot be read', self.waits(*wanted)); hooks.write_bytes(good)
        own = alpha / '.codex/hooks.json'; own.parent.mkdir()
        own.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': '/x/codex-capture-hook.sh'}]}]}}))
        self.assertIn('captured twice', self.waits(*wanted)); own.unlink(); self.noop(*wanted)
        record = self.state / P.CODEX_STATE; raw = record.read_bytes(); k.atomic(record, b'{')
        self.assertIn('cannot be', self.waits(*wanted)); k.atomic(record, raw); self.noop(*wanted)
        # A project whose Claude capture the kit does not manage has no credential for Codex.
        (beta / '.claude').mkdir()
        (beta / '.claude/settings.json').write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': '/x/claude-code-stop-hook.sh'}]}]}}))
        self.applied('--project', beta)
        self.assertEqual('OFF', self.row(self.preview('--project', beta), 'codex capture', 'beta')['state'])
        self.assertIn('no capture credential', self.row(self.preview('--project', beta), 'codex capture', 'beta')['reason'])
        self.srv.stop_server()
        self.assertEqual('STOPPED', self.row(self.preview(), 'codex capture', 'alpha')['state'])

    def test_the_kit_report_about_codex_is_no_project(self):
        import setup_host
        from types import SimpleNamespace
        row = {'capture': 'Codex', 'status': 'PROBLEM', 'problem': 'a hook is missing', 'fix': 'the command'}
        s = SimpleNamespace(table={'notes': []}, run_notes=[], checked=[row], text=str, reasons=[])
        self.assertEqual(['Codex capture: a hook is missing -> the command'], setup_host.Setup.report(s)['notes'])

    def test_codex_needs_the_claude_capture_of_the_kit(self):
        """The rows decide: a Claude capture that is not the kit's own gives no credential, whatever else is good."""
        import setup_host
        for state, missing in (('PRESENT', []), ('EXTERNAL', ['claude capture'])):
            s = setup_host.Setup.__new__(setup_host.Setup); s.actions, s.left_out = [], []
            s.text = str
            s.s = unittest.mock.Mock(rows=[{'module': m, 'state': 'PRESENT', 'reason': '', 'action': ''} for m in setup_host.detect.NEEDS
                                           if m not in ('claude capture', 'codex capture')]
                                     + [{'module': 'kit', 'state': 'PRESENT', 'reason': '', 'action': ''}, {'module': 'project list', 'state': 'PRESENT', 'reason': '', 'action': ''},
                                        {'module': 'claude capture', 'project': 'alpha', 'state': state, 'reason': '', 'action': ''}])
            self.assertEqual(missing, s.ready('codex capture', 'alpha'))

    def test_an_owner_step_is_the_end_of_two_actions_only(self):
        import setup_host
        s = setup_host.Setup.__new__(setup_host.Setup); s.row = lambda module, project: {'state': 'WAITING_OWNER', 'reason': 'r'}
        for kind, settled in (('codex', True), ('worker', True), ('enable', False), ('install', False)):
            self.assertEqual(settled, s.unsettled({'kind': kind, 'modules': ['m'], 'project': None}) is None, kind)

    def test_codex_hooks_of_another_origin_stay_alone(self):
        """The owner's host: its table, actions and exit code do not change for hooks that the kit did not register."""
        self.ready(); alpha = self.checkout('alpha'); (self.home / '.codex/config.toml').write_text('')
        hooks = self.home / '.codex/hooks.json'; mapping = self.fake / 'map.json'
        credential = self.fake / 'c.json'; credential.write_text('{}')
        mapping.write_text(json.dumps({'projects': [{'root': str(self.checkout('mine')), 'project': 'p', 'source_instance': 's', 'credential_file': str(credential)}]}))
        for command in ('AF_CODEX_CATCHER_MAP=%s /x/codex-capture-hook.sh' % mapping, '/x/codex-capture-hook.sh'):
            with self.subTest(command=command.split()[-2:]):
                hooks.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}})); raw = hooks.read_bytes()
                out = self.preview('--project', alpha)
                self.assertNotIn('codex:alpha', self.kinds(out))
                self.assertEqual('EXTERNAL', self.row(out, 'codex capture')['state'])
                if out['actions']: self.assertEqual(['install:alpha', 'register', 'enable:alpha', 'worker'], self.kinds(self.applied('--project', alpha)))
                self.noop('--project', alpha)
                self.assertEqual('OFF' if 'MAP' in command else 'CONFLICT', self.row(self.preview('--project', alpha), 'codex capture', 'alpha')['state'])
                self.assertEqual(raw, hooks.read_bytes()); self.assertFalse((self.state / P.CODEX_STATE).exists())

    def test_kill_at_writes_of_the_codex_step(self):
        self.ready(worker='launchd'); (self.home / '.codex/config.toml').write_text('')
        words = ['project codex', '--apply']; root = self.checkout('alpha'); wanted = ('--project', root)
        self.waits(*wanted, done=['install:alpha', 'register', 'enable:alpha', 'codex:alpha', 'worker'])
        def off(): self.codex('--all', '--disable', '--apply', '--plan-id', self.codex('--all', '--disable')['plan_id'])
        off(); at = 0
        while True:
            at += 1
            ident = self.preview(*wanted)['preview_id']
            self.kill_log.write_text(''); self.kill_plan.write_text(json.dumps({'words': words, 'log': str(self.kill_log), 'at': at}))
            try: out = self.setup_command(*wanted, '--apply', '--exclusive-window', '--preview-id', ident)
            finally: self.kill_plan.unlink()
            if out['status'] != 'KILLED': break
            with self.subTest(write=at):
                out = self.clear_named(*wanted)
                self.assertEqual((self.state / P.MARKER).exists(), 'restore' in self.kinds(out), self.kinds(out))
                self.assertIn(self.kinds(out)[-1:], ([], ['codex:alpha']))
                self.waits(*wanted, done=self.kinds(out))
                self.assertFalse((self.state / P.MARKER).exists())
                self.assertIsNone(self.project('list')['codex_capture'].get('problem'))
                off()
        self.assertEqual(('INCOMPLETE', 3), (out['status'], out['exit'])); self.assertGreater(at, 5)

    def unit(self): return self.home / '.config/systemd/user/ai-factory-capture.service'

    def assert_worker_runs(self):
        self.assertEqual(self.unit().read_bytes(), (self.sd / 'running').read_bytes())
        self.assertIn('kit/runtime/storage/deploy/capture-bridge/capture_worker.py', self.unit().read_text())
        self.assertTrue(json.loads((self.state / A.WORKERS).read_text())['started'])

    def sign(self, ahead):
        path = self.state / 'capture.worker'; path.touch(mode=0o600); when = time.time() + ahead; os.utime(path, (when, when))

    def test_a_worker_from_an_empty_linux_home(self):
        """One preview, one apply: only the review in Codex is left. The archive record keeps the kind that an older kit knows."""
        self.linux(); w, alpha = self.engine(), self.checkout('alpha'); self.script('codex', '#!/bin/sh\nexit 97\n')
        self.env['XDG_RUNTIME_DIR'] = str(self.sd / 'session')
        wanted = ('--project', alpha, '--archive-port', w.port, '--python', sys.executable)
        steps = ['phase1', 'create', 'configure', 'install:alpha', 'register', 'enable:alpha', 'codex:alpha', 'worker']
        out = self.preview(*wanted); self.assertEqual(steps, self.kinds(out)); self.assertIn('systemd user service', out['actions'][-1]['what'])
        self.assertFalse(self.unit().exists())
        self.waits(*wanted, done=steps)
        self.assertEqual(str(self.sd / 'session'), (self.sd / 'restarted-by').read_text().strip())  # the session of this user reaches systemctl
        self.assertEqual(['codex capture [alpha] is WAITING_OWNER'], [x.split(':')[0] for x in self.last['waiting']])
        self.assertEqual('PRESENT', self.row(self.last, 'capture worker')['state']); self.assert_worker_runs()
        self.assertEqual({'kind': 'none'}, json.loads((self.state / A.CONFIG).read_text())['worker'])
        self.assertFalse((self.fake / 'calls').exists())  # launchctl
        self.waits(*wanted); self.codex_ran('Stop', 'UserPromptSubmit'); self.noop(*wanted); self.noop()
        self.assertEqual(['install:beta', 'enable:beta', 'codex:beta'], self.kinds(self.applied('--project', self.checkout('beta'))))  # it serves every project
        (self.sd / 'running').unlink(); self.assertEqual(['worker'], self.kinds(self.applied())); self.assert_worker_runs()
        self.new_release(); self.assertEqual(['phase1'], self.kinds(self.applied()))  # the worker ends itself; systemd starts the new one
        (self.sd / 'word').write_text('activating'); self.noop()
        # It ends at every start: said each time, and nothing is planned again and again for it.
        old = time.time() - 200; os.utime(self.state / A.WORKERS, (old, old)); self.sign(-200)
        for _ in range(2): self.assertIn('capture worker is WAITING_OWNER: systemd holds it, but it gave no sign of life', self.waits(*wanted))
        (self.sd / 'word').unlink(); self.sign(86400); self.noop(*wanted)
        # Codex is captured, and the owner supervises the worker without a record of the kit.
        self.project('worker', '--remove', '--apply'); self.assertEqual(['worker'], self.kinds(self.preview()))
        self.sign(86400); self.assertEqual('EXTERNAL', self.row(self.preview(), 'capture worker')['state']); self.noop(*wanted); self.noop()

    def test_linux_hosts_where_the_worker_waits_or_is_not_needed(self):
        self.linux(); self.ready(); alpha = self.checkout('alpha'); wanted = ('--project', alpha); booted = self.sd / 'booted'
        config, dotfiles = self.home / '.config', self.private_dir('dotfiles'); config.symlink_to(dotfiles)  # it stops only the worker
        text = self.waits(*wanted, done=['install:alpha', 'register', 'enable:alpha'])
        self.assertIn('capture worker is CONFLICT: ~/.config is a symbolic link', text); self.assertEqual([], list(dotfiles.iterdir())); config.unlink()
        booted.rmdir(); text = self.waits(*wanted)
        for part in ('capture worker is WAITING_OWNER', '/etc/wsl.conf', 'wsl --shutdown'): self.assertIn(part, text)
        self.assertIn('worker kind none', ' '.join(self.last['notes']))
        booted.mkdir(); (self.sd / 'refuse-show').write_text(''); self.assertIn('user manager does not answer', self.waits(*wanted)); (self.sd / 'refuse-show').unlink()
        # A worker that the owner supervises keeps the heartbeat of the queue fresh: the table names it and nothing is installed.
        route = P.load(self.kit)['routes'][self.listed()['alpha']['id']]; endpoint = json.loads((self.state / A.CONFIG).read_text())['endpoint']
        beats = [Path(route['queue_dir']) / (n + '.worker') for n in A.queue_names([(self.listed()['alpha']['id'], route)], [endpoint])]
        Path(route['queue_dir']).mkdir(mode=0o700, exist_ok=True)
        for beat in beats: beat.touch(mode=0o600)
        self.noop(*wanted); self.noop(); self.assertEqual('EXTERNAL', self.row(self.preview(), 'capture worker')['state'])
        self.assertEqual([], [n for n in self.preview()['notes'] if 'worker' in n])
        for beat in beats: os.utime(beat, (1, 1))
        self.assertEqual(['worker'], self.kinds(self.preview())); (self.sd / 'refuse-restart').write_text('')
        out = self.apply(*wanted); self.assertEqual(('BLOCKED', 1), (out['status'], out['exit'])); self.assertIn('systemctl --user restart', out['stopped'])
        (self.sd / 'refuse-restart').unlink(); self.assertEqual(['worker'], self.kinds(self.applied(*wanted))); self.assert_worker_runs()
        self.unit().write_text('mine'); self.assertIn('capture worker is CONFLICT', self.waits(*wanted)); self.assertEqual('mine', self.unit().read_text())
        # While the archive does not answer the worker waits with everything else, and a run that names nothing has nothing to report.
        self.unit().unlink(); self.project('worker', '--remove', '--apply'); self.srv.stop_server(); self.noop()
        self.assertEqual(('MISSING', 'waits for: archive'), tuple(self.row(self.preview(), 'capture worker')[key] for key in ('state', 'action')))
        self.assertIn('capture worker is MISSING', self.waits(*wanted))

    def test_a_host_whose_projects_have_their_own_workers(self):
        """The owner's Mac: Codex hooks that the kit did not register and a LaunchAgent per project. Only the new row is there."""
        self.ready(worker='launchd'); alpha = self.checkout('alpha'); (self.home / '.codex/config.toml').write_text('')
        credential, mapping = self.fake / 'c.json', self.fake / 'map.json'; credential.write_text('{}')
        mapping.write_text(json.dumps({'projects': [{'root': str(self.checkout('mine')), 'project': 'p', 'source_instance': 's', 'credential_file': str(credential)}]}))
        command = 'AF_CODEX_CATCHER_MAP=%s /x/codex-capture-hook.sh' % mapping
        (self.home / '.codex/hooks.json').write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}}))
        self.assertEqual('OFF', self.row(self.preview('--project', alpha), 'capture worker')['state'])
        self.assertEqual(['install:alpha', 'register', 'enable:alpha'], self.kinds(self.applied('--project', alpha)))
        row = self.row(self.preview(), 'capture worker'); self.assertEqual(('OFF', 'none'), (row['state'], row['action'])); self.assertIn('its own worker', row['reason'])
        self.noop(); self.assertFalse((self.state / A.WORKERS).exists())

    def test_kill_at_writes_of_the_worker_step(self):
        self.linux(); self.ready(); wanted = ('--project', self.checkout('alpha')); self.applied(*wanted); at = 0
        while True:
            self.project('worker', '--remove', '--apply'); self.assertFalse(self.unit().exists()); at += 1
            if not self.killed(['project worker', '--apply'], at, *wanted): break
            with self.subTest(write=at):
                out = self.clear_named(*wanted)
                self.assertEqual((self.state / P.MARKER).exists(), 'restore' in self.kinds(out), self.kinds(out))
                self.assertIn(self.kinds(out)[-1:], ([], ['worker']))  # nothing is left after its very last write
                if self.kinds(out): self.applied(*wanted)
                self.assertFalse((self.state / P.MARKER).exists()); self.assert_worker_runs(); self.noop(*wanted)
        self.assert_worker_runs(); self.assertGreater(at, 5)

    def test_a_codex_hooks_file_without_hooks_changes_nothing(self):
        path = self.home / '.codex/hooks.json'; path.parent.mkdir(); path.write_text('')
        self.assertEqual(['phase1'], self.kinds(self.applied()))
        self.archive()
        for raw, name in (('', 'alpha'), ('{"hooks": null}', 'beta'), ('{"hooks": []}', 'gamma')):
            with self.subTest(raw=raw):
                path.write_text(raw); wanted = ('--project', self.checkout(name))
                steps = ['install:' + name] + (['register'] if name == 'alpha' else []) + ['enable:' + name] + (['worker'] if name == 'alpha' else [])
                seen = self.preview(*wanted)
                path.unlink(); without = self.preview(*wanted); path.write_text(raw)
                self.assertEqual((steps, without['modules']), (self.kinds(seen), seen['modules']))
                self.applied(*wanted)
                self.assertEqual(raw, path.read_text())
        self.assert_captured('alpha', 'beta', 'gamma')

    def test_settings_the_capture_hook_cannot_be_written_into(self):
        path = self.home / '.claude/settings.json'; path.parent.mkdir()
        wanted = ('--project', self.checkout('alpha'))
        for raw in ('', '{"hooks": null}', '{"hooks": []}'):
            with self.subTest(raw=raw):
                path.write_text(raw)
                self.assertIn('cannot be written into ~/.claude/settings.json', self.waits(*wanted))
                self.assertEqual('CONFLICT', self.row(self.last, 'capture registration')['state'])
                self.assertFalse(self.kit.exists())
        self.assertEqual(['phase1'], self.kinds(self.applied()))  # no project asks for capture, so nothing would stop halfway
        self.archive()
        self.assertIn('~/.claude/settings.json', self.waits(*wanted))
        self.assertFalse((self.state / P.LIST).exists())
        path.write_text('{}')
        self.applied(*wanted); self.assert_captured('alpha')

    def test_foreign_entry_file_leaves_only_its_module_out(self):
        entry = self.home / '.claude/CLAUDE.md'; entry.parent.mkdir(); entry.write_text('mine')
        out = self.applied()
        self.assertEqual(['kit', 'python pin', 'skills', 'routing'], out['done'][0]['modules'])
        self.assertEqual(['PRESENT', 'CONFLICT', 'PRESENT'], [self.row(out, m)['state'] for m in ('kit', 'instructions', 'skills')])
        self.assertEqual('SKIPPED', self.bh.run_record()['steps']['seed'])
        self.new_release()
        self.assertEqual(['kit', 'skills'], self.applied()['done'][0]['modules'])
        self.assertEqual('mine', entry.read_text())
        self.archive()
        self.assertIn('waits for: capture registration, instructions',  # the project joins; its capture waits
                      self.waits('--project', self.checkout('alpha'), done=['install:alpha']))
        entry.unlink()
        self.assertEqual(['phase1', 'register', 'enable:alpha', 'worker'], self.kinds(self.applied('--project', self.home / 'work/alpha')))
        self.assert_captured('alpha')

    def test_another_instruction_registration_is_left_as_it_is(self):
        (self.home / '.claude').mkdir(); (self.home / '.claude/CLAUDE.md').write_text('mine')
        (self.home / '.codex').mkdir(); (self.home / '.codex/AGENTS.md').write_text('')
        self.applied()
        spec = self.fake / 'legacy.json'
        spec.write_text(json.dumps({'schema': 1, 'home': str(self.home), 'managed_root': str(self.kit),
                                    'targets': [{'recipe': 'empty-codex-entry', 'project': None, 'fragment': ''}]})); spec.chmod(0o600)
        argv = ['update', '--package', self.own / 'release', '--root', self.kit, '--instruction-spec', spec, *(
            x for c in k.read_json(self.state / 'installed.json')['components'] for x in ('--component', c))]
        self.kit_cli(*argv, '--execute', '--exclusive-window', '--plan-id', self.kit_cli(*argv)['plan_id'])
        self.new_release()
        out = self.applied()
        self.assertEqual((['kit', 'skills'], 'PRESENT'), (out['done'][0]['modules'], self.row(out, 'instructions')['state']))
        self.assertIn('Fixture release change.', (self.kit / 'README.md').read_text())
        self.assertEqual('mine', (self.home / '.claude/CLAUDE.md').read_text())
        self.noop()
        # phase1 cannot seed such a host and leaves its run open; setup finishes that run without the seed.
        self.new_release()
        argv = [sys.executable, '-B', self.clone / 'tools/bootstrap_host.py', 'phase1', '--home', self.home, '--kit', self.kit,
                '--source', self.clone, '--python', k.read_pin(self.kit)['path']]
        out = self.run_json([*argv, '--apply', '--exclusive-window', '--preview-id', self.run_json(argv, 0)['preview_id']], 1)
        self.assertEqual(('BLOCKED', 'seed'), (out['status'], out['step']))
        self.applied()
        self.assertEqual({'DONE', 'SKIPPED'}, set(self.bh.run_record()['steps'].values()))
        self.noop()
        for path in (self.state / 'bootstrap-run.json', self.kit / 'release-manifest.json'):  # the table survives a broken record
            raw = path.read_bytes(); path.write_text('{')
            out = self.preview()
            self.assertEqual(([], 'CONFLICT'), (out['actions'], self.row(out, 'kit')['state']), out['reasons'])
            path.write_bytes(raw)

    def test_no_pin_with_a_registered_capture(self):
        self.ready()
        alpha = self.checkout('alpha')
        self.applied('--project', alpha)
        pinned = k.read_pin(self.kit)['path']
        (self.state / 'host.json').unlink()
        self.new_release()
        out = self.preview()
        self.assertEqual(([], 'WAITING_OWNER'), (out['actions'], self.row(out, 'python pin')['state']))
        self.assertIn('--python ' + pinned, self.row(out, 'python pin')['action'])
        if os.path.realpath(pinned) != pinned:
            self.assertEqual([], self.preview('--python', os.path.realpath(pinned))['actions'])  # the same program, another spelling
        out = self.applied('--python', pinned)
        self.assertEqual(['kit', 'python pin', 'skills'], out['done'][0]['modules'])
        self.assert_captured('alpha')

    def test_new_machine_rollback(self):
        """Undo first setup using only current outer receipts."""
        import setup_host
        entries = [self.home / name for name in (
            '.agents/AGENTS.md', '.claude/CLAUDE.md', '.codex/AGENTS.md', '.claude/settings.json')]
        def snapshot():
            return [p.read_bytes() if p.exists() else None for p in entries]

        before = snapshot()
        self.applied()
        seeded = snapshot()
        self.assertNotEqual(before, seeded)
        project = self.checkout('alpha')
        self.project('install', '--project', project, '--no-capture', '--apply')
        setup = setup_host.Setup(BH.SimpleNamespace(home=self.home, kit=self.kit))
        setup.s = BH.SimpleNamespace(interpreter=k.read_pin(self.kit)['path'])
        with unittest.mock.patch.object(setup, 'release', return_value=self.own / 'release'):
            setup.do_register({})
        self.assertNotEqual(seeded[-1], snapshot()[-1])
        self.project('remove', '--project', project, '--apply')

        guide = (ROOT / 'docs/guides/new-machine.md').read_text(encoding='utf-8')
        snippet, = [block for block in re.findall(r'```sh\n(.*?)```', guide, re.S)
                    if 'instruction-current.json' in block]
        output = subprocess.check_output(
            ['/bin/bash', '--noprofile', '--norc', '-c', snippet],
            env={**self.env, 'KIT': str(self.kit)}, cwd=self.home, text=True, timeout=10)
        rows = [line.split(': ', 1) for line in output.splitlines()]
        self.assertEqual(['Capture', 'Instructions', 'Package'], [label for label, _ in rows])
        for label, ident in rows:
            argv = [sys.executable, '-B', self.clone / 'tools/kit.py', 'rollback', '--root', self.kit, '--transaction', ident]
            plan = self.run_json(argv, 0)
            result = self.run_json([*argv, '--execute', '--exclusive-window', '--plan-id', plan['plan_id']], 0)
            self.assertEqual('ROLLED_BACK', result['status'])
            self.assertEqual(seeded if label == 'Capture' else before, snapshot())
        self.assertFalse(k.read_json(self.state / 'installed.json')['files'])

    def test_kill_at_writes_of_the_registration(self):
        """Every stop is finished by the same command; then the registration is taken back for the next one."""
        self.ready()
        alpha = self.checkout('alpha'); wanted = ('--project', alpha)
        words = ['--capture-spec', '--execute']
        self.assertFalse(self.killed(words, 0, *wanted))
        count, lost = self.count, False
        self.assertGreater(count, 40)
        for at in self.points(count, 7):
            self.project('remove', '--project', alpha, '--apply')
            ident = k.read_json(self.state / 'instruction-current.json')['id']
            argv = ['rollback', '--root', self.kit, '--transaction', ident]
            self.kit_cli(*argv, '--execute', '--exclusive-window', '--plan-id', self.kit_cli(*argv)['plan_id'])
            with self.subTest(write=at, of=count):
                self.assertTrue(self.killed(words, at, *wanted))
                out = self.preview(*wanted)
                kinds = self.kinds(out)
                if self.row(out, 'capture registration')['state'] == 'PARTIAL':
                    self.assertEqual(['rollback', 'register', 'enable:alpha'], kinds)
                    self.assertEqual('PRESENT', self.row(out, 'instructions')['state'])
                    if not lost:  # the folder that the rollback reads is lost, and the clone moves on meanwhile
                        lost = (self.state / 'capture-updates').exists() and any(
                            k.read_tx(p)['status'] not in ('APPLIED', 'ROLLED_BACK') for p in (self.state / 'capture-updates').glob('*.json'))
                        if lost: self.lose_release(wanted)
                else:
                    self.assertIn(kinds, (['register', 'enable:alpha'], ['enable:alpha']))
                self.applied(*wanted)
                self.assert_captured('alpha')
        self.assertTrue(lost)
        self.noop(*wanted)

    def lose_release(self, wanted):
        shutil.rmtree(self.own / 'release')
        readme = self.clone / 'README.md'; old = readme.read_bytes()
        self.new_release()
        out = self.apply(*wanted)
        self.assertEqual('BLOCKED', out['status']); self.assertIn('another release', out['stopped'])
        readme.write_bytes(old); self.rehash()

    def test_kill_at_writes_of_a_project(self):
        """Install and capture --enable; a new project per stop. The register step ran before."""
        self.ready(worker='launchd')
        self.applied('--project', self.checkout('first'))
        names = ['first']
        for words in (['project install', '--apply'], ['project capture', '--apply']):
            name = 'count-' + words[0].split()[1]
            self.assertFalse(self.killed(words, 0, '--project', self.checkout(name)))
            names.append(name); count = self.count
            for at in self.points(count):
                name = '%s-%d' % (words[0].split()[1], at); wanted = ('--project', self.checkout(name))
                with self.subTest(command=words[0], write=at, of=count):
                    self.assertTrue(self.killed(words, at, *wanted))
                    out = self.preview(*wanted)
                    self.assertEqual((self.state / P.MARKER).exists(), 'restore' in self.kinds(out), self.kinds(out))
                    self.finish(*wanted)
                    self.assertFalse((self.state / P.MARKER).exists())
                    names.append(name); self.assert_captured(*names)
        loaded = (self.fake / 'loaded').read_text().split()
        self.assertEqual({A.LABEL.format(name=n) for n in names}, set(loaded))
        # A stop after the list was written and before the worker started leaves only the worker.
        (self.fake / 'loaded').write_text('')
        out = self.applied('--project', self.home / 'work/first')
        self.assertEqual(['enable:first'], self.kinds(out))
        self.assertEqual([A.LABEL.format(name='first')], (self.fake / 'loaded').read_text().split())

    def test_kill_in_phase_1(self):
        """The first install and the pin; then an interrupted update of a host with registered capture."""
        for words, at in ((['kit.py install', '--execute'], 40), (['python set', '--plan-id'], 1), (['--instruction-spec', '--execute'], 12)):
            with self.subTest(words=words):
                self.assertTrue(self.killed(words, at))
                out = self.clear_named()
                self.assertEqual(('PARTIAL', ['phase1']), (self.row(out, 'kit')['state'], self.kinds(out)))
                self.assertIn('continue the interrupted run', out['actions'][0]['what'])
        self.finish()
        self.noop()
        self.archive()
        alpha = self.checkout('alpha')
        self.applied('--project', alpha)
        for at in self.points(60, 3) if not FULL else range(1, 200, 9):
            with self.subTest(update=at):
                self.new_release()
                self.assertTrue(self.killed(['kit.py update', '--execute'], at))
                shutil.rmtree(self.own / 'release')
                self.assertEqual(['phase1'], self.kinds(self.finish()))
                self.assert_captured('alpha')
        self.noop('--project', alpha)

    def test_a_failed_step_is_named_until_the_run_is_finished(self):
        [name] = [p.parent.name for p in (self.clone / 'skills').glob('*/handoff/SKILL.md')]
        taken = self.home / '.agents/skills' / name
        taken.mkdir(parents=True); (taken / 'mine').write_text('mine')
        out = self.apply()
        self.assertEqual(('BLOCKED', 1), (out['status'], out['exit']), out)
        reason = out['stopped'].split('step skills: ', 1)[1]
        out = self.preview()
        for module in ('kit', 'skills'):
            self.assertRegex(self.row(out, module)['reason'], r'step skills stopped \d{4}-\d\d-\d\d \d\d:\d\d UTC: ')
            self.assertTrue(self.row(out, module)['reason'].endswith(reason), (reason, out['modules']))
        self.assertIn('continue the interrupted run', out['actions'][0]['what'])
        record = json.loads((self.state / 'bootstrap-run.json').read_text())
        record['stopped'].update(reason='another reason', time='2001-01-01 00:00 UTC')
        (self.state / 'bootstrap-run.json').write_text(json.dumps(record))
        again = self.preview()  # the text and the time are not part of what is approved
        self.assertIn('another reason', self.row(again, 'kit')['reason'])
        self.assertEqual((out['preview_id'], out['actions']), (again['preview_id'], again['actions']))
        shutil.rmtree(taken)
        out = self.applied()
        self.assertNotIn('stopped', json.dumps(out['modules']))
        self.noop()

    def test_a_listed_project_with_its_own_capture_hook(self):
        self.ready()
        hook = lambda ident: json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command':
                                         'AF_CAPTURE_PROJECT=%s /x/claude-code-stop-hook.sh' % ident}]}]}})
        names = ('shared', 'same-id', 'other-id')
        for name in names: self.project('install', '--project', self.checkout(name), '--no-capture', '--apply')
        listed = self.listed()
        for name, file, ident in ((names[0], 'settings.json', listed['shared']['id']), (names[1], 'settings.local.json', listed['same-id']['id']),
                                  (names[2], 'settings.local.json', str(uuid.uuid4()))):
            path = self.home / 'work' / name / '.claude' / file
            path.parent.mkdir(exist_ok=True); path.write_text(hook(ident))
        for argv in ((), [x for name in names for x in ('--capture', name)], [x for n in names for x in ('--project', self.home / 'work' / n)]):
            out = self.preview(*argv)
            self.assertEqual([], out['actions'])
            self.assertEqual(['EXTERNAL'] * 3, [self.row(out, 'claude capture', n)['state'] for n in names])
            self.assertEqual(list(names) if argv else [], [n for n in names if 'project %s was named, but' % n in '\n'.join(out['notes'])])
            self.noop(*argv)
        # Beside another project whose capture is turned on, they still get nothing; without its hook a project does.
        plain = self.checkout('plain')
        argv = ('--project', plain, *[x for name in names for x in ('--capture', name)])
        self.assertEqual(['install:plain', 'register', 'enable:plain', 'worker'], self.kinds(self.applied(*argv)))
        self.assert_captured('plain')
        (self.home / 'work/shared/.claude/settings.json').unlink()
        self.assertEqual(['enable:shared'], self.kinds(self.applied(*argv)))
        self.assert_captured('plain', 'shared')

    def test_an_unfinished_run_of_another_release(self):
        git = lambda *a: subprocess.run(['git', '-C', str(self.clone), '-c', 'user.name=x', '-c', 'user.email=x@example.test', *a], check=True,
                                        capture_output=True, text=True, env=self.env).stdout.strip()
        git('init', '-q'); git('add', '-A'); git('commit', '-qm', 'one')
        first = git('rev-parse', 'HEAD')
        self.assertTrue(self.killed(['kit.py install', '--execute'], 41))
        self.clear_named()
        self.new_release(); git('commit', '-qam', 'two')
        waits = self.waits()
        for text in ('another release', 'commit ' + first[:12], 'check that release out'): self.assertIn(text, waits)
        self.assertNotIn('away', waits)  # its kit transaction is pending
        git('checkout', '-q', first)
        self.finish()
        git('checkout', '-q', '-')
        self.assertEqual(['kit', 'skills'], self.applied()['done'][0]['modules'])
        # A run that stopped between two tools: its record may also be moved away.
        self.new_release(); git('commit', '-qam', 'three')
        self.assertTrue(self.killed(['bootstrap_host.py'], 2))
        self.new_release()
        waits = self.waits()
        self.assertIn('bootstrap-run.json away', waits)
        (self.state / 'bootstrap-run.json').unlink()
        self.applied(); self.noop()

    def test_the_record_of_a_run_that_installed_nothing_may_go(self):
        self.assertTrue(self.killed(['bootstrap_host.py'], 2))
        self.new_release()
        self.assertIn('bootstrap-run.json away', self.waits())
        (self.state / 'bootstrap-run.json').unlink()
        self.applied(); self.noop()

    @BH.full_release  # The kill point requires 300 unlinks.
    def test_kill_while_the_release_folder_is_replaced(self):
        self.applied()
        fresh, old = self.own / 'release.new', self.own / 'release.old'
        inside_old = {'event': 'unlink', 'while': str(old)}
        # (at, plan, what is on disk then): in the export, between the two renames, before and inside the deletion.
        for at, plan, left in ((9, {'event': 'mkdir', 'while': str(fresh)}, {'release', 'release.new'}),
                               (1, {'event': 'rename', 'while': str(old)}, {'release.new', 'release.old'}),
                               (2, {'event': 'rename', 'while': str(old)}, {'release', 'release.old'}),
                               (1, inside_old, {'release', 'release.old'}), (300, inside_old, {'release', 'release.old'})):
            with self.subTest(at=at, **plan):
                self.new_release()
                self.assertTrue(self.killed(['bootstrap_host.py'], at, **plan))
                self.assertEqual(left, {p.name for p in self.own.glob('release*')})
                out = self.preview()
                self.assertEqual(([], ['phase1']), (out['reasons'], self.kinds(out)))
                self.applied()
                self.assertEqual({'release'}, {p.name for p in self.own.glob('release*')})
                self.assertIsNotNone(k.payload(self.own / 'release', []))
        self.noop()

    def test_how_to_finish_a_run_with_other_inputs(self):
        import setup_host
        s = setup_host.Setup(BH.SimpleNamespace(home=self.home, kit=self.kit))
        package = self.private_dir('package'); (package / 'tools').mkdir()
        (package / 'release-manifest.json').write_text('{}')
        python = lambda path, sha: {'path': path, 'resolved': path, 'sha256': sha}
        now = {'release': 'r', 'python': python('/x/python3', 'new'), 'agents': None}
        def reasons(package=package, **then):
            with unittest.mock.patch.object(setup_host.host, 'collect_inputs', return_value=now), \
                    unittest.mock.patch.object(s, 'nothing_pending', return_value=False):
                return '\n'.join(s.other_inputs({'inputs': {**now, **then}, 'package': str(package)}, None))
        self.assertEqual('', reasons())
        release = hashlib.sha256(b'{}').hexdigest()
        phase1 = 'phase1 --python /x/python3'
        self.assertRegex(reasons(release=release), 'run `bootstrap_host.py %s` there' % phase1)
        self.assertRegex(reasons(release='unknown'), r'run setup \(or .*%s.* there' % phase1)
        (package / 'tools/setup_host.py').write_text('')
        self.assertIn('run setup there', reasons(release=release))
        self.assertIn('program behind --python /x/python3 changed', reasons(python=python('/x/python3', 'old')))
        self.assertIn('finish it with --python /y/python3', reasons(python=python('/y/python3', 'new')))

    def test_the_folder_of_setup_is_checked_before_the_first_write(self):
        target = self.private_dir('elsewhere'); (target / 'mine').write_text('mine')
        def link(): self.own.symlink_to(target)
        def mode(): self.own.mkdir(); self.own.chmod(0o755)
        def file(): self.own.mkdir(mode=0o700); (self.own / 'notes.txt').write_text('mine')
        def inner(): self.own.mkdir(mode=0o700); (self.own / 'release').symlink_to(target)
        def other(): self.own.mkdir(mode=0o700); (self.own / 'release').mkdir(); (self.own / 'release/mine').write_text('mine')
        for make, text in ((link, 'symbolic link'), (mode, '0700'), (file, 'notes.txt'), (inner, 'release'), (other, 'release')):
            with self.subTest(case=make.__name__):
                make()
                self.assertIn(text, self.waits())
                self.assertFalse(self.kit.exists())
                self.own.unlink() if self.own.is_symlink() else shutil.rmtree(self.own)
        self.assertEqual('mine', (target / 'mine').read_text())
        self.kit = self.bh.K = self.own / 'kit'
        self.assertIn('overlaps', self.waits())
        self.assertFalse(self.own.exists())

    def test_install_killed_after_its_first_archive_change(self):
        """The record that `kit.py project install` itself left, made by setup and made by hand with capture."""
        self.ready()
        record = self.state / P.ENROLMENTS
        started = lambda: [(row['id'], row['name']) for row in json.loads(record.read_text())['enrolments']] if record.exists() else []
        def stopped(name, stop):
            for at in range(1, 12):
                folder = self.checkout('%s-%d' % (name, at)); stop(folder, at)
                if started() and not (self.state / P.MARKER).exists(): return folder, started()[0]
                self.finish('--project', folder)
            self.fail('no stop left a record')
        folder, (ident, name) = stopped('one', lambda folder, at: self.assertTrue(self.killed(['project install', '--apply'], at, '--project', folder)))
        out = self.preview()
        self.assertEqual(([], 'PARTIAL'), (out['actions'], self.row(out, 'project', name)['state']))  # shown, not run
        self.noop()
        out = self.preview('--project', folder)
        self.assertEqual('PARTIAL', self.row(out, 'project', name)['state'])
        [install] = [x for x in out['actions'] if x['kind'] == 'install']
        self.assertEqual('finish its interrupted install', install['what'])
        self.finish('--project', folder)
        self.assertEqual((ident, []), (self.listed()[name]['id'], started()))
        self.noop('--project', folder)

        def by_hand(folder, at):
            self.kill_log.write_text('')
            self.kill_plan.write_text(json.dumps({'words': ['project install', '--apply'], 'log': str(self.kill_log), 'at': at, 'caller': False}))
            argv = [sys.executable, '-I', '-B', self.kit / 'tools/kit.py', 'project', 'install', '--root', self.kit, '--project', folder, '--apply']
            self.assertEqual('KILLED', self.run_json(argv)['status'])
            self.kill_plan.unlink()
        folder, (ident, name) = stopped('two', by_hand)
        self.assertEqual(2, len(json.loads(record.read_text())['enrolments'][0]['principals']))
        self.finish('--project', folder)
        self.assertEqual((ident, []), (self.listed()[name]['id'], started()))
        self.assertTrue(self.listed()[name]['capabilities']['capture']['enabled'])
        self.assert_captured(*self.listed())
        self.noop('--project', folder)

    def test_the_preview_id_covers_the_releases(self):
        from unittest.mock import patch
        import setup_host
        s = setup_host.Setup(BH.SimpleNamespace(home=self.home, kit=self.kit, project=[], capture=[], context=None,
                                                 no_dashboard=False, new_archive=False, archive_port=None))
        s.actions, base = [], {'clone': {'commit': 'a', 'content': 'b'}, 'installed': {'release': 'c'}}
        ids = set()
        for change in ({}, {'clone': {'commit': 'x', 'content': 'b'}}, {'clone': {'commit': 'a', 'content': 'x'}}, {'installed': {'release': 'x'}}):
            with patch.object(setup_host, 'identities', return_value={**base, **change}): ids.add(s.identify())
        self.assertEqual(4, len(ids))
        s.a.no_dashboard = True
        with patch.object(setup_host, 'identities', return_value=base):
            ids.add(s.identify())
        self.assertEqual(5, len(ids))

    def test_changed_registered_entries_run_the_install_step(self):
        from unittest.mock import patch
        import setup_host
        s = setup_host.Setup(BH.SimpleNamespace(home=self.home, kit=self.kit))
        s.s = BH.SimpleNamespace(unfinished=None, interpreter=sys.executable, rows=[
            {'module': m, 'state': 'OUTDATED' if m == 'instructions' else 'PRESENT', 'reason': '', 'action': ''} for m in setup_host.PHASE1])
        s.actions, s.reasons, s.left_out = [], [], []
        with patch.object(setup_host.projects, 'private_json', return_value={'spec': 'another'}), \
                patch.object(setup_host.host, 'preflight', return_value=([], 'installed')):
            self.assertTrue(s.phase1_actions(None))
        self.assertEqual((['instructions'], ('export', 'install')), (s.actions[0]['modules'], s.steps))

    def test_a_step_that_was_not_listed_stops_the_run(self):
        self.ready()
        alpha, beta = self.checkout('alpha'), self.checkout('beta')
        self.project('install', '--project', alpha, '--no-capture', '--apply')
        sys.path.insert(0, str(ROOT / 'tools'))
        import setup_host
        action = lambda kind, modules, folder=None, port=None: {'kind': kind, 'modules': modules, 'folder': folder, 'target': port and {'port': port}}
        s = setup_host.Setup.__new__(setup_host.Setup)
        listed = [action('phase1', ['kit', 'skills']), action('enable', ['claude capture'], alpha), action('create', ['archive'], port=1)]
        for asked, expected in ((action('phase1', ['skills']), True), (action('phase1', ['skills', 'routing']), False),
                                (action('enable', ['claude capture'], beta), False), (action('enable', ['claude capture'], alpha), True),
                                (action('create', ['archive'], port=1), True), (action('create', ['archive'], port=2), False)):
            self.assertEqual(expected, s.allowed(asked, listed), asked)

    def test_a_reason_that_appears_during_the_run_stops_it(self):
        import setup_host
        s = setup_host.Setup.__new__(setup_host.Setup)
        s.run_notes = []
        s.a = BH.SimpleNamespace(apply=True, preview_id='x', exclusive_window=True)
        s.text, s.table, s.checked = str, {'notes': []}, None
        steps = [{'kind': kind, 'modules': ['kit'], 'folder': None, 'project': None, 'target': None, 'what': kind} for kind in ('first', 'second')]
        for reasons, status in ((['nothing can run: x'], 'BLOCKED'), ([], 'APPLIED')):
            rounds = [(steps, []), ([], reasons)]
            def look():
                s.actions, s.reasons = rounds.pop(0)
                return s.actions
            s.look, s.identify, s.do_first, s.unsettled, s.waiting = look, lambda: 'x', lambda action: None, lambda action: None, lambda: []
            out, code = s.run()
            self.assertEqual((status, status == 'BLOCKED', ['first']), (out['status'], bool(code), self.kinds(out)))
            self.assertEqual(bool(reasons), 'nothing can run: x' in out.get('stopped', ''))


if __name__ == '__main__':
    unittest.main()
