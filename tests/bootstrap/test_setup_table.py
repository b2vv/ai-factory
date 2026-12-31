"""`bootstrap_host.py setup`: the read-only table (T52 phase 2, S1 and S8a).

Docker is a fake script and the archive a fake loopback server; the real ones are never contacted.
Every run compares a full snapshot of home, kit, clone (with its Git index) and TMPDIR.
"""
import errno
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'tools'))
import archive_init  # noqa: E402
import kit  # noqa: E402
import projects as P  # noqa: E402

_spec = importlib.util.spec_from_file_location('setup_table_worker_base', REPO / 'tests/projects/test_capture_worker.py')
CW = importlib.util.module_from_spec(_spec); sys.modules[_spec.name] = CW; _spec.loader.exec_module(CW)

OPERATOR, SECRET = 'operator-value-never-read', 'agent-value-never-printed'
HEALTH = {'mode': 'both', 'mongo_enabled': True, 'postgres_enabled': True, 'capture_enabled': True,
          'registry_blocked': False, 'mongo_up': True, 'postgres_up': True}
MODULES = {'kit', 'python pin', 'instructions', 'skills', 'agents', 'routing', 'archive', 'archive configuration',
           'project list', 'capture registration', 'claude capture', 'codex capture', 'capture worker', 'search', 'dashboard'}

DOCKER = """#!/bin/sh
d='{d}'
echo "$@" >> "$d/calls"
cat >> "$d/stdin"
ctx=
if [ "$1" = --context ]; then ctx=$2; shift 2; fi
case "$1" in
  context) cat "$d/contexts" ;;
  version) [ -e "$d/$ctx.hangs" ] && exec sleep 30; [ -e "$d/$ctx.fails" ] && exit 1; echo 29.0.0 ;;
  info) case "$*" in *SecurityOptions*) echo '[]'; exit 0 ;; esac
        printf 'Docker Desktop\\taarch64\\tengine-%s\\t29.0.0\\n' "$ctx" ;;
  compose|buildx) [ "$2" = version ] && echo v2 ;;
  network) ;;
  ps) case "$3" in
      --no-trunc) awk -F '\\t' -v OFS='\\t' '{{print $1, $6, $4, "id-" $1}}' "$d/$ctx.ps" 2>/dev/null; true ;;
      *) cat "$d/$ctx.ps" 2>/dev/null; true ;; esac ;;
  volume) case "$4" in
      *'}}\t{{{{.Name}}}}') awk -F '\\t' -v OFS='\\t' '{{print $1, $3, $2, $1}}' "$d/$ctx.volumes" 2>/dev/null; true ;;
      *) cat "$d/$ctx.volumes" 2>/dev/null; true ;; esac ;;
  *) exit 9 ;;
esac
"""

# Runs the clone's own command with the host-dependent constants pointed at the fixture.
DRIVER = """
import ctypes, json, pathlib, socket, subprocess, sys, urllib.request  # the last one before the platform is replaced: see test_archive_init.py
o = json.loads(sys.argv[1])
if o['platform']: sys.platform = o['platform']
sys.path.insert(0, o['tools'])
import bootstrap_host, host_detect
host_detect.ROOT = pathlib.Path(o['root'])
host_detect.EXTRA_BIN = ()
host_detect.DOCKER_TIMEOUT = 2
host_detect.archive.ENDPOINT = 'http://127.0.0.1:%d' % o['port']
host_detect.DASHBOARD_PORT = o['dashboard_port']
A = host_detect.archive
A.LAUNCHCTL, A.SYSTEMCTL = o['launchctl'], o['systemctl']
A.BOOTED, A.LINGER = o['root'] + '/run/systemd/system', o['root'] + '/var/lib/systemd/linger'
A.login_home = lambda: o['login']
if o['mounts'] is not None:  # SIMULATION of Linux: file system types by folder, and no ACL anywhere
    import errno, os, stat
    trust = bootstrap_host.interpreter_trust
    def file_system(path):
        for folder in [str(path)] + [str(p) for p in pathlib.Path(path).parents]:
            if folder in o['mounts']:
                if o['mounts'][folder] is None: raise OSError(errno.EACCES, 'Permission denied')
                return o['mounts'][folder]
    def getxattr(path, name, *, follow_symlinks=True): raise OSError(errno.ENODATA, 'No data available')
    trust.file_system, os.getxattr = file_system, getxattr
    sibling = bootstrap_host.kit._sibling
    bootstrap_host.kit._sibling = lambda name: trust if name == 'interpreter_trust' else sibling(name)
    host_detect.PYTHON_PLACES = tuple(map(pathlib.Path, o['places']))
if o['bind_errno']:
    def bind(self, address): raise OSError(o['bind_errno'], 'refused')
    socket.socket = type('Socket', (socket.socket,), {'bind': bind})
sys.exit(bootstrap_host.main(o['argv']))
"""


def snapshot(*roots):
    out = {}
    for root in roots:
        for base, dirs, files in os.walk(root):
            for path in [base] + [os.path.join(base, n) for n in dirs + files]:
                try:
                    s = os.lstat(path)
                except PermissionError:  # a case with an unreadable folder
                    continue
                data = os.readlink(path) if os.path.islink(path) else (
                    hashlib.sha256(Path(path).read_bytes()).hexdigest() if os.path.isfile(path) else None)
                out[path] = (s.st_mode, s.st_ino, s.st_mtime_ns, data)
    return out


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class FakeArchive(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        srv = self.server
        srv.seen.append((self.path.split('?')[0], {k.lower(): v for k, v in self.headers.items()}))
        if self.path == '/health':
            code, body = srv.health
            if code == 200 and self.headers.get('X-Operator-Secret') == OPERATOR:
                body = {**body, 'ingestion': {'blocked': False}}
        elif srv.redirect:
            self.send_response(302); self.send_header('Location', srv.redirect); self.end_headers(); return
        else:
            code, body = (200 if self.headers.get('X-Secret') == SECRET else 403), {}
        raw = json.dumps(body).encode()
        self.send_response(code); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def log_message(self, *args):
        pass


class SetupTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.shared, True)
        cls.C = cls.shared / 'clone'
        for name in [f['path'] for f in json.loads((REPO / 'release-manifest.json').read_text())['files']] + [
                'release-manifest.json', 'checksums.sha256']:
            (cls.C / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / name, cls.C / name)
        sys.path.insert(0, str(REPO / 'tests'))
        from storage_source import copy_storage
        copy_storage(cls.C)
        for argv in (['init', '-q'], ['add', '-A']):
            subprocess.run(['git', *argv], cwd=cls.C, check=True, stdin=subprocess.DEVNULL,
                           env={'PATH': os.environ['PATH'], 'HOME': str(cls.shared), 'GIT_CONFIG_NOSYSTEM': '1'})
        os.utime(cls.C / 'README.md')  # an index refresh would now rewrite .git/index

    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.H, self.K, self.S = self.base / 'home', self.base / 'kit', self.base / 'kit' / kit.STATE
        self.tmp, self.bin, self.fake, self.root = (self.base / n for n in ('tmp', 'bin', 'fake', 'root'))
        for d in (self.H, self.tmp, self.bin, self.fake, self.root):
            d.mkdir()
        self.port, self.dashboard_port, self.bind_errno = free_port(), free_port(), None
        self.docker('default')
        self.supervisor, self.login = self.base / 'supervisor', self.H; self.supervisor.mkdir()
        for name, text in (('launchctl', CW.FAKE_LAUNCHCTL), ('systemctl', CW.FAKE_SYSTEMCTL)):
            (self.supervisor / name).write_text(text.format(d=self.supervisor)); (self.supervisor / name).chmod(0o755)

    # --- fixture ---

    def docker(self, *contexts, endpoint='unix:///var/run/docker.sock'):
        path = self.bin / 'docker'
        path.write_text(DOCKER.format(d=self.fake)); path.chmod(0o755)
        (self.fake / 'contexts').write_text(''.join('%s\t%s\n' % (c, endpoint) for c in contexts))

    def private(self, path, data):
        for parent in reversed(path.relative_to(self.base).parents):
            (self.base / parent).mkdir(mode=0o700, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data)); path.chmod(0o600)
        return path

    def older_kit(self):
        """An installed kit of another release with four components."""
        package = self.base / 'package'
        files = {'hello.txt': 'core', P.A.SEARCH_CLIENT: 'search-client', 'skills/a/SKILL.md': 'skills', 'review.txt': 'review'}
        for name in files:
            (package / name).parent.mkdir(parents=True, exist_ok=True); (package / name).write_text('older ' + name)
        digest = lambda n: kit.digest((package / n).read_bytes())
        (package / 'release-manifest.json').write_bytes(kit.encode({
            'schema_version': 2, 'version': '0.1', 'components': {c: {} for c in files.values()},
            'files': [{'path': n, 'component': c, 'sha256': digest(n)} for n, c in files.items()]}))
        (package / 'checksums.sha256').write_text(''.join('%s  %s\n' % (digest(n), n) for n in [*files, 'release-manifest.json']))
        components = sorted(set(files.values()))
        kit.apply(package, self.K, components, kit.plan(package, self.K, components)['plan_id'])

    def server(self, **options):
        server = http.server.HTTPServer(('127.0.0.1', 0), FakeArchive)
        server.seen, server.health, server.redirect = [], (200, HEALTH), None
        for key, value in options.items():
            setattr(server, key, value)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        return server

    def config(self, port):
        dirs = {n: self.base / n for n in ('capture', 'search')}
        for d in dirs.values():
            d.mkdir(mode=0o700, exist_ok=True)
        operator = self.private(self.base / 'operator' / 'operator.json', {'secret': OPERATOR})
        cfg = {'schema': 1, 'endpoint': 'http://127.0.0.1:%d' % port, 'operator_secret_file': str(operator),
               'capture_dir': str(dirs['capture']), 'search_dir': str(dirs['search']),
               'search_routes': str(self.K / P.A.SEARCH_CLIENT.replace('archive_search.py', 'search-routes.json')),
               'worker': {'kind': 'none'}}
        self.private(self.S / 'archive.json', cfg)
        return cfg

    def list_projects(self, cfg, *names):
        """Projects with archive search access and capture off, as `project install --no-capture` leaves them."""
        doc, routes, self.ids = P.empty(), None, []
        for name in names:
            root = self.base / 'work' / name
            (root / '.git').mkdir(parents=True)
            ident = str(uuid.uuid4()); self.ids.append(ident)
            files, worker = P.A.plan_files(cfg, self.K, ident, name, False)
            rec = P.A.new_record(ident, name, files, worker, False)
            doc['projects'].append({'id': ident, 'name': name, 'root': str(root), 'group': None, 'archive': rec,
                                    'capabilities': {'capture': {'enabled': False, 'channel': None}}})
            self.private(Path(files['search_secret']), SECRET + '\n'); self.private(Path(files['search_epoch']), '1\n')
            self.private(Path(files['search_contract']), 'contract')
            routes = P.A.routes_with(routes, name, P.A.search_route(cfg, ident, rec))
        self.private(Path(cfg['search_routes']), routes.decode())
        self.private(self.S / P.LIST, P.encode(doc).decode())
        return doc

    def edit_list(self, change):
        doc = json.loads((self.S / P.LIST).read_text())
        change(doc['projects'])
        self.private(self.S / P.LIST, P.encode(doc).decode())

    def checkout(self, name):
        (self.base / 'work' / name / '.git').mkdir(parents=True)
        return self.base / 'work' / name

    def connected(self, port):
        self.older_kit()
        return self.list_projects(self.config(port), 'alpha', 'beta')

    def run_setup(self, *argv, platform=None, json_output=True, mounts=None, places=()):
        if not getattr(self, 'dashboard', False):
            argv = ('--no-dashboard', *argv)
        args = ['setup', '--home', str(self.H), '--kit', str(self.K), *argv] + (['--json'] if json_output else [])
        options = {'platform': platform, 'tools': str(self.C / 'tools'), 'root': str(self.root), 'port': self.port, 'argv': args,
                   'dashboard_port': self.dashboard_port, 'bind_errno': self.bind_errno,
                   'mounts': mounts, 'places': list(map(str, places)), 'login': str(self.login),
                   'launchctl': str(self.supervisor / 'launchctl'), 'systemctl': str(self.supervisor / 'systemctl')}
        r = self.unchanged([sys.executable, '-B', '-c', DRIVER, json.dumps(options)])
        self.assertEqual((r.returncode, r.stderr), (0, ''), r.stdout)
        if not json_output:
            return r.stdout
        out = json.loads(r.stdout)
        self.assertEqual(MODULES, {m['module'] for m in out['modules']} - {'project', 'handoff'})  # handoff: only with leftover hooks
        self.host = {f['fact']: f['value'] for f in out['host']}
        self.rows, self.out = out['modules'], out
        return out

    def unchanged(self, argv, user_home=None):
        """Run a command that may not change anything, and check its output for private values."""
        env = {'PATH': '%s:/usr/bin:/bin' % self.bin, 'HOME': str(user_home or self.H), 'TMPDIR': str(self.tmp)}
        watched = [self.H, self.K, self.C, self.tmp, self.base / 'work', self.base / 'operator', self.base / 'search']
        before = snapshot(*watched)
        r = subprocess.run(argv, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        after = snapshot(*watched)
        self.assertEqual([], sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p)))
        for private in [OPERATOR, SECRET, str(self.base / 'operator'), str(self.base / 'search') + '/', str(self.H)] + getattr(self, 'ids', []):
            self.assertNotIn(private, r.stdout)
        calls = (self.fake / 'calls').read_text().splitlines() if (self.fake / 'calls').exists() else []
        for call in calls:
            words = call.split()
            words = words[2:] if words[0] == '--context' else words
            self.assertIn(' '.join(words[:2]), ('context ls', 'version --format', 'ps -a', 'volume ls', 'info --format', 'compose version',
                                                 'buildx version', 'network ls'))
            if call.endswith('info --format {{json .SecurityOptions}}'):
                self.assertTrue(self.dashboard)
            else:
                self.assertNotRegex(call, r'json|Command|Env')
        if calls:
            self.assertEqual('', (self.fake / 'stdin').read_text())
        return r

    def modules(self, module):
        return [r for r in self.rows if r['module'] == module]

    def row(self, module, project=None):
        found = [r for r in self.rows if r['module'] == module and r.get('project') == project]
        self.assertEqual(1, len(found), (module, project, self.rows))
        return found[0]

    def state(self, module, project=None):
        return self.row(module, project)['state']

    def expect(self, state, module, project=None):
        self.assertEqual(state, self.state(module, project), self.row(module, project))
        return self.row(module, project)['reason']

    def own_archive(self, listens, **change):
        """The folder and record that this command leaves (contract: archive_init.py)."""
        folder = self.H / '.ai-factory-archive'
        self.private(folder / 'operator.json', {'id': 'operator', 'secret': OPERATOR})
        record = {'schema': 1, 'run': '1' * 32, 'state': 'HEALTHY', 'kit': str(self.K), 'context': 'default', 'endpoint': 'unix:///var/run/docker.sock',
                  'engine_id': 'engine-default', 'port': listens, 'arch': 'arm64', 'release': 'r', 'started': 's', 'healthy': None,
                  'images': {'postgres': 'p', 'mongo': 'm', 'server': {'tag': 't', 'id': 'i'}}, **change}
        return self.private(folder / 'archive-init.json', record)

    # --- cases ---

    def test_an_archive_of_this_command(self):
        server = self.server()
        doc = self.connected(server.server_port); config = self.S / 'archive.json'
        record = self.own_archive(server.server_port)
        self.run_setup()
        self.assertIn('created by this kit', self.expect('PRESENT', 'archive'))
        self.assertIn('grants confirmed for 2 of 2', self.row('archive')['reason'])
        for module in ('archive configuration', 'search'): self.expect('PRESENT', module)
        for port, noted in ((server.server_port, False), (20000, True)):  # the command that created it, repeated, and another one
            self.assertEqual(noted, 'do nothing here' in ' '.join(self.run_setup('--new-archive', '--archive-port', str(port))['notes']))
        kept = config.read_text(); config.unlink()  # its record is enough: the kit can be connected again
        self.run_setup()
        self.expect('PRESENT', 'archive')
        self.assertIn('connect this kit', (self.expect('MISSING', 'archive configuration'), self.row('archive configuration')['action'])[1])
        self.private(config, kept)
        for secret in (self.base / 'search').glob('*.secret'): secret.write_text('revoked\n')
        self.run_setup()
        self.assertIn('none of the 2', self.expect('CONFLICT', 'archive'))
        for change, text in (({'port': self.port}, 'names another endpoint'), ({'kit': str(self.base)}, 'another kit folder'),
                             ({'state': 'STARTED'}, 'nothing is deleted'), ({'state': 'x'}, 'is not a record')):
            self.own_archive(server.server_port, **change)
            self.run_setup()
            self.assertIn(text, self.expect('CONFLICT', 'archive'))
        config.unlink(); self.own_archive(self.port, state='STARTED')
        self.run_setup()
        self.assertIn('interrupted', self.expect('PARTIAL', 'archive'))
        self.assertIn('create it again', self.row('archive')['action'])
        self.own_archive(self.port)
        self.run_setup()
        self.assertIn('missing', self.expect('STOPPED', 'archive'))
        self.assertIn('bootstrap_host.py restore', self.row('archive')['action'])
        (self.fake / 'default.volumes').write_text(''.join(
            f"{archive_init.named(part)}\t\t{'1' * 32}\n" for part in archive_init.VOLUMES))
        self.run_setup()
        self.expect('STOPPED', 'archive'); self.assertEqual('start it', self.row('archive')['action'])
        self.own_archive(self.port, engine_id='another')
        self.run_setup()
        self.assertIn('leads to another engine', self.expect('STOPPED', 'archive'))
        self.assertNotEqual('start it', self.row('archive')['action'])
        self.assertTrue(record.exists() and doc)

    def test_an_archive_of_the_owner_stays_external(self):
        """archive.json without a record of this command: the options for a new archive change nothing but a note."""
        server = self.server()
        self.connected(server.server_port)
        before = self.run_setup()['modules']
        self.expect('EXTERNAL', 'archive')
        calls = (self.fake / 'calls').read_text()
        self.assertFalse([line for line in calls.splitlines() if 'info' in line or 'network' in line])  # no question it was not asked before
        out = self.run_setup('--new-archive', '--archive-port', '20000')
        self.assertEqual((before, []), (out['modules'], out['actions']))
        self.assertIn('do nothing here', ' '.join(out['notes']))
        server.shutdown(); server.server_close()
        self.run_setup('--new-archive')
        self.assertIn('does not answer', self.expect('STOPPED', 'archive'))
        self.assertIn('a second one is never installed', self.row('archive')['action'])

    def test_a_new_archive_that_is_possible_or_waits(self):
        self.run_setup()
        self.assertIn('in Docker context default on port %d' % self.port, self.expect('MISSING', 'archive'))
        self.assertEqual('create it', self.row('archive')['action'])
        self.run_setup('--archive-port', '20001')
        self.assertIn('on port 20001', self.expect('MISSING', 'archive'))
        self.docker('default', 'second')
        self.run_setup()
        self.assertIn('choose one with --context', self.expect('WAITING_OWNER', 'archive'))
        self.assertIn('context second', (self.run_setup('--context', 'second'), self.expect('MISSING', 'archive'))[1])
        (self.fake / 'default.fails').write_text('')
        self.run_setup('--context', 'second')
        self.expect('CONFLICT', 'archive')
        self.run_setup('--context', 'second', '--new-archive')
        self.assertIn('not searched for an archive: default', self.expect('MISSING', 'archive'))

    def test_the_port_option(self):
        for value in ('80', '1023', '65536', 'x', '-1', '\u0663' * 4):
            r = self.unchanged([sys.executable, '-B', str(self.C / 'tools/bootstrap_host.py'), 'setup', '--home', str(self.H), '--kit', str(self.K),
                                '--archive-port=' + value])
            self.assertEqual(2, r.returncode, value)
            self.assertIn('from 1024 to 65535', r.stderr)

    def test_empty_home(self):
        self.run_setup()
        for module in ('kit', 'instructions', 'skills', 'routing', 'archive', 'archive configuration', 'project list',
                       'claude capture', 'codex capture', 'search'):
            self.assertEqual('MISSING', self.state(module), self.row(module))
        self.expect('OFF', 'dashboard')
        self.assertEqual('WAITING_OWNER', self.state('agents'))
        self.assertIn('answered', self.host['docker context default'])

    def test_new_project_and_bad_folders(self):
        (self.base / 'work/new/.git').mkdir(parents=True); (self.base / 'work/plain').mkdir()
        self.private(self.H / '.codex/config.toml', '')  # this home uses Codex
        self.run_setup(*[x for n in ('new', 'plain', 'gone') for x in ('--project', str(self.base / 'work' / n))])
        self.assertEqual(['MISSING', 'CONFLICT', 'CONFLICT'], [self.state('project', n) for n in ('new', 'plain', 'gone')])
        for module in ('claude capture', 'codex capture'):
            self.assertEqual(['MISSING', 'CONFLICT', 'CONFLICT'], [self.state(module, n) for n in ('new', 'plain', 'gone')])
        self.assertIn('waits for: ', self.row('codex capture', 'new')['action'])
        for name in ('AGENTS.md', 'hooks.json'):  # phase 1 and the kit's hook writers put these there without any Codex
            shutil.rmtree(self.H / '.codex'); self.private(self.H / '.codex' / name, '')
            self.run_setup('--project', str(self.base / 'work/new'))
            self.assertIn('Codex was not found', self.expect('OFF', 'codex capture', 'new'))

    def test_a_codex_of_windows_is_not_a_codex_of_this_home(self):
        sys.path.insert(0, str(self.C / 'tools')); self.addCleanup(sys.path.remove, str(self.C / 'tools'))
        import host_detect
        s = host_detect.Survey(self.H, self.K, [], None)
        for found, wsl, here in (('/mnt/c/Users/x/AppData/Roaming/npm/codex', True, False), ('/usr/bin/codex', True, True),
                                 ('/mnt/c/x/codex', False, True), (None, True, False)):
            with self.subTest(found=found, wsl=wsl), patch.object(host_detect.shutil, 'which', return_value=found), \
                    patch.object(host_detect, 'is_wsl', return_value=wsl):
                self.assertEqual(here, s.codex_installed())

    def test_the_interpreter_of_the_codex_hooks_is_a_recorded_one(self):
        self.older_kit()
        command = P.codex_command(self.K, self.H, '/opt/synthetic/python3')
        self.private(self.S / P.CODEX_STATE, {'schema': 1, 'routing': 'git-root', 'projects': [], 'hook': {
            'path': str(self.H / '.codex/hooks.json'), 'home': str(self.H), 'created': True, 'commands': {e: command for e in P.CODEX_EVENTS}}})
        self.run_setup()
        self.assertIn('/opt/synthetic/python3', self.expect('WAITING_OWNER', 'python pin'))
        self.assertIn('no project is captured', self.expect('CONFLICT', 'codex capture'))
        self.assertIn('--disable --all', self.row('codex capture')['action'])

    def test_the_interpreter_of_the_capture_worker_is_a_recorded_one(self):
        self.older_kit(); path = P.A.worker_file('systemd', self.H)
        self.private(self.S / 'workers.json', {'schema': 1, 'kind': 'systemd', 'file': str(path), 'sha256': '0' * 64, 'python': '/opt/synthetic/python3', 'started': True})
        self.run_setup()
        self.assertIn('/opt/synthetic/python3', self.expect('WAITING_OWNER', 'python pin'))

    @unittest.skipIf(sys.version_info < (3, 13), 'phase 1 pins Python 3.13 or newer')
    def test_phase1_end_state(self):
        spec = importlib.util.spec_from_file_location('_phase1_fixture', Path(__file__).with_name('test_bootstrap_host.py'))
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        phase1 = module.BootstrapHostTests('test_preview_writes_nothing')
        phase1.full_release = True  # The table compares the installed kit with the repository itself.
        self.addCleanup(phase1.doCleanups); phase1.setUp()
        code, out = phase1.preview_then_apply(agents=phase1.make_agents())
        self.assertEqual((0, 'APPLIED'), (code, out['status']), out)
        self.H, self.K = phase1.H, phase1.K
        self.run_setup()
        for name in ('python pin', 'instructions', 'skills', 'agents', 'routing'):
            self.assertEqual('PRESENT', self.state(name), self.row(name))
        self.assertEqual('OUTDATED', self.state('kit'))
        self.assertIn('components not installed: capture-bridge', self.row('kit')['reason'])
        self.assertNotRegex(self.row('kit')['reason'], 'differ|review|dashboard')
        (self.H / '.claude/CLAUDE.md').write_text('edited')
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('instructions'))
        self.assertEqual('PRESENT', self.state('skills'))

    def test_archive_on_another_port_with_two_projects_and_capture_off(self):
        server = self.server()
        self.connected(server.server_port)
        self.run_setup()
        self.assertEqual('OUTDATED', self.state('kit'), self.row('kit'))  # the older kit's state files are readable
        self.assertEqual('EXTERNAL', self.state('archive'), self.row('archive'))
        self.assertIn('grants confirmed for 2 of 2', self.row('archive')['reason'])
        self.assertEqual('PRESENT', self.state('archive configuration'))
        for name in ('alpha', 'beta'):
            self.assertEqual('PRESENT', self.state('project', name))
            self.assertEqual('OFF', self.state('claude capture', name))
            self.assertEqual('OFF', self.state('codex capture', name))
        self.assertEqual('PRESENT', self.state('search'))
        self.assertEqual({'/health', '/v1/whoami'}, {path for path, _ in server.seen})
        self.assertFalse(any('x-operator-secret' in headers for _, headers in server.seen))
        text = self.run_setup(json_output=False)
        self.assertRegex(text, r'claude capture \[alpha\] +OFF')

    def test_archive_without_a_recorded_grant(self):
        self.config(self.server().server_port)
        self.run_setup()
        self.assertEqual('EXTERNAL', self.state('archive'))
        self.assertIn('not proven', self.row('archive')['reason'])

    def test_recorded_archive_does_not_answer(self):
        self.connected(self.port)
        self.run_setup()
        self.assertEqual('STOPPED', self.state('archive'))
        self.assertEqual('STOPPED', self.state('search'))
        self.assertEqual('OFF', self.state('claude capture', 'alpha'))

    def test_blocked_archive_and_refused_grants_are_conflicts(self):
        server = self.server(health=(200, {**HEALTH, 'registry_blocked': True}))
        self.connected(server.server_port)
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('archive'))
        server.health = (200, HEALTH)
        for path in (self.base / 'search').glob('*.secret'):
            path.write_text('revoked\n')
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('archive'))
        self.assertEqual('CONFLICT', self.state('search'))

    def test_credentials_go_only_to_the_recorded_archive(self):
        other = self.server(health=(200, {'ok': True}))
        doc = self.connected(other.server_port)
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('archive'))
        self.assertEqual(['/health'], [path for path, _ in other.seen])
        trap = self.server()
        redirecting = self.server(redirect='http://127.0.0.1:%d/' % trap.server_port)
        self.config(redirecting.server_port)
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('archive'), doc)
        self.assertEqual([], trap.seen)

    def test_lost_archive_configuration(self):
        self.connected(self.port)
        (self.S / 'archive.json').unlink()
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('archive'))
        self.assertIn('archive records in the project list', self.row('archive')['reason'])
        self.assertEqual('CONFLICT', self.state('archive configuration'))

    def test_archive_like_containers_without_records(self):
        line = '%s\t%s\t%s\t%s\t%s\t%s\n'
        cases = (
            ('CONFLICT', line % ('box', 'factory-storage:1', 'running', '', '', '')),
            ('CONFLICT', line % ('box', 'registry.test/factory-storage@sha256:aa', 'exited', '', '', '')),
            ('CONFLICT', line % ('box', 'other', 'exited', '', '', 'run-1')),
            ('CONFLICT', ''.join(line % ('s-' + s, s, 'running', 's', s, '') for s in ('factory', 'postgres', 'mongo'))),
            ('MISSING', line % ('lone-db', 'postgres:17', 'running', '', '', '')),
        )
        for expected, containers in cases:
            with self.subTest(containers=containers):
                (self.fake / 'default.ps').write_text(containers)
                self.run_setup()
                self.assertEqual(expected, self.state('archive'), self.row('archive'))
        self.assertIn('lone-db', self.row('archive')['reason'])
        (self.fake / 'default.volumes').write_text('factory-storage_state\t\t\nplain-volume\t\t\n')
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('archive'))
        self.assertIn('plain-volume', self.row('archive')['reason'])

    def test_volumes_left_by_compose_down(self):
        both = 'stack_pgdata\tstack\t\nstack_mongodata\tstack\t\n'
        for expected, volumes, containers in (
                ('CONFLICT', both, ''),
                ('MISSING', 'mongo-app_postgres-data\tmongo-app\t\n', ''),  # the project name is not a database
                ('MISSING', both, 'stack-web-1\tweb\trunning\tstack\tweb\t\n')):  # a live project that is not the archive
            with self.subTest(volumes=volumes, containers=containers):
                (self.fake / 'default.volumes').write_text(volumes); (self.fake / 'default.ps').write_text(containers)
                self.run_setup()
                self.expect(expected, 'archive')

    def test_every_trace_of_a_lost_archive_counts(self):
        def backup(path):
            op = '0' * 32
            self.private(self.S / P.BACKUPS / op / 'op.json', {'op': op, 'command': 'x', 'files': [{'path': path, 'before': None}]})
        client = self.K / P.A.SEARCH_CLIENT
        hook = lambda command: {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}}
        routes = {'version': 1, 'projects': {'alpha': {}}}
        cases = {
            'archive.json exists but holds no record': lambda: self.private(self.S / 'archive.json', 'null'),
            'an interrupted project write': lambda: self.private(self.S / P.MARKER, {'op': '0' * 32}),
            'backups of archive files': lambda: backup(str(self.S / 'archive.json')),
            'a capture registration': lambda: self.private(self.S / P.CAPTURE_REG, {}),
            'search routes': lambda: self.private(client.with_name('search-routes.json'), routes),
            'search contracts': lambda: self.private(self.S / 'search-contracts/x.md', 'x'),
            'Claude capture hooks': lambda: self.private(self.H / '.claude/settings.json', hook('/x/claude-code-stop-hook.sh')),
            'Codex capture hooks': lambda: self.private(self.H / '.codex/hooks.json', hook('/x/codex-capture-hook.sh')),
        }
        if sys.platform == 'darwin':
            cases['capture LaunchAgents'] = lambda: self.private(self.H / 'Library/LaunchAgents/local.ai-factory.capture.alpha.plist', '')
        for reason, leave in cases.items():
            with self.subTest(trace=reason):
                leave()
                self.run_setup()
                self.assertIn(reason, self.expect('CONFLICT', 'archive'))
                self.expect('CONFLICT', 'archive configuration')
                for folder in (self.K, self.H):
                    shutil.rmtree(folder, ignore_errors=True)
                self.H.mkdir()
        backup(str(self.S / 'handoff.json'))  # a write that had nothing to do with an archive
        self.run_setup()
        self.expect('MISSING', 'archive')

    def test_interrupted_archive_connection(self):
        cfg = self.config(self.server().server_port)
        shutil.rmtree(self.K); self.older_kit()
        command = ['archive', '--root', str(self.K), '--worker', 'none', '--apply', '--endpoint', cfg['endpoint']] + [
            x for n in ('operator_secret_file', 'capture_dir', 'search_dir', 'search_routes') for x in ('--' + n.replace('_', '-'), cfg[n])]
        code = ('import os, sys; sys.path.insert(0, sys.argv[1]); import projects\n'
                'projects.checkpoint = lambda name: os._exit(7)\nprojects.main(sys.argv[2:])')
        r = subprocess.run([sys.executable, '-B', '-c', code, str(self.C / 'tools'), *command], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, env={'PATH': '/usr/bin:/bin', 'HOME': str(self.H), 'TMPDIR': str(self.tmp)})
        self.assertEqual(7, r.returncode, r.stdout + r.stderr)
        self.assertFalse((self.S / 'archive.json').exists())
        self.run_setup()
        self.expect('CONFLICT', 'archive')

    @unittest.skipIf(os.getuid() == 0, 'root reads every folder')
    def test_unreadable_kit_folder(self):
        self.dashboard = True
        self.connected(self.port)
        for folder in (self.K, self.S):
            for mode in (0, 0o600):
                with self.subTest(folder=folder.name, mode=mode):
                    folder.chmod(mode)
                    try:
                        self.run_setup()
                    finally:
                        folder.chmod(0o700)
                    self.assertEqual({'CONFLICT'}, {r['state'] for r in self.rows})

    def test_unproven_absence(self):
        self.docker('default', 'second')
        for marker in ('second.fails', 'second.hangs'):
            (self.fake / marker).write_text('')
            self.run_setup()
            self.assertEqual('CONFLICT', self.state('archive'))
            self.assertIn('not searched for an archive: second', self.row('archive')['reason'])
            self.assertIn('--new-archive', self.row('archive')['reason'])
            self.assertIn('waits for', self.row('search')['action'])
            (self.fake / marker).unlink()
        self.docker('remote', endpoint='ssh://user@host.test')
        (self.fake / 'calls').unlink()
        self.run_setup()
        self.assertIn('no Docker engine answers', self.expect('WAITING_OWNER', 'archive'))
        self.assertIn('kit.py project archive', self.row('archive configuration')['action'])
        self.assertNotIn('remote', (self.fake / 'calls').read_text())
        (self.fake / 'contexts').write_text('')  # the command itself gives no list
        self.run_setup()
        self.assertIn('did not list', self.expect('CONFLICT', 'archive'))

    def test_unknown_listener_on_the_archive_port(self):
        free, self.port = self.port, self.server().server_port
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('archive'))
        self.port, self.bind_errno = free, errno.EPERM  # a refused check does not prove a free port
        self.run_setup()
        self.assertIn('could not be checked', self.expect('CONFLICT', 'archive'))

    def test_no_docker_command(self):
        (self.bin / 'docker').unlink()
        self.run_setup()
        self.assertEqual('WAITING_OWNER', self.state('archive'))

    def test_entry_files(self):
        self.private(self.H / '.codex/AGENTS.md', '')
        self.run_setup()
        self.assertEqual('MISSING', self.state('instructions'))
        self.private(self.H / '.claude/CLAUDE.md', 'mine')
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('instructions'))
        self.assertIn('~/.claude/CLAUDE.md', self.row('instructions')['reason'])
        self.assertIn('--instruction-spec', self.row('instructions')['action'])

    def test_codex_hooks_of_other_origin(self):
        doc = self.connected(self.server().server_port)
        credential = self.private(self.base / 'capture' / 'alpha.cred.json', '{}')
        mapping = self.private(self.base / 'capture' / 'map.json', {'projects': [
            {'root': doc['projects'][0]['root'], 'project': self.ids[0], 'source_instance': 's', 'credential_file': str(credential)}]})
        hook = lambda command: {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}}
        self.private(self.H / '.codex/hooks.json', hook('AF_CODEX_CATCHER_MAP=%s /x/codex-capture-hook.sh' % mapping))
        self.run_setup()
        self.assertEqual(['EXTERNAL', 'EXTERNAL', 'OFF'], [self.state('codex capture', n) for n in (None, 'alpha', 'beta')])
        self.private(self.H / '.codex/hooks.json', hook('/x/codex-capture-hook.sh'))
        self.run_setup()
        self.assertEqual('CONFLICT', self.state('codex capture', 'beta'))

    def test_listed_projects_without_access_are_off(self):
        self.connected(self.server().server_port)
        self.edit_list(lambda entries: entries[1].pop('archive'))
        self.run_setup()
        self.assertIn('off for: beta', self.expect('PRESENT', 'search'))
        def change(entries):
            entries[0].pop('archive'); entries[0]['capabilities']['capture'] = {'enabled': True, 'channel': 'project-local'}
        self.edit_list(change)
        self.private(self.base / 'work/alpha/.claude/settings.local.json', {'hooks': {'Stop': [{'hooks': [{
            'type': 'command', 'command': 'AF_CAPTURE_PROJECT=%s /x/claude-code-stop-hook.sh' % self.ids[0]}]}]}})
        self.run_setup()
        self.expect('EXTERNAL', 'claude capture', 'alpha')
        for row in (('codex capture', 'alpha'), ('codex capture', 'beta'), ('claude capture', 'beta'), ('search', None)):
            self.assertIn('turn', self.expect('OFF', *row))
            self.assertEqual('none', self.row(*row)['action'])

    def test_a_listed_project_under_another_name(self):
        doc = self.connected(self.server().server_port)
        root = Path(doc['projects'][0]['root'])
        link = self.base / 'work/link'; link.symlink_to(root)
        twin = self.base / 'other/alpha'; (twin / '.git').mkdir(parents=True)
        self.run_setup('--project', str(twin))
        [new] = [r for r in self.rows if r['module'] == 'project' and r['state'] != 'PRESENT']
        self.assertIn('taken by another project', new['reason'])
        spellings = [link] + ([root.with_name('ALPHA')] if root.with_name('ALPHA').exists() else [])
        self.run_setup(*[x for p in spellings for x in ('--project', str(p))])
        self.assertEqual({'alpha', 'beta'}, {r['project'] for r in self.rows if 'project' in r})
        (self.S / P.LIST).write_text('{')
        self.run_setup('--project', str(root))
        for module in ('project', 'claude capture', 'codex capture'):
            self.assertIn('unknown', self.expect('CONFLICT', module, 'alpha'))
        self.run_setup()
        for module in ('claude capture', 'codex capture', 'search'):
            self.expect('CONFLICT', module)

    def test_a_linked_worktree_waits(self):
        path = self.base / 'work/tree'; path.mkdir(parents=True); (path / '.git').write_text('gitdir: /x')
        self.run_setup('--project', str(path))
        for module in ('project', 'claude capture', 'codex capture'):
            self.assertIn('worktree', self.expect('CONFLICT', module, 'tree'))

    def test_a_new_project_captured_already(self):
        self.connected(self.server().server_port)
        hook = lambda command: {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}}
        for name in ('settings.json', 'settings.local.json'):
            p = self.checkout(name[:-5])
            self.private(p / '.claude' / name, hook('/x/claude-code-stop-hook.sh')); self.private(p / '.codex/hooks.json', hook('/x/codex-capture-hook.sh'))
            self.run_setup('--project', str(p))
            for module in ('claude capture', 'codex capture'):
                self.expect('EXTERNAL', module, p.name)
            self.assertIn('project %s was named, but' % p.name, ' '.join(self.out['notes']))
        p = self.checkout('unreadable'); self.private(p / '.claude/settings.json', {'hooks': [{}]})  # not proof of no hook
        self.run_setup('--project', str(p))
        self.assertIn('cannot be read', self.expect('CONFLICT', 'claude capture', p.name))
        self.private(self.H / '.claude/settings.json', hook('/x/claude-code-stop-hook.sh'))
        self.private(self.H / '.codex/hooks.json', hook('/x/codex-capture-hook.sh'))
        self.run_setup('--project', str(self.checkout('new')))
        for module in ('claude capture', 'codex capture'):
            self.expect('CONFLICT', module, 'new')

    def test_enabled_capture_needs_its_hook_and_grant(self):
        """Listed as captured by the global hook: PRESENT only when the hook is registered and the grant works."""
        sys.path.insert(0, str(self.C / 'tools')); self.addCleanup(sys.path.remove, str(self.C / 'tools'))
        import host_detect
        s = host_detect.Survey(self.H, self.K, [], None)
        s.archive_state = 'EXTERNAL'
        entry = {'id': 'i', 'name': 'alpha', 'root': str(self.checkout('alpha')),
                 'capabilities': {'capture': {'enabled': True, 'channel': 'global'}}}
        for expected, problem, command, grant in (('PRESENT', None, 'hook', []), ('CONFLICT', None, None, []), ('CONFLICT', 'x', None, []),
                                                  ('CONFLICT', None, 'hook', ['capture grant refused']),
                                                  ('PRESENT', None, 'hook', ['search grant refused'])):
            s.rows, s.grants = [], {'i': grant}
            s.claude_project(entry, problem, command)
            self.assertEqual([expected], [r['state'] for r in s.rows], (problem, command, grant))

    HOOK = staticmethod(lambda command: {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}})

    def test_capture_that_was_asked_for(self):
        server = self.server()
        doc = self.connected(server.server_port)
        self.edit_list(lambda entries: entries[1].pop('archive'))
        self.run_setup()
        self.assertIn('first project', (self.expect('MISSING', 'capture registration'), self.row('capture registration')['action'])[1])
        for argument in ('alpha', doc['projects'][0]['root']):
            self.run_setup('--capture', argument, '--capture', 'beta', '--capture', 'gamma')
            self.expect('MISSING', 'claude capture', 'alpha')
            self.assertEqual(('install', 'install'), (self.row('claude capture', 'alpha')['action'], self.row('capture registration')['action']))
            self.expect('OFF', 'codex capture', 'alpha')
            self.expect('CONFLICT', 'claude capture', 'beta')  # no archive record
            self.assertIn('kit.py project remove', self.row('claude capture', 'beta')['action'])
            self.assertIn('no listed project has this name', self.expect('CONFLICT', 'project', 'gamma'))
        self.assertIn('worker kind none', ' '.join(self.out['notes']))
        self.private(self.H / '.claude/settings.json', self.HOOK('/x/claude-code-stop-hook.sh'))
        self.run_setup('--project', doc['projects'][0]['root'])
        self.expect('EXTERNAL', 'capture registration')
        self.expect('CONFLICT', 'claude capture', 'alpha')

    def test_projects_and_capture_wait_for_the_archive(self):
        self.connected(self.port)
        new = self.checkout('gamma')
        self.run_setup('--project', str(new), '--capture', 'alpha')
        for row in (('project', 'gamma'), ('claude capture', 'gamma'), ('claude capture', 'alpha')):
            self.expect('MISSING', *row)
            self.assertIn('waits for: archive', self.row(*row)['action'])
        shutil.rmtree(self.K)
        self.run_setup('--project', str(new))
        self.assertIn('waits for: archive configuration', self.row('project', 'gamma')['action'])
        self.assertIn('connect this kit', self.row('archive configuration')['action'])  # setup can create one here

    def test_a_worker_that_is_not_loaded(self):
        sys.path.insert(0, str(self.C / 'tools')); self.addCleanup(sys.path.remove, str(self.C / 'tools'))
        import host_detect
        s = host_detect.Survey(self.H, self.K, [], None)
        s.archive_state = 'EXTERNAL'
        entry = {'id': 'i', 'name': 'alpha', 'root': str(self.checkout('alpha')), 'archive': {'worker': 'label'},
                 'capabilities': {'capture': {'enabled': True, 'channel': 'global'}}}
        for asked, loaded, expected in ((True, False, 'PARTIAL'), (True, True, 'PRESENT'), (False, False, 'PRESENT')):
            s.rows, s.captured = [], {host_detect.same_folder(entry['root'])} if asked else set()
            with patch.object(host_detect.archive, 'worker_loaded', return_value=loaded) as probe:
                s.claude_project(entry, None, 'hook')
            self.assertEqual((expected, asked), (s.rows[0]['state'], probe.called))

    def captured(self):
        """alpha is captured through the kit; only the list says so, which is what the worker row reads."""
        cfg = self.config(self.server().server_port); self.older_kit(); doc = self.list_projects(cfg, 'alpha'); ident = self.ids[0]
        files, worker = P.A.plan_files(cfg, self.K, ident, 'alpha', True); credential = Path(files['capture_credential'])
        doc['projects'][0].update(archive=P.A.new_record(ident, 'alpha', files, worker, True))
        doc['projects'][0]['capabilities']['capture'] = {'enabled': True, 'channel': 'global'}
        queue = self.base / 'capture/capture-queue'; queue.mkdir(mode=0o700)
        doc['routes'][ident] = {'source_instance': 'claude-alpha', 'credential_file': str(credential), 'queue_dir': str(queue), 'status_file': str(self.base / 'capture/s')}
        self.private(credential, {'principal_id': 'p-%s-capture' % ident, 'epoch': 1, 'secret': SECRET}); self.private(self.S / P.LIST, P.encode(doc).decode())
        return cfg, queue, ident, doc['routes'][ident]

    def asked(self):
        calls = self.supervisor / 'calls'
        found = {c.split()[0] for c in calls.read_text().splitlines()} if calls.exists() else set(); calls.write_text(''); return found

    def test_the_capture_worker(self):
        """SIMULATED Linux: when the one worker is wanted, and what it waits for. The table only asks the supervisor."""
        self.linux(); self.expect('OFF', 'capture worker'); self.assertEqual(set(), self.asked())
        cfg, queue, ident, route = self.captured(); booted = self.root / 'run/systemd/system'
        self.linux(); self.expect('WAITING_OWNER', 'capture worker'); self.assertIn('/etc/wsl.conf', self.row('capture worker')['action'])
        self.assertIn('worker kind none', ' '.join(self.out['notes'])); self.assertEqual(set(), self.asked())
        booted.mkdir(parents=True); self.login = self.base; self.linux(); self.assertIn('login home', self.expect('CONFLICT', 'capture worker')); self.login = self.H
        (self.supervisor / 'refuse-show').write_text(''); self.linux(); self.assertIn('does not answer', self.expect('WAITING_OWNER', 'capture worker'))
        (self.supervisor / 'refuse-show').unlink(); self.linux(); self.expect('MISSING', 'capture worker')
        self.assertIn('kit.py project worker --install', self.row('capture worker')['action']); self.assertIn('enable-linger', ' '.join(self.out['notes']))
        self.assertEqual({'show', 'is-active'}, self.asked())
        [name, _] = P.A.queue_names([(ident, route)], [cfg['endpoint']]); beat = queue / (name + '.worker'); beat.write_text(''); beat.chmod(0o600)
        self.linux(); self.expect('EXTERNAL', 'capture worker'); self.assertEqual(set(), self.asked()); self.assertNotIn('worker', ' '.join(self.out['notes']))
        os.utime(beat, (1, 1)); self.linux(); self.expect('MISSING', 'capture worker')
        # The sign of life of a capture_worker.py that the owner supervises settles the row; an old one does not.
        self.asked(); sign = self.private(self.S / 'capture.worker', ''); self.linux(); self.expect('EXTERNAL', 'capture worker'); self.assertEqual(set(), self.asked())
        os.utime(sign, (1, 1)); self.linux(); self.expect('MISSING', 'capture worker'); sign.unlink(); self.asked()
        # A symbolic link on the way to the unit, or to the state folder: named with what to do, and only when a worker is wanted.
        real = self.base / 'dotfiles'; real.mkdir(); (self.H / '.config').symlink_to(real); self.linux(); reason = self.expect('CONFLICT', 'capture worker')
        self.assertIn('~/.config is a symbolic link', reason); self.assertIn('then repeat', self.row('capture worker')['action']); self.assertEqual(set(), self.asked())
        unit = P.A.worker_file('systemd', self.H); unit.parent.mkdir(parents=True); unit.write_text('mine'); op = '1' * 32  # also while a project write is unfinished
        self.private(self.S / P.BACKUPS / op / 'op.json', {'op': op, 'command': 'x', 'files': []}); self.private(self.S / P.MARKER, {'op': op}); self.linux()
        self.assertIn('~/.config is a symbolic link', self.expect('CONFLICT', 'capture worker')); (self.S / P.MARKER).unlink()
        (self.H / '.config').unlink(); real = self.K / 'state'; self.S.rename(real); self.S.symlink_to(real); self.linux()
        self.assertIn('.ai-factory-state is a symbolic link', self.expect('CONFLICT', 'capture worker')); self.S.unlink(); real.rename(self.S)
        self.private(self.S / 'workers.json', '{}'); self.linux(); self.assertIn('cannot be used', self.expect('CONFLICT', 'capture worker'))
        (self.S / 'workers.json').unlink(); self.run_setup(platform='darwin'); self.expect('MISSING', 'capture worker')  # kind none on a Mac: the same worker, as a LaunchAgent
        for name in ('agents', 'logs'): (self.base / name).mkdir(mode=0o700)
        cfg['worker'] = {'kind': 'launchd', 'agents_dir': str(self.base / 'agents'), 'log_dir': str(self.base / 'logs'), 'python': sys.executable}
        self.private(self.S / 'archive.json', cfg); self.run_setup(platform='darwin'); self.assertIn('its own worker', self.expect('OFF', 'capture worker'))

    def test_the_capture_worker_without_the_component(self):
        """Tools from a tree without capture-bridge: no sign of life can be read. A bridge that is there but broken still shows."""
        bridge = self.C / P.A.BRIDGE; self.linux(); self.expect('OFF', 'capture worker')
        bridge.write_text('raise OSError'); self.linux(); self.assertIn('OSError', self.expect('CONFLICT', 'capture worker'))
        shutil.rmtree(bridge.parent); self.linux(); self.expect('OFF', 'capture worker')

    def test_no_pin_but_registrations_with_an_interpreter(self):
        cfg = self.config(self.server().server_port)
        self.older_kit()
        cfg['worker'] = {'kind': 'launchd', 'agents_dir': '/x', 'log_dir': '/x', 'python': sys.executable}
        self.private(self.S / 'archive.json', cfg)
        for argv in ((), ('--python', '/usr/bin/python3')):
            self.run_setup(*argv)
            self.assertIn(sys.executable, self.expect('WAITING_OWNER', 'python pin'))
            self.assertIn('--python ' + sys.executable, self.row('python pin')['action'])
        self.run_setup('--python', sys.executable)
        self.assertNotIn('already use', self.row('python pin')['reason'])
        other = '/other/python3 -I -B %s/tools/dashboard_reminder.py --host claude' % self.K
        self.private(self.H / '.claude/settings.json', self.HOOK(other))
        self.run_setup('--python', sys.executable)
        self.assertIn('/other/python3', self.expect('WAITING_OWNER', 'python pin'))
        self.assertIn('one interpreter first', self.row('python pin')['action'])

    def test_an_absent_list_with_traces_is_unknown(self):
        def backup(before):
            op = '1' * 32
            self.private(self.S / P.BACKUPS / op / 'op.json', {'op': op, 'command': 'x', 'files': [
                {'path': str(self.S / P.LIST), 'before': before}]})
        client = self.K / P.A.SEARCH_CLIENT
        new = self.checkout('gamma')
        for leave in (lambda: self.private(client.with_name('search-routes.json'), {'version': 1, 'projects': {'alpha': {}}}),
                      lambda: self.private(self.S / 'search-contracts/x.md', 'x'), lambda: backup({'sha256': '0', 'mode': 384})):
            leave()
            self.run_setup('--project', str(new))
            self.assertIn('it is absent, but', self.expect('CONFLICT', 'project list'))
            self.expect('CONFLICT', 'project', 'gamma')
            self.expect('CONFLICT', 'claude capture', 'gamma')
            shutil.rmtree(self.K)
        backup(None)  # a first install that was restored
        (self.S / P.BACKUPS / '.DS_Store').write_text(''); (self.S / P.BACKUPS / ('2' * 32)).mkdir()
        self.run_setup('--project', str(new))
        self.expect('MISSING', 'project list')
        self.expect('MISSING', 'archive')

    def test_rows_name_what_could_not_be_searched(self):
        self.docker('default', 'second'); (self.fake / 'second.fails').write_text('')
        doc = self.connected(self.server().server_port)
        self.run_setup('--project', str(self.base / 'work/gone'))
        self.expect('OFF', 'dashboard')
        self.assertEqual([], self.modules('handoff'))  # an unusable folder is its own row only
        self.private(Path(doc['projects'][1]['root']) / '.claude/settings.json', '{')
        self.dashboard = True
        self.run_setup()
        self.assertIn('project beta', self.expect('CONFLICT', 'dashboard'))
        self.assertEqual([], self.modules('handoff'))  # no script of it is installed

    def test_unfinished_installs(self):
        """project-enrolments.json as `kit.py project install` leaves it when it stops after its first archive change."""
        self.connected(self.server().server_port)
        gamma, delta, twin = (self.checkout(n) for n in ('gamma', 'delta', 'twin'))
        def record(*rows):
            self.ids += [i for i, *_ in rows]
            self.private(self.S / 'project-enrolments.json', {'schema': 1, 'enrolments': [
                {'id': i, 'name': name, 'root': str(root), 'endpoint': 'http://127.0.0.1:1', 'principals': ['p-%s-%s' % (i, op) for op in ops]}
                for i, name, root, ops in rows]})
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        record((first, 'other-name', gamma, ('search',)), (second, 'twin', delta, ('capture', 'search')))
        self.run_setup('--project', str(gamma), '--project', str(twin))
        self.assertIn('interrupted', self.expect('PARTIAL', 'project', 'other-name'))
        self.assertIn('repeat the same', self.row('project', 'other-name')['action'])
        self.expect('MISSING', 'claude capture', 'other-name')
        [named, shown] = [r for r in self.rows if r.get('project') == 'twin' and r['module'] == 'project']
        self.assertEqual(('CONFLICT', 'PARTIAL'), (named['state'], shown['state']))  # its name belongs to the other install
        self.assertIn('project remove --id', shown['action'])
        # The loop repeats the command it started with, and only for a project that was named.
        sys.path.insert(0, str(self.C / 'tools')); self.addCleanup(sys.path.remove, str(self.C / 'tools'))
        import setup_host
        for folder, options in ((gamma, ('--no-capture',)), (delta, ()), (twin, ('--no-capture',))):
            s = setup_host.Setup.__new__(setup_host.Setup)
            s.s = setup_host.detect.Survey(self.H, self.K, [], None); s.s.unfinished_installs = s.s.enrolments()
            with patch.object(s, 'project', create=True) as project:
                s.do_install({'folder': folder, 'target': None})
            project.assert_called_once_with('install', folder, *options)
        # A row whose id is listed is a finished install.
        record((self.ids[0], 'alpha', self.base / 'work/alpha', ('search',)))
        self.run_setup('--project', str(gamma))
        self.expect('MISSING', 'project', 'gamma')
        self.expect('PRESENT', 'project', 'alpha')
        for broken in ('{', 'null', '{"schema": 2, "enrolments": []}', '{"schema": 1, "enrolments": [{"id": "x"}]}', '[]'):
            with self.subTest(broken=broken):
                self.private(self.S / 'project-enrolments.json', broken)
                self.run_setup('--project', str(gamma))
                for module in ('project', 'claude capture', 'codex capture'):
                    reason = self.expect('CONFLICT', module, 'gamma')
                    self.assertIn('project-enrolments.json', reason)
                    if broken != 'null': self.assertIn('`project remove`', reason)  # the way out is not cut off
                self.expect('PRESENT', 'project', 'alpha')
        (self.S / P.LIST).unlink(); shutil.rmtree(self.S / 'search-contracts')
        (self.K / P.A.SEARCH_CLIENT).with_name('search-routes.json').unlink()
        self.run_setup()
        self.assertIn('project-enrolments.json', self.expect('CONFLICT', 'project list'))

    def test_temporary_files_are_named(self):
        self.older_kit()
        self.private(self.H / '.claude/.kit-abc', 'x'); self.private(self.S / '.kit-def', 'x')
        self.run_setup()
        self.assertRegex(' '.join(self.out['notes']), r'by hand: <kit>/.ai-factory-state/.kit-def, ~/.claude/.kit-abc')

    def test_leftover_handoff_hooks(self):
        """No row without a trace; one row that names every file whose hook still runs the removed scripts of this kit."""
        doc = self.connected(self.server().server_port)
        self.private(self.S / 'handoff.json', '{"broken')  # a record of the removed handoff is no trace and is not read
        self.run_setup()
        self.assertEqual([], self.modules('handoff'))
        hook = lambda root: {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'python3 %s/runtime/session-size/native.py' % root}]}]}}
        self.private(self.H / '.claude/settings.json', hook(self.base / 'another-kit'))
        self.run_setup()
        self.assertEqual([], self.modules('handoff'))
        self.private(self.H / '.claude/settings.json', hook(self.K))
        project = Path(doc['projects'][1]['root'])
        self.private(project / '.claude/settings.local.json', hook(self.K))
        self.run_setup()
        reason = self.expect('CONFLICT', 'handoff')
        for text in ('~/.claude/settings.json', str(project / '.claude/settings.local.json').replace(str(self.H), '~')):
            self.assertIn(text, reason)
        self.assertIn('docs/reference/managed-kit-connections/handoff.md', self.row('handoff')['action'])

    def test_dashboard_off_and_manual(self):
        self.connected(self.server().server_port)
        self.run_setup()
        self.expect('OFF', 'dashboard')
        self.dashboard = True
        self.private(self.S / P.DB.CONFIG, dict(schema=2, binary='/manual/publisher', feed='/manual/feed',
                                                projects=str(self.S / P.DB.GENERATED)))
        out = self.run_setup()
        self.assertIn('whether it runs', self.expect('PRESENT', 'dashboard'))
        self.assertNotIn('dashboard', [a['kind'] for a in out['actions']])
        self.assertFalse(any('SecurityOptions' in c for c in (self.fake / 'calls').read_text().splitlines()))

    def test_dashboard_traces(self):
        self.dashboard = True
        self.connected(self.server().server_port)
        self.run_setup()
        self.expect('MISSING', 'dashboard')
        self.assertIn('not created yet', self.row('dashboard')['reason'])
        self.assertIn('alpha', ' '.join(self.out['notes']))
        hook = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': '/x/dashboard_reminder.py --host claude'}]}]}}
        for name, data in ((self.S / P.DB.CONFIG, 'null'), (self.S / P.REMINDER_REG, '{}'),
                           (self.H / '.claude/settings.json', hook),
                           (self.fake / 'default.ps', 'factory-dashboard\tx\texited\t\t\t\n')):
            with self.subTest(trace=name.name):
                self.private(name, data)
                self.run_setup()
                self.expect('CONFLICT', 'dashboard')
                name.unlink()
        free, self.dashboard_port = self.dashboard_port, self.server().server_port
        self.run_setup()
        self.expect('CONFLICT', 'dashboard')
        self.dashboard_port = free
        self.edit_list(lambda entries: entries[0]['capabilities'].update(dashboard={'id': 'alpha', 'name': 'Alpha'}))
        self.run_setup()
        self.expect('MISSING', 'dashboard')

    def linux(self, *argv, **mounts):
        """The table on SIMULATED Linux: ext4 everywhere except the given folders of the fixture."""
        return self.run_setup(*argv, platform='linux', mounts={'/': 'ext4', **mounts})

    def test_wsl_facts_and_a_changed_pin(self):
        """SIMULATED Linux: a recorded pin is judged by the trust walk, as on macOS."""
        for name, data in (('proc/version', 'Linux 6 Microsoft'), ('mnt/c/Users/someone/AppData/Roaming/npm/claude.cmd', '')):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True); (self.root / name).write_text(data)
        self.private(self.S / 'host.json', {'schema': 1, 'python': {
            'path': '/usr/bin/python3', 'resolved': '/usr/bin/python3', 'sha256': '0' * 64, 'approved_at': 'x'}})
        out = self.linux()
        self.expect('CONFLICT', 'python pin')
        self.assertTrue(self.host['system'].startswith('WSL2'))
        self.assertEqual(('not running', 'off'), (self.host['systemd'], self.host['systemd lingering']))
        self.assertIn('Windows side: npm', self.host['claude'])
        self.assertNotIn('someone', json.dumps(out))

    def test_linux_managed_folders_on_a_drive_mount(self):
        """SIMULATED Linux."""
        self.connected(self.server().server_port)
        (self.H / '.codex').mkdir()
        for label, folder in (('home', self.H), ('home/.codex', self.H / '.codex'), ('kit', self.K), ('kit state', self.S)):
            for kind in ('9p', 'drvfs', 'virtiofs'):
                with self.subTest(folder=label, kind=kind):
                    self.linux(**{str(folder): kind})
                    reason = self.expect('CONFLICT', 'kit')
                    self.assertRegex(reason, r'(^|, )%s[,:]' % label)
                    self.assertIn('mount (%s)' % kind, reason)
        self.linux(**{str(self.H / '.codex'): None})
        self.assertIn('cannot be determined', self.expect('CONFLICT', 'kit'))
        self.linux()
        self.assertNotIn('mount', self.row('kit')['reason'])
        self.expect('PRESENT', 'archive configuration')

    def test_linux_secrets_and_queues_on_a_drive_mount(self):
        """SIMULATED Linux."""
        self.older_kit()
        cfg = self.config(self.server().server_port)
        doc = self.list_projects(cfg, 'alpha')
        queue = self.base / 'queues'
        doc['routes'][self.ids[0]] = {'source_instance': 'host', 'credential_file': str(self.base / 'capture/a.json'),
                                      'queue_dir': str(queue / 'alpha'), 'status_file': str(self.base / 'capture/a.status')}
        queue.mkdir()
        doc['projects'][0]['capabilities']['capture'] = {'enabled': True, 'channel': 'global'}  # a route needs capture on
        files, worker = P.A.plan_files(cfg, self.K, self.ids[0], 'alpha', True)
        doc['projects'][0]['archive'] = P.A.new_record(self.ids[0], 'alpha', files, worker, True)
        self.private(self.S / P.LIST, P.encode(doc).decode())
        for label, folder in (('operator secret file', self.base / 'operator'), ('search dir', self.base / 'search'),
                              ('capture dir', self.base / 'capture'), ('capture queue dir', queue)):
            with self.subTest(place=label):
                self.linux(**{str(folder): '9p'})
                reason = self.expect('CONFLICT', 'archive configuration')
                self.assertIn(label, reason)
                self.assertIn('host share mount (9p)', reason)

    def test_linux_project_on_a_drive_mount(self):
        """SIMULATED Linux: such a project is not a conflict, but writes there are not proven."""
        self.connected(self.server().server_port)
        new = self.checkout('gamma')
        for place, kind in ((self.base / 'work', '9p'), (new, None)):
            self.linux('--project', str(new), **{str(place): kind})
            if kind:
                self.assertIn('not proven', self.expect('PRESENT', 'project', 'alpha'))
            self.assertIn('not proven', self.expect('WAITING_OWNER', 'project', 'gamma'))
            for module in ('claude capture', 'codex capture'):
                self.expect('WAITING_OWNER', module, 'gamma')
                self.assertEqual('waits for: project', self.row(module, 'gamma')['action'])
        self.linux('--project', str(new))
        self.expect('MISSING', 'project', 'gamma')
        self.assertNotIn('not proven', self.expect('PRESENT', 'project', 'alpha'))

    def test_linux_python_step_names_a_folder_that_passes(self):
        """SIMULATED Linux: only a folder that passes the trust walk now is printed."""
        python = self.bin / 'python3.13'
        python.write_text('#!/bin/sh\nexit 0\n'); python.chmod(0o775)
        shared, own = self.base / 'shared', self.base / 'own'
        shared.mkdir(); shared.chmod(0o2775); own.mkdir(mode=0o755)
        action = lambda places, **mounts: (self.run_setup(platform='linux', mounts={'/': 'ext4', **mounts}, places=places),
                                           self.row('python pin')['action'])[1]
        self.assertIn('below %s:' % own, action([shared, own]))
        self.assertIn('refused', self.expect('WAITING_OWNER', 'python pin'))
        self.assertIn('group-writable', self.row('python pin')['reason'])
        self.assertIn('below ~:', action([shared]))
        (self.H / '.local').mkdir(mode=0o755)
        self.assertIn('below ~/.local:', action([shared]))
        self.assertIn('none of the usual folders', action([own], **{'/': 'zfs'}))
        python.chmod(0o755)
        action([own])
        self.expect('MISSING', 'python pin')
        python.write_text('#!/bin/sh\nexit 1\n')  # its name is not a proof of its version
        action([own])
        self.assertIn('is not Python 3.13 or newer', self.expect('WAITING_OWNER', 'python pin'))

    @unittest.skipUnless(sys.platform.startswith('linux'), 'needs a real Linux host')
    def test_real_linux_file_systems(self):
        """REAL Linux answers, nothing simulated."""
        self.connected(self.server().server_port)
        self.run_setup()
        for module in ('kit', 'archive configuration'):
            self.assertNotRegex(self.row(module)['reason'], 'mount|cannot be determined')
        self.expect('PRESENT', 'archive configuration')

    def test_broken_state_files(self):
        self.dashboard = True
        broken = {'projects.json': 'project list', 'archive.json': 'archive', 'installed.json': 'kit', 'host.json': 'python pin',
                  'model-routing.json': 'routing', 'dashboard.json': 'dashboard',
                  'bootstrap-run.json': 'kit', 'bootstrap-owned.json': 'skills', 'instruction-registration.json': 'instructions'}
        for name, module in broken.items():
            with self.subTest(name=name):
                path = self.private(self.S / name, '{"broken')
                self.run_setup()
                self.assertEqual('CONFLICT', self.state(module), self.row(module))
                if name == 'projects.json':
                    self.assertEqual('CONFLICT', self.state('archive'))
                path.unlink()

    # --- an unfinished phase 1 run ---

    def phase1_run(self, stops):
        """Run the phase 1 steps in this home with stub steps; `stops` maps a step to the exception it ends with."""
        import bootstrap_host as host
        def step(name):
            def run(a, ctx):
                if name in stops: raise stops[name]
                return 'DONE'
            return run
        a = SimpleNamespace(home=self.H, kit=self.K, source=self.C, python=sys.executable, agents=None)
        with patch.dict(host.STEP_FUNCS, {name: step(name) for name in host.STEPS}):
            return host.run_steps(a, host.collect_inputs(a), ['core'])[0]

    def run_record(self, change=None):
        path = self.S / 'bootstrap-run.json'
        record = json.loads(path.read_text())
        if change:
            change(record); self.private(path, record)
        self.assertEqual(0o600, path.stat().st_mode & 0o777)
        return record

    def stop_reasons(self):
        self.run_setup()
        self.assertEqual('PARTIAL', self.state('kit'), self.row('kit'))
        return {r['module']: r['reason'] for r in self.rows if 'step ' in r['reason'] and r['module'] != 'archive'}

    @unittest.skipIf(sys.version_info < (3, 13), 'phase 1 pins Python 3.13 or newer')
    def test_a_stopped_run_keeps_its_reason(self):
        import bootstrap_host as host
        time = r'\d{4}-\d\d-\d\d \d\d:\d\d UTC'
        for step, module in (('export', 'kit'), ('install', 'kit'), ('seed', 'instructions'), ('skills', 'skills'), ('routing', 'routing')):
            with self.subTest(step=step):
                out = self.phase1_run({step: host.StepError('no luck in %s/x with %s' % (self.H, step))})
                self.assertEqual(('BLOCKED', step), (out['status'], out['step']))
                self.assertEqual(out['reason'], self.run_record()['stopped']['reason'])
                found = self.stop_reasons()
                self.assertEqual({'kit', module}, set(found))
                for reason in found.values():
                    self.assertRegex(reason, 'step %s stopped %s: no luck in ~/x with %s$' % (step, time, step))
        self.assertRegex(self.run_setup(json_output=False), 'PARTIAL .*step routing stopped %s: no luck' % time)
        # Every earlier reason went with its attempt; success leaves none in the table.
        attempts = self.run_record()['attempts']
        self.assertEqual(['export', 'install', 'seed', 'skills'], [a['stopped']['step'] for a in attempts])
        self.assertNotIn('after', attempts[0]['stopped'])
        self.assertEqual('APPLIED', self.phase1_run({})['status'])
        record = self.run_record()
        self.assertNotIn('stopped', record)
        self.assertEqual('routing', record['attempts'][-1]['stopped']['step'])
        self.run_setup()
        self.assertNotIn('no luck', json.dumps(self.out))
        self.phase1_run({'seed': host.StepError('later')})
        for _ in range(12): self.phase1_run({'seed': host.StepError('later')})
        self.assertEqual(10, len(self.run_record()['attempts']))
        self.assertIn('later', self.stop_reasons()['kit'])

    @unittest.skipIf(sys.version_info < (3, 13), 'phase 1 pins Python 3.13 or newer')
    def test_a_step_without_a_recorded_reason(self):
        import bootstrap_host as host
        killed = 'stopped without a result in step skills'
        self.phase1_run({'seed': host.StepError('earlier')})
        with self.assertRaises(KeyboardInterrupt): self.phase1_run({'skills': KeyboardInterrupt()})
        self.assertEqual('APPLYING', self.run_record()['steps']['skills'])
        found = self.stop_reasons()
        self.assertEqual({'kit', 'skills'}, set(found))
        for reason in found.values(): self.assertTrue(reason.endswith('; ' + killed), reason)
        self.assertNotIn('earlier', json.dumps(self.out))
        # An unexpected error is not a refusal, but its reason stays, without the data it may quote.
        with self.assertRaises(KeyError): self.phase1_run({'skills': KeyError('private')})
        self.assertRegex(self.stop_reasons()['kit'], r'step skills stopped .*: unreadable or unexpected data \(KeyError\)$')
        # A record of a version that kept no reason.
        self.phase1_run({'skills': host.StepError('new reason')})
        self.run_record(lambda r: (r.pop('stopped'), [a.pop('stopped', None) for a in r['attempts']]))
        self.assertTrue(self.stop_reasons()['kit'].endswith('; step skills failed, its reason was not recorded'))
        # That version continues a record of this one: it adds an attempt and leaves the entry it does not know.
        self.phase1_run({'skills': host.StepError('new reason')})
        self.assertIn('new reason', self.stop_reasons()['kit'])
        self.run_record(lambda r: r['attempts'].append({'steps': dict(r['steps'])}))
        self.assertTrue(self.stop_reasons()['kit'].endswith('its reason was not recorded'))
        self.phase1_run({'skills': host.StepError('after that')})
        self.assertNotIn('stopped', self.run_record()['attempts'][-1])
        # A damaged entry is no reason and no broken table.
        for damaged in ('text', None, [], {}):
            self.run_record(lambda r: r.update(stopped=damaged))
            self.assertTrue(self.stop_reasons()['kit'].endswith('its reason was not recorded'))

    @unittest.skipIf(sys.version_info < (3, 13), 'phase 1 pins Python 3.13 or newer')
    def test_a_long_reason_and_the_preview_id(self):
        import bootstrap_host as host
        self.phase1_run({'install': host.StepError('first\nsecond\tthird \x1b[31m' + 'x' * 5000)})
        stopped = self.run_record()['stopped']
        self.assertEqual(1000, len(stopped['reason']))
        self.assertTrue(stopped['reason'].startswith('first second third'))
        reason = self.stop_reasons()['kit']
        self.assertIn('first second third', reason)
        self.assertNotIn('\x1b', reason)
        self.assertLessEqual(len(reason), 600)
        ident = self.out['preview_id']
        self.run_record(lambda r: r['stopped'].update(reason='another', time='2001-01-01 00:00 UTC'))
        self.assertIn('stopped 2001-01-01 00:00 UTC: another', self.stop_reasons()['kit'])
        self.assertEqual(ident, self.out['preview_id'])

    @unittest.skipIf(sys.version_info < (3, 13), 'phase 1 pins Python 3.13 or newer')
    def test_a_failed_save_does_not_hide_the_error(self):
        import bootstrap_host as host
        real = host.save_run
        def save(root, record):
            if 'FAILED' in record['steps'].values(): raise OSError(28, 'No space left on device')
            real(root, record)
        with patch.object(host, 'save_run', save):
            out = self.phase1_run({'skills': host.StepError('the real reason')})
            self.assertEqual(('BLOCKED', 'skills', 'the real reason'), (out['status'], out['step'], out['reason']))
            with self.assertRaisesRegex(TypeError, 'the real error'): self.phase1_run({'skills': TypeError('the real error')})
        self.assertEqual('APPLYING', self.run_record()['steps']['skills'])
        self.assertTrue(self.stop_reasons()['kit'].endswith('; stopped without a result in step skills'))

    @unittest.skipIf(sys.version_info < (3, 13), 'phase 1 pins Python 3.13 or newer')
    def test_a_private_path_across_the_cut(self):
        """The paths before it shrink in the output, so the end of the stored text is shown."""
        import bootstrap_host as host
        filler = ' '.join('/x/%s/secret' % ('d' * 88) for _ in range(9))
        self.assertLess(len(filler), 960)
        path = '/vault/%s/hidden/operator.cred.json' % ('p' * (985 - len(filler)))
        text = filler + ' end ' + path
        self.assertTrue(len(filler) < 1000 < text.index('.cred'))
        self.phase1_run({'skills': host.StepError(text)})
        for record in (lambda r: None, lambda r: r['stopped'].update(reason=text, time='t ' * 9000)):  # as stored; as found in a file
            self.run_record(record)
            self.assertLess(len(host.stopped_step(self.run_record())[1]), 2100)
            found = json.dumps(self.stop_reasons())
            self.assertIn('stopped', found)
            for part in ('vault', 'hidden', 'ppp', 'ddd'): self.assertNotIn(part, found)
        self.run_record(lambda r: r['stopped'].update(time='now'))
        self.assertTrue(self.stop_reasons()['kit'].endswith('<private path> end'))
        for value, expected in (('a' * 1200, 'a' * 1000), ('b' * 1000 + ' /c', 'b' * 1000), ('/' * 1200, ''),
                                ('x ' + 'y' * 1100 + '/cred', 'x'), ('a\n b', 'a b'), (None, 'None')):
            self.assertEqual(expected, host.one_line(value))

    def test_private_words_are_filtered_in_any_text(self):
        import re, time
        import host_detect
        text = host_detect.Text(self.H, self.K)
        old = re.compile(r'(?i)\S*/\S*(?:cred|secret|token|epoch)\S*')  # what the filter has to be equal to
        for value in ('a/secret', 'secret/a', 'secret/a/TOKEN.x b', 'x=/a/b.cred.json, c', '/epoch', 'epoch', 'a / token', '//cred//', 'q "/a/Secret" z'):
            self.assertEqual(old.sub('<private path>', value), text(value), value)
        start = time.monotonic()
        text('/' * 1000 + ' ' + 'a/' * 5000)
        self.assertLess(time.monotonic() - start, 1)

    def test_command_itself(self):
        """The plain command line, without -B: the table, no bytecode of ours, and what is refused."""
        # Apple's /usr/bin/python3 caches its own start-up modules under HOME before any script runs; -B stops it.
        user = self.base / 'user'; user.mkdir()
        command = [sys.executable, str(self.C / 'tools/bootstrap_host.py'), 'setup', '--home', str(self.H), '--kit', str(self.K)]
        r = self.unchanged(command, user)
        self.assertEqual([], list(user.rglob('*host_detect*')) + list(user.rglob('*bootstrap*')))
        self.assertEqual((0, ''), (r.returncode, r.stderr))
        self.assertIn('Nothing was changed.', r.stdout)
        self.assertIn('Actions', r.stdout)
        for extra in ([], ['--exclusive-window'], ['--exclusive-window', '--preview-id', '0' * 64]):
            r = self.unchanged(command + ['--apply'] + extra, user)
            self.assertEqual(1, r.returncode)
            self.assertIn('BLOCKED: ', r.stdout)
            self.assertNotIn('Traceback', r.stderr)
        r = self.unchanged(command + ['--capture', 'x'], user)
        self.assertIn('no listed project has this name', r.stdout)


class GrantAnswers(unittest.TestCase):
    def setUp(self):
        import host_check
        self.check = host_check
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        cfg = {'endpoint': 'http://127.0.0.1:8780', 'operator_secret_file': 'unused'}
        self.server = P.A.Server(cfg)
        self.s = host_check.detect.Survey(root, root, [], None)
        self.e = dict(id='one', name='alpha', root=str(root), capabilities={'capture': {'channel': 'global'}})
        self.s.doc = {'projects': [self.e]}
        self.rec = self.e['archive'] = dict(alias='alpha', principals={'search': 'fixture-search'}, files={})
        client = root / P.A.SEARCH_CLIENT
        client.parent.mkdir(parents=True)
        client.touch()
        client.with_name('search-routes.json').write_bytes(P.A.routes_with(None, 'alpha', {}))
        for role, value in [('search_epoch', '1'), ('search_secret', SECRET)]:
            path = root / role
            path.touch(mode=0o600)
            path.write_text(value)
            self.rec['files'][role] = str(path)

    def test_comparison_waits_only_for_unanswered_grants(self):
        def compare(*args):
            self.server.health()
            problems = P.A.probe(self.server, 'one', self.rec)
            if problems:
                raise P.A.Blocked('; '.join(problems))
            return dict(status='NOOP')

        with patch.object(P, 'load', return_value=self.s.doc), patch.object(P, 'install', compare), \
             patch.object(P, 'codex_health'), patch.object(P, 'worker_health', return_value=None), \
             patch.object(self.server, 'request') as request:
            request.side_effect = [(200, {}), P.A.ArchiveUnavailable('offline')]
            row = P.check_projects(self.s.root, report_unavailable=True)[0]
            self.assertEqual('WAITING', row['status'])
            self.assertIn('grant check got no answer', row['problem'])
            self.assertNotIn('restore', row['fix'])
            request.side_effect = [(200, {}), (403, {})]
            row = P.check_projects(self.s.root, report_unavailable=True)[0]
            self.assertEqual('PROBLEM', row['status'])
            self.assertIn('search grant', row['problem'])
            Path(self.rec['files']['search_secret']).unlink()
            request.side_effect = [(200, {})]
            row = P.check_projects(self.s.root, report_unavailable=True)[0]
            self.assertEqual('PROBLEM', row['status'])
            self.assertIn('file is missing', row['problem'])

    def test_refusal_before_timeout(self):
        self.rec['principals']['capture'] = 'fixture-capture'
        with patch.object(P.A, 'read_capture', return_value=('fixture-capture', 1, SECRET)), patch.object(
                self.server, 'whoami_status', side_effect=[403, P.A.ArchiveUnavailable('offline')]):
            problems = P.A.probe(self.server, 'one', self.rec)
        self.assertIn('search grant', problems[0])
        self.assertIn('got no answer', problems[1])

    def test_no_answer(self):
        def survey():
            self.s.check_grants('EXTERNAL', self.server, ['healthy'])
            self.s.search()
            self.s.codex_enabled(self.e)
            self.s.claude_project(self.e, None, 'hook')
            return dict(notes=[])

        self.s.codex = dict(problem=None, not_run=[])
        self.s.locked = 'omit unrelated comparisons'
        self.e['capabilities']['capture']['enabled'] = True
        with patch.object(P.A.urllib.request, 'build_opener') as opener, patch.object(self.s, 'run', survey):
            opener.return_value.open.side_effect = TimeoutError()
            self.check.inspect_host(self.s)
            self.assertTrue(self.s.grants['one'])
            self.assertEqual(4, len(self.s.rows))
            for row in self.s.rows:
                self.assertEqual('WAITING', row['verdict'], row)
                self.assertIn('grant check got no answer', row['reason'])
            self.s.rows.clear()
            self.s.checking = False
            self.s.check_grants('EXTERNAL', self.server, ['healthy'])
            self.assertEqual(['a credential file is unreadable (ArchiveUnavailable)'], self.s.grants['one'])
            self.assertEqual('CONFLICT', self.s.rows[-1]['state'])

    def test_mixed_answers_and_missing_route(self):
        self.s.checking = True
        self.s.entries().append(dict(name='beta', id='two', archive=self.rec))
        with patch.object(self.server, 'whoami_status', side_effect=[200, P.A.ArchiveUnavailable('offline')]):
            self.s.check_grants('EXTERNAL', self.server, [])
        self.assertEqual([], self.s.grants['one'])
        self.assertTrue(self.s.grants['two'])
        self.assertEqual('WAITING_OWNER', self.s.rows[-1]['state'])
        self.rec['alias'] = 'missing'
        self.s.search()
        self.assertEqual('CONFLICT', self.s.rows[-1]['state'])

    def test_search_scope(self):
        self.s.archive_state = 'EXTERNAL'
        self.s.locked = 'omit unrelated comparisons'
        self.s.entries().append(dict(name='beta', id='two'))
        with patch.object(self.s, 'run', side_effect=lambda: self.s.search() or dict(notes=[])):
            for state in ('PRESENT', 'OFF'):
                self.check.inspect_host(self.s)
                row = self.s.rows.pop()
                self.assertEqual(state, row['state'])
                self.assertIn('setup-managed', row['reason'])
                self.assertIn('Other routes were not checked', row['reason'])
                self.assertNotIn('off for', row['reason'])
                self.e.pop('archive', None)


class StoppedReasons(unittest.TestCase):
    phase1_run = SetupTableTests.phase1_run
    run_record = SetupTableTests.run_record

    def setUp(self):
        import host_detect
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.H = Path(tmp.name).resolve()
        self.K = self.H / 'kit'
        self.S = self.K / kit.STATE
        self.C = REPO
        self.display = host_detect.Text(self.H, self.K)

    def test_child_error_under_unicode_home(self):
        import bootstrap_host as host
        import host_detect
        home = self.H / 'Олена'
        display = host_detect.Text(home, home / 'kit')
        error = host.child_error({'reason': 'blocked ' + str(home / 'settings.json')})
        self.assertIn('~/settings.json', display(error))

    def test_child_cuts(self):
        import bootstrap_host as host
        marker = 'hidden' * 88
        for source in ('json', 'stderr', 'skills'):
            with self.subTest(source=source):
                proc = SimpleNamespace(returncode=1, stdout='', stderr='/vault/' + marker + '/last suffix')
                if source == 'json':
                    proc.stdout = json.dumps({'status': 'BLOCKED', 'reason': 'prefix /vault/' + marker + '/operator.cred.json'})
                with patch.object(subprocess, 'run', return_value=proc), self.assertRaises((host.StepError, ValueError)) as error:
                    if source == 'skills':
                        steps = host.bootstrap_steps
                        with patch.object(steps, 'plan_skills', return_value={'status': 'OK', 'shared': 'present', 'link': 'present'}), \
                                patch.object(steps, 'skill_inventory', return_value=(True, [])):
                            steps.apply_skills(kit, self.K, self.H, sys.executable)
                    else:
                        host.two_phase([], self.H)
                record = {'steps': {}}
                host.note_stop(record, 'skills', error.exception)
                shown = self.display(host.stopped_step(record)[1])
                self.assertIn('prefix' if source == 'json' else 'suffix', shown)
                self.assertNotIn('hidden', shown)

    def test_word_boundaries(self):
        import bootstrap_host as host
        tail = host.bootstrap_steps.diagnostic_tail
        self.assertEqual('word', tail('word', 4))
        self.assertEqual('word', tail('first word', 4))
        self.assertEqual('', tail('firstword', 4))
        with patch.object(host, 'run_child', return_value=(1, {'reason': 'prefix ' + 'z' * 510})):
            with self.assertRaises(host.StepError) as error:
                host.two_phase([], self.H)
        self.assertIn('prefix', str(error.exception))
        self.assertNotIn('zzz', str(error.exception))

    def test_interrupted_retry(self):
        import bootstrap_host as host
        self.phase1_run({'export': host.StepError('first reason')})
        save = host.save_run
        def interrupt(root, record):
            save(root, record)
            raise KeyboardInterrupt
        with patch.object(host, 'save_run', interrupt), self.assertRaises(KeyboardInterrupt):
            self.phase1_run({})
        record = self.run_record()
        step, reason = host.stopped_step(record)
        self.assertEqual('export', step)
        self.assertIn('its reason was not recorded', reason)
        self.assertIn('previous attempt', reason)
        self.assertIn('first reason', reason)
        prior = record['attempts'][-1]['stopped']
        for invalid in (None, {}, dict(prior, step='skills'), dict(prior, reason=[]), dict(prior, time=None)):
            record['attempts'][-1]['stopped'] = invalid
            self.assertNotIn('previous attempt', host.stopped_step(record)[1])
        record['attempts'][-1]['stopped'] = prior
        record['stopped'] = {'after': 'stale'}
        self.assertNotIn('first reason', host.stopped_step(record)[1])
        record['steps'][step] = 'APPLYING'
        record.pop('stopped')
        self.assertNotIn('first reason', host.stopped_step(record)[1])


class PortCheck(unittest.TestCase):
    """host_detect.port_problem against real sockets of this machine."""

    def problem(self, port):
        import host_detect
        return host_detect.port_problem(port)

    def test_listeners(self):
        for family, address in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET, '0.0.0.0'), (socket.AF_INET6, '::1'), (socket.AF_INET6, '::')):
            for reuse in (0, 1):
                for only in (0, 1) if address == '::' else (None,):
                    with self.subTest(address=address, reuse=reuse, only=only), socket.socket(family, socket.SOCK_STREAM) as s:
                        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, reuse)
                        if only is not None:
                            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, only)
                        s.bind((address, 0)); s.listen()
                        self.assertIn('is in use', str(self.problem(s.getsockname()[1])))

    def test_wildcards_only_on_macos(self):
        """On Linux they would also meet a listener on another address of the machine, beside which 127.0.0.1 is free."""
        import host_detect
        real, tried = socket.socket.bind, []
        def bind(s, address):
            tried.append(address[0]); return real(s, address)
        for platform, expected in (('linux', {'127.0.0.1', '::1'}), ('darwin', {'127.0.0.1', '::1', '0.0.0.0', '::'})):
            port = free_port(); tried.clear()
            with patch.object(host_detect.sys, 'platform', platform), patch.object(
                    host_detect.socket, 'socket', type('Socket', (socket.socket,), {'bind': bind})):
                self.assertIsNone(host_detect.port_problem(port))
            self.assertEqual(expected, set(tried))

    def test_free_port_and_closed_connections(self):
        self.assertIsNone(self.problem(free_port()))
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(('127.0.0.1', 0)); s.listen(); port = s.getsockname()[1]
            client = socket.create_connection(('127.0.0.1', port)); server, _ = s.accept()
            server.close(); self.assertEqual(client.recv(1), b''); client.close()  # the server closes first and keeps TIME_WAIT
        with socket.socket() as plain, self.assertRaises(OSError):  # the state is there: a bind without the option fails
            plain.bind(('127.0.0.1', port))
        self.assertIsNone(self.problem(port))


if __name__ == '__main__':
    unittest.main()
