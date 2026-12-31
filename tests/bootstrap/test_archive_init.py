"""tools/archive_init.py: a new, empty conversation archive (T52 phase 2, S5a), against a fake docker command.

The real Docker is never called: the driver's PATH holds only the fake (tests/bootstrap/docker_fake.py). What a real engine
does with these calls is not proven here.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[2]
FAKE = Path(__file__).resolve().parent / 'docker_fake.py'
sys.path.insert(0, str(REPO / 'tests'))
from storage_source import SERVER, storage_package
sys.path.insert(0, str(REPO / 'tools'))
import archive_init as archive
OCI = SERVER / 'deploy/oci'
P = 'ai-factory-storage'
VOLUMES = {P + '-' + v for v in ('state', 'pgdata', 'mongodata', 'postgres-setup', 'mongo-setup', 'server-config')}
CONTAINERS = {P + '-' + s for s in ('postgres', 'mongo', 'factory')}
FILES = {'archive-init.json', 'lock', 'compose.json', 'operator.json', 'server-image.tar', 'buildx', 'capture', 'search', 'logs'}
READS = {'info', 'version', 'context', 'ps'}
DESTRUCTIVE = ('rm', 'volume rm', 'network rm')

# Does what setup will do: probe, run the named action, probe again. `kill` ends the process, without any cleanup, before
# or after one of its writes.
DRIVER = """
import json, os, pathlib, sys
o = json.loads(sys.argv[1])
sys.path.insert(0, o['tools'])
import urllib.request  # before the platform is replaced: on macOS it needs a module that Linux does not have
if o['platform']: sys.platform = o['platform']
import archive_init as m
m.detect.EXTRA_BIN, m.detect.DOCKER_TIMEOUT, m.WAIT, m.POLL = (), 20, o['start'], .02
m.host.on_drive = lambda places: []
count = 0
def step(name):
    global count
    count += 1
    if o['trace']: open(o['trace'], 'a').write(name + '\\n')
    if count == o['kill']: os._exit(137)
def around(owner, attribute, name):
    real = getattr(owner, attribute)
    def call(*a, **k):
        label = name(*a)
        if label is None: return real(*a, **k)
        step('before ' + label)
        out = real(*a, **k)
        step('after ' + label)
        return out
    setattr(owner, attribute, call)
def write(engine, *args):
    args = [str(x) for x in args]
    if args[0] in ('info', 'version', 'context', 'ps', 'image') or args[1:2] in (['ls'], ['version']) or args[-1] == '-': return None
    return ' '.join(args[:2] if args[0] in ('volume', 'network', 'buildx') else args[:1])
if o['full']:
    import errno
    replace = os.replace
    def no_space(a, b):
        if pathlib.Path(b).name == o['full']: raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(b))
        replace(a, b)
    os.replace = no_space
around(m.Engine, 'run', write)
around(m.kit, 'atomic', lambda path, data: 'write ' + pathlib.Path(path).name)
around(os, 'replace', lambda a, b: 'replace ' + pathlib.Path(b).name)
around(os, 'unlink', lambda path: 'unlink ' + (pathlib.Path(path).name if '.kit-' not in str(path) else 'stray'))
around(os, 'mkdir', lambda path, *a: 'mkdir ' + pathlib.Path(path).name)
out = {'probes': [], 'results': [], 'error': None}
home, kit, package = map(pathlib.Path, (o['home'], o['kit'], o['package']))
def look():
    out['probes'].append(m.probe(home, kit, o['evidence'], o['context'], o['new'], o['port']))
    return out['probes'][-1]
try:
    if o['do'] == 'probe': look()
    elif o['do'] == 'configure': out['results'].append(m.configure_arguments(home, kit, '/python'))
    elif o['do'] in ('finish', 'start'):
        target = o['target']
        if target is None:  # the approval of the record that is there now, also where probe would not offer the action
            try: target = m.approval(json.loads((home / m.FOLDER / m.RECORD).read_text()))
            except (ValueError, TypeError, KeyError): target = {}
        out['results'].append(m.finish(home, kit, package, target) if o['do'] == 'finish' else m.start(home, kit, target))
    elif o['do'] == 'create': out['results'].append(m.create(home, kit, package, o['target']))
    else:
        for _ in range(3):
            p = look()
            if not p or not p['do']: break
            out['results'].append(m.create(home, kit, package, p['target']) if p['do'] == 'create' else
                                  m.finish(home, kit, package, p['target']) if p['do'] == 'finish' else m.start(home, kit, p['target']))
except m.Blocked as exc:
    out['error'] = str(exc)
print(json.dumps(out))
"""

PORTS, PORT_LOCK = set(), threading.Lock()


def free_port():
    with PORT_LOCK:
        while True:
            with socket.socket() as s:
                s.bind(('127.0.0.1', 0))
                port = s.getsockname()[1]
            if port not in PORTS:
                PORTS.add(port)
                return port


class World:
    """One home, kit, release and fake engine."""

    def __init__(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.home, self.kit, self.fake, self.package = (self.base / n for n in ('home', 'kit', 'fake', 'package'))
        for d in (self.home, self.kit / '.ai-factory-state', self.fake, self.package / OCI, self.base / 'bin'):
            d.mkdir(parents=True)
        for name in ('manifest.json', 'Dockerfile'):
            shutil.copy2(storage_package() / OCI / name, self.package / OCI / name)
        (self.package / 'release-manifest.json').write_text('{"version":"0.9.0"}')
        self.install(self.base / 'bin/docker')

    def install(self, docker):
        """The fake command with one engine that holds nothing."""
        docker.write_text('#!/bin/sh\nexec "%s" -ISB "%s" "%s" "$@"\n' % (sys.executable, FAKE, self.fake)); docker.chmod(0o755)
        self.folder, self.port = self.home / '.ai-factory-archive', free_port()
        self.write({'engines': {}, 'contexts': {}, 'no_plugin': [], 'fail': [], 'pull_arch': None, 'sick': {}, 'deaf': False})
        self.context('default')

    def close(self):
        for engine in self.read()['engines'].values():
            for c in engine['containers'].values():
                self.end(c)
        shutil.rmtree(self.base, True)

    @staticmethod
    def end(container):
        if container.get('pid'):
            try:
                os.killpg(container.pop('pid'), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def read(self):
        return json.loads((self.fake / 'state.json').read_text())

    def write(self, state):
        (self.fake / 'state.json').write_text(json.dumps(state))

    def edit(self, change):
        state = self.read(); change(state); self.write(state)

    def context(self, name, engine='engine-1', endpoint='unix:///run/docker.sock', info=('Docker Desktop', 'aarch64', '29.0.0')):
        def change(s):
            s['contexts'][name] = [endpoint, engine]
            if engine:
                s['engines'].setdefault(engine, {'info': [info[0], info[1], engine, info[2]], 'containers': {}, 'volumes': {},
                                                 'networks': {}, 'images': {}})
        self.edit(change)

    @property
    def engine(self):
        return self.read()['engines']['engine-1']

    def edit_engine(self, change):
        self.edit(lambda s: change(s['engines']['engine-1']))

    def down(self):
        """The containers are gone, as after `docker compose down`; the port is free again."""
        def change(e):
            for c in e['containers'].values():
                self.end(c)
            e['containers'], e['networks'] = {}, {}
        self.edit_engine(change)
        for _ in range(500):
            with socket.socket() as s:
                if s.connect_ex(('127.0.0.1', self.port)):
                    return

    def run(self, do='loop', kill=0, evidence=(), context=None, new=False, start=20, platform=None, env=None, target=None, trace=None, full=None):
        options = {'tools': str(REPO / 'tools'), 'home': str(self.home), 'kit': str(self.kit), 'package': str(self.package), 'do': do, 'kill': kill,
                   'evidence': list(evidence), 'context': context, 'new': new, 'port': self.port, 'start': start, 'platform': platform,
                   'target': target, 'full': full, 'trace': str(trace) if trace else None}
        r = subprocess.run([sys.executable, '-B', '-c', DRIVER, json.dumps(options)], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           env={'PATH': '%s:/usr/bin:/bin' % (self.base / 'bin'), 'HOME': str(self.home), **(env or {})}, timeout=300)
        if kill and r.returncode == 137:
            return None
        if r.returncode or r.stderr:
            raise AssertionError('driver exit %d: %s' % (r.returncode, r.stderr[-3000:]))
        self.printed = r.stdout
        return json.loads(r.stdout)

    def calls(self, start=0):
        """[(command words, whole argv without the context)]"""
        path, out = self.fake / 'calls', []
        for line in path.read_text().splitlines()[start:] if path.exists() else []:
            argv = json.loads(line)['argv']
            argv = argv[2:] if argv[0] == '--context' else argv
            out.append((' '.join(argv[:2] if argv[0] in ('volume', 'network', 'image', 'buildx', 'compose', 'container') and argv[1][0] != '-' else argv[:1]), argv))
        return out

    def writes(self, start=0):
        return [c for c, argv in self.calls(start) if c not in READS and not c.endswith((' ls', ' version', ' inspect'))]

    def record(self):
        return json.loads((self.folder / 'archive-init.json').read_text())

    def secrets(self):
        """The five values, from the volumes. Never put them into a message."""
        v = self.engine['volumes']
        text = lambda volume, name: v[P + '-' + volume]['files'][name]['text']
        return [json.loads(text('server-config', 'operator.json'))['secret'], text('postgres-setup', 'superuser.pw'),
                text('postgres-setup', 'app.pw'), text('mongo-setup', 'root.pw'), text('mongo-setup', 'app.pw')]

    def problems(self):
        """What differs from exactly one finished archive."""
        e, out = self.engine, []
        if not (self.folder / 'archive-init.json').exists():
            return ['no record']
        record = self.record()
        for kind, wanted in (('containers', CONTAINERS), ('volumes', VOLUMES), ('networks', {P + '-db', P + '-front'})):
            if set(e[kind]) != wanted:
                out.append('%s: %s' % (kind, sorted(set(e[kind]) ^ wanted)))
            out += ['label of ' + n for n, x in e[kind].items() if x['labels'].get('ai-factory.archive') != record['run']]
        if record['state'] != 'HEALTHY':
            out.append(record['state'])
        if set(os.listdir(self.folder)) != FILES:
            out.append('files: %s' % sorted(set(os.listdir(self.folder)) ^ FILES))
        if json.loads((self.folder / 'operator.json').read_text())['secret'] != self.secrets()[0]:
            out.append('operator secret differs')
        if (self.fake / 'unknown').exists():
            out.append((self.fake / 'unknown').read_text())
        return out


class Case(unittest.TestCase):
    def world(self):
        w = World(); self.addCleanup(w.close)
        return w

    def created(self):
        w = self.world(); out = w.run()
        self.assertEqual((out['error'], w.problems()), (None, []))
        return w

    def unfinished(self, change=None):
        """An archive that was initialised, but whose server does not answer; the run ended with STARTED."""
        w = self.world(); w.edit(lambda s: s.update(deaf=True))
        out = w.run(start=0)
        self.assertIn('does not reach it from here', out['error'])
        self.assertEqual(w.record()['state'], 'STARTED')
        w.edit(lambda s: s.update(deaf=False))
        if change:
            w.edit_engine(change)
        return w

    def untouched(self, w, action, text):
        """The action refuses with this text and deletes nothing at all."""
        before, start = w.engine, len(w.calls())
        files = {n: (w.folder / n).read_bytes() for n in ('archive-init.json', 'operator.json', 'compose.json') if (w.folder / n).exists()}
        out = w.run(action)
        self.assertIn(text, out['error'])
        after = w.engine
        self.assertEqual({k: set(before[k]) for k in ('containers', 'volumes', 'networks')}, {k: set(after[k]) for k in ('containers', 'volumes', 'networks')})
        self.assertTrue(before['volumes'] == after['volumes'])
        self.assertEqual([c for c in w.writes(start) if c in DESTRUCTIVE and c != 'rm'], [])
        self.assertTrue(all((w.folder / n).read_bytes() == raw for n, raw in files.items()))
        self.assertFalse((w.fake / 'unknown').exists())


class Create(Case):
    def test_two_runs(self):
        w = self.world()
        first = w.run('probe')
        self.assertFalse(w.folder.exists())  # the preview writes nothing
        self.assertEqual(w.writes(), [])
        self.assertEqual((first['probes'][0]['state'], first['probes'][0]['do'], first['probes'][0]['target']), ('MISSING', 'create', {
            'context': 'default', 'endpoint': 'unix:///run/docker.sock', 'engine_id': 'engine-1', 'arch': 'arm64', 'port': w.port}))
        out = w.run()
        self.assertEqual([p['state'] for p in out['probes']], ['MISSING', 'PRESENT'])
        self.assertEqual(w.problems(), [])
        self.assertEqual(w.writes(), ['pull', 'pull', 'buildx build', 'save'] + ['volume create'] * 6 + ['create', 'cp', 'rm'] * 3 + ['run', 'compose'])
        self.assertIn('run bootstrap_host.py backup to save the archive; no automatic backup is scheduled', out['results'][0]['notes'])
        self.assertEqual([oct((w.folder / n).stat().st_mode & 0o777) for n in sorted(FILES)],
                         ['0o700' if n in ('buildx', 'capture', 'search', 'logs') else '0o600' for n in sorted(FILES)])
        self.assertEqual(w.folder.stat().st_mode & 0o777, 0o700)
        record, pinned = w.record(), json.loads((storage_package() / OCI / 'manifest.json').read_text())['runtime_images']
        self.assertEqual(record['images']['postgres'], 'postgres@' + pinned['postgres']['linux_arm64_digest'])
        self.assertEqual(record['images']['mongo'], 'mongo@' + pinned['mongo']['linux_arm64_digest'])
        self.assertEqual(record['release'], hashlib.sha256((w.package / 'release-manifest.json').read_bytes()).hexdigest())
        start = len(w.calls())
        again = w.run()
        self.assertEqual(([p['state'] for p in again['probes']], again['results'], w.writes(start)), (['PRESENT'], [], []))

    def test_configure_arguments(self):
        w = self.created()
        for platform, worker in (('linux', 'none'), ('darwin', 'launchd')):
            (argv,) = w.run('configure', platform=platform)['results']
            given = dict(zip(argv[2:], argv[3:]))
            self.assertEqual((argv[:2], given['--endpoint'], given['--operator-secret-file'], given['--worker']),
                             (['project', 'archive'], 'http://127.0.0.1:%d' % w.port, str(w.folder / 'operator.json'), worker))
            self.assertIn('--apply', argv)

    def test_a_volume_of_our_name(self):
        """`docker volume create` returns 0 for a volume that exists; it is found before, and also when it appears later."""
        w = self.world()
        w.edit_engine(lambda e: e['volumes'].update({P + '-pgdata': {'labels': {}, 'files': {'PG_VERSION': {'text': '17'}}}}))
        target = {'context': 'default', 'endpoint': 'unix:///run/docker.sock', 'engine_id': 'engine-1', 'arch': 'arm64', 'port': w.port}
        out = w.run('create', target=target)
        self.assertIn('volume %s-pgdata exists in context default and was not created by this run' % P, out['error'])
        self.assertNotIn('rename', out['error'])
        self.assertEqual(w.writes(), [])
        self.assertFalse((w.folder / 'archive-init.json').exists())
        for kind in ('containers', 'networks'):
            w = self.world()
            name = P + ('-factory' if kind == 'containers' else '-db')
            w.edit_engine(lambda e: e[kind].update({name: {'id': 'f' * 64, 'labels': {}, 'image': 'x', 'state': 'exited', 'status': '', 'mounts': [], 'networks': []}}))
            error = w.run('create', target={**target, 'port': w.port})['error']
            self.assertIn('%s %s exists' % (kind[:-1], name), error)
            self.assertEqual('or rename it' in error, kind == 'containers')
            self.assertEqual(w.writes(), [])
        # The name check is passed here; only the look at the label after `volume create` can find this one.
        w = self.world()
        script = (w.base / 'bin/docker').read_text()
        plant = ('case "$*" in *"volume create"*pgdata) [ -e "{0}/planted" ] || {{ : > "{0}/planted"; "{1}" -ISB -c \'import json,sys; p=sys.argv[1]; '
                 's=json.load(open(p)); s["engines"]["engine-1"]["volumes"]["{2}-pgdata"]={{"labels":{{}},"files":{{}}}}; json.dump(s,open(p,"w"))\' '
                 '"{0}/state.json"; }};; esac\n').format(w.fake, sys.executable, P)
        (w.base / 'bin/docker').write_text(script.replace('\nexec', '\n' + plant + 'exec'))
        out = w.run('create', target={**target, 'port': w.port})
        self.assertIn('volume %s-pgdata exists' % P, out['error'])
        self.assertEqual(w.writes()[-2:], ['volume create'] * 2)
        self.assertEqual(w.engine['volumes'][P + '-pgdata'], {'labels': {}, 'files': {}})

    def stranger(self, service='postgres'):
        """A container that another program made in a Compose project of our name; Compose would replace it."""
        return {'id': 'f' * 64, 'image': 'db', 'state': 'running', 'status': 'Up', 'mounts': [], 'networks': [],
                'labels': {'com.docker.compose.project': P, 'com.docker.compose.service': service}}

    def test_a_foreign_compose_project(self):
        w = self.world(); target = w.run('probe')['probes'][0]['target']
        w.edit_engine(lambda e: e['containers'].update({'somebody-db': self.stranger()}))
        self.assertEqual([(p['state'], p['do']) for p in w.run('probe')['probes']], [('CONFLICT', None)])
        error = w.run('create', target=target)['error']
        self.assertIn('container somebody-db exists', error)
        self.assertNotIn('rename', error)  # Compose would find it under any name
        self.assertEqual((w.writes(), w.engine['containers']), ([], {'somebody-db': self.stranger()}))
        w.edit_engine(lambda e: e.update(containers={P + '-mongo': self.stranger('mongo')}))
        self.assertNotIn('rename', w.run('create', target=target)['error'])
        w.edit_engine(lambda e: e.update(containers={}, networks={'net': {'id': 'e' * 64, 'labels': {'com.docker.compose.project': P}}}))
        self.assertIn('network net exists', w.run('create', target=target)['error'])
        self.assertEqual(w.writes(), [])

    def test_a_foreign_container_that_appears_during_compose_up(self):
        driver = DRIVER.replace('count = 0', 'm.answer = lambda *args: None\ncount = 0')
        with patch.object(sys.modules[__name__], 'DRIVER', driver):
            w = self.world()
            target = w.run('probe')['probes'][0]['target']
            w.edit(lambda s: s.update(deaf=True, at_up={'somebody-db': self.stranger()}))
            error = w.run('create', target=target)['error']
            self.assertEqual(w.engine['containers'].get('somebody-db'), self.stranger())
            self.assertIn('container somebody-db exists', error)
            self.assertEqual(w.record()['state'], 'STARTED')

    def test_failed_restart_names_foreign_container_without_suggesting_down(self):
        w = self.created()
        w.edit_engine(lambda e: e['containers'].pop(P + '-postgres'))
        w.edit(lambda s: s.update(at_up={'somebody-db': self.stranger()}, sick={'mongo': ['running', 'Up 1 second (unhealthy)']}))
        error = w.run('start', start=0)['error']
        self.assertEqual(w.engine['containers'].get('somebody-db'), self.stranger())
        self.assertIn('container somebody-db exists', error)
        self.assertNotIn('down', error)

    def test_a_foreign_container_that_appears_before_compose_up(self):
        w = self.world(); target = w.run('probe')['probes'][0]['target']
        (w.fake / 'stranger').write_text(json.dumps(self.stranger()))
        code = ('import json,sys; d=sys.argv[1]; s=json.load(open(d+"/state.json")); s["engines"]["engine-1"]["containers"]["somebody-db"]='
                'json.load(open(d+"/stranger")); json.dump(s,open(d+"/state.json","w"))')
        docker = w.base / 'bin/docker'
        docker.write_text(docker.read_text().replace('\nexec', '\ncase "$*" in *" -init") "%s" -ISB -c \'%s\' "%s";; esac\nexec' % (
            sys.executable, code, w.fake)))
        self.assertIn('container somebody-db exists', w.run('create', target=target)['error'])
        self.assertEqual(w.engine['containers'], {'somebody-db': self.stranger()})
        self.assertNotIn('compose', w.writes())
        start = len(w.calls())  # `finish` changes nothing either while it is there
        self.assertIn('container somebody-db exists', w.run('finish')['error'])
        self.assertEqual(w.writes(start), [])
        w = self.created(); w.down()
        w.edit_engine(lambda e: e['containers'].update({'somebody-db': self.stranger()}))
        self.assertIn('container somebody-db exists', w.run('start')['error'])
        self.assertEqual(w.engine['containers'], {'somebody-db': self.stranger()})

    def test_two_at_once(self):
        w = self.world(); target = w.run('probe')['probes'][0]['target']
        docker, inside, hold = w.base / 'bin/docker', w.base / 'inside', w.base / 'hold'
        hold.touch()
        docker.write_text(docker.read_text().replace('\nexec', '\ncase "$*" in *" pull "*) if [ ! -e "{0}" ]; then : > "{0}"; '
                                                     'while [ -e "{1}" ]; do sleep .05; done; fi;; esac\nexec'.format(inside, hold)))
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(w.run, 'create', target=target)
            try:
                for _ in range(2000):
                    if inside.exists():
                        break
                    time.sleep(.01)
                self.assertTrue(inside.exists())
                second = w.run('create', target=target)
            finally:
                hold.unlink()
            self.assertIn('another setup is working on the archive', str(second['error']))
            self.assertEqual((first.result()['error'], w.problems()), (None, []))

    def test_the_folder_appears_during_the_start(self):
        """Another setup makes the folder, and locks it, between the look and the mkdir of this one."""
        code = ("import fcntl, os, pathlib, sys; sys.path.insert(0, sys.argv[1]); import archive_init as m\n"
                "m.host.on_drive = lambda places: []\n"
                "real, home = os.mkdir, pathlib.Path(sys.argv[2])\n"
                "def mkdir(path, mode):\n"
                " real(path, mode); global other; other = os.open(path / 'lock', os.O_CREAT | os.O_RDWR, 0o600)\n"
                " fcntl.flock(other, fcntl.LOCK_EX); real(path, mode)\n"
                "os.mkdir = mkdir\n"
                "try:\n with m.locked(home): print('entered')\n"
                "except m.Blocked as e: print(e)\n")
        w = self.world()
        r = subprocess.run([sys.executable, '-B', '-c', code, str(REPO / 'tools'), str(w.home)], capture_output=True, text=True)
        self.assertEqual((r.stdout, r.stderr), ('another setup is working on the archive\n', ''))

    def test_errors_of_the_disk(self):
        for do in ('create', 'finish', 'start'):
            with self.subTest(do):
                w = self.world() if do == 'create' else self.created()
                target = {'context': 'default', 'endpoint': 'unix:///run/docker.sock', 'engine_id': 'engine-1', 'arch': 'arm64', 'port': w.port}
                if do == 'finish':
                    w.down(); (w.folder / 'archive-init.json').write_text(json.dumps({**w.record(), 'state': 'STARTED'}))
                    (w.folder / 'archive-init.json').chmod(0o600)
                if do == 'start':
                    (w.folder / 'lock').chmod(0)
                    self.assertIn('a file operation failed (lock): Permission denied', w.run(do)['error'])
                    continue
                self.assertRegex(w.run(do, target=target if do == 'create' else None, full='server-image.tar')['error'],
                                 r'a file operation failed \(server-image.tar\): No space left on device')

    def test_secrets_stay_in_the_streams(self):
        w = self.created(); values = w.secrets()
        for line in (w.fake / 'calls').read_text().splitlines():
            call = json.loads(line)
            if 'buildx' in call['argv'] and 'build' in call['argv']:
                self.assertEqual(call['env']['BUILDX_CONFIG'], str(w.folder / 'buildx'))
        self.assertEqual((len(set(values)), min(map(len, values)) >= 43), (5, True))
        calls = (w.fake / 'calls').read_text()
        places = {'calls and environment': calls, 'output': w.printed}
        for path in w.folder.rglob('*'):
            if path.is_file() and path.name != 'operator.json':
                places[path.name] = path.read_bytes().decode('utf-8', 'replace')
        self.assertIn('compose.json', places)
        self.assertEqual([n for n, text in places.items() if any(v in text for v in values)], [])
        operator = (w.folder / 'operator.json').read_text()
        self.assertEqual([v in operator for v in values], [True, False, False, False, False])
        config = w.engine['volumes'][P + '-server-config']['files']['config.json']['text']
        self.assertEqual([v in config for v in values], [False, False, True, False, True])
        streams = [json.loads(line)['stdin'] > 0 for line in calls.splitlines()]
        self.assertEqual(sum(streams), 3)  # every other command had an empty standard input

    def test_files_in_the_volumes(self):
        w = self.created()
        found = {v[len(P) + 1:]: {n: (f['owner'], oct(f['mode'])) for n, f in x['files'].items() if 'owner' in f} for v, x in w.engine['volumes'].items()}
        self.assertEqual({v: f for v, f in found.items() if f}, {
            'server-config': {'config.json': ([0, 0], '0o400'), 'operator.json': ([0, 0], '0o400')},
            'postgres-setup': {'superuser.pw': ([999, 999], '0o400'), 'app.pw': ([999, 999], '0o400'), '10-role.sh': ([999, 999], '0o444')},
            'mongo-setup': {'root.pw': ([999, 999], '0o400'), 'app.pw': ([999, 999], '0o400'), '10-user.js': ([999, 999], '0o444')}})
        script = w.engine['volumes'][P + '-postgres-setup']['files']['10-role.sh']['text']
        self.assertLess(script.index('log_min_error_statement = panic'), script.index('CREATE ROLE'))
        self.assertIn('\\set password `cat /docker-entrypoint-initdb.d/app.pw`', script)
        self.assertEqual(subprocess.run(['/bin/sh', '-n'], input=script.encode()).returncode, 0)

    def test_compose_file(self):
        w = self.created(); model = json.loads((w.folder / 'compose.json').read_text())
        self.assertEqual(model['volumes'], {v[len(P) + 1:]: {'external': True, 'name': v} for v in VOLUMES})
        services = model['services']
        self.assertEqual({n: s.get('ports') for n, s in services.items()}, {'postgres': None, 'mongo': None, 'factory': ['127.0.0.1:%d:8777' % w.port]})
        self.assertEqual({n: s['networks'] for n, s in services.items()}, {'postgres': ['db'], 'mongo': ['db'], 'factory': ['db', 'front']})
        self.assertEqual((model['networks']['db']['internal'], 'internal' in model['networks']['front']), (True, False))
        self.assertEqual({k for s in services.values() for k in s.get('environment', {})}, {
            'POSTGRES_USER', 'POSTGRES_PASSWORD_FILE', 'MONGO_INITDB_ROOT_USERNAME', 'MONGO_INITDB_ROOT_PASSWORD_FILE'})
        self.assertEqual((services['factory']['read_only'], services['factory']['cap_drop'], services['factory']['pull_policy']), (True, ['ALL'], 'never'))
        self.assertEqual({s['restart'] for s in services.values()}, {'unless-stopped'})
        self.assertIn('postgres', services['postgres']['healthcheck']['test'][3])
        # The check may write nothing: mongosh logs every call, and full log space made a working database unhealthy.
        self.assertEqual(services['mongo']['healthcheck']['test'], ['CMD', 'bash', '-c', 'exec 3<>/dev/tcp/mongo/27017'])
        self.assertEqual([t.split(':')[0] for t in services['mongo']['tmpfs']], ['/data/configdb', '/data/db/.mongodb'])  # the first start
        for db in ('postgres', 'mongo'):
            check = services[db]['healthcheck']
            self.assertEqual((check['interval'], check['start_interval'], check['start_period']), ('30s', '3s', '150s'))
        used = {v.split(':')[0] for s in services.values() for v in s['volumes']}
        self.assertEqual(used, set(model['volumes']))  # no bind mount and no unnamed volume

    def test_wrong_architecture_after_the_pull(self):
        w = self.world(); w.edit(lambda s: s.update(pull_arch='amd64'))
        out = w.run()
        self.assertRegex(out['error'], r'the image postgres@sha256:1028ec\w+ is for amd64, not for this engine')
        self.assertFalse((w.folder / 'archive-init.json').exists())
        self.assertEqual(w.writes(), ['pull'])

    def test_amd64(self):
        w = self.world(); w.context('default', 'engine-2', info=('Docker Desktop', 'x86_64', '29.0.0'))
        self.assertIsNone(w.run()['error'])
        self.assertEqual((w.record()['arch'], w.record()['images']['postgres'][:22]), ('amd64', 'postgres@sha256:5fdd7e'))

    def test_a_database_that_does_not_start(self):
        w = self.world(); w.edit(lambda s: s.update(sick={'mongo': ['exited', 'Exited (62) 1 second ago']}))
        out = w.run()
        self.assertIn('mongo is exited (exit 62); its log: docker --context default logs %s-mongo' % P, out['error'])
        w.edit(lambda s: s.update(sick={}))
        out = w.run()
        self.assertEqual(([p['state'] for p in out['probes']], w.problems()), (['PARTIAL', 'PRESENT'], []))

    def test_a_failing_command_is_continued(self):
        for command in ('pull', 'buildx build', 'save', 'volume create', 'create --name', 'cp -', '-init', 'compose -p'):
            with self.subTest(command):
                w = self.world(); w.edit(lambda s: s.update(fail=[command]))
                self.assertIsNotNone(w.run()['error'])
                w.edit(lambda s: s.update(fail=[]))
                self.assertIsNone(w.run()['error'])
                self.assertEqual(w.problems(), [])


class Health(Case):
    def test_failed_compose_with_answer(self):
        driver = DRIVER.replace('count = 0', 'm.port_problem = lambda port: None\nm.answer = lambda folder, port: None\ncount = 0')
        module = sys.modules[__name__]
        with patch.object(module, 'DRIVER', driver), patch.object(module, 'free_port', return_value=18900):
            w = self.world()
            w.edit(lambda s: s.update(deaf=True, fail=['compose -p']))
            error = w.run()['error']
        self.assertIn('docker compose up failed', error)
        self.assertIn('another server', error)

    def test_answers_that_are_not_good(self):
        for body, text in (({'mode': 'file-only'}, 'reports mode file-only'), ({'registry_blocked': True}, 'registry blocked'),
                           ({'capture_enabled': False}, 'capture off'), ({'mongo_up': False}, 'mongo is down'),
                           ({'mode': None, 'mongo_up': None}, 'does not reach it from here'), ({'ingestion': None}, 'does not reach it from here')):
            with self.subTest(body):
                w = self.world(); (w.fake / 'health.json').write_text(json.dumps(body))
                out = w.run(start=0)
                self.assertIn(text, out['error'])
                self.assertEqual(w.record()['state'], 'STARTED')

    def test_another_archive_on_the_port(self):
        """A finished archive whose port leads to a server with another operator secret is not PRESENT."""
        w = self.created()
        def change(e):
            files = e['volumes'][P + '-server-config']['files']
            files['operator.json']['text'] = json.dumps({'id': 'operator', 'secret': 'another'})
        w.edit_engine(change)
        (probe,) = w.run('probe')['probes']
        self.assertEqual((probe['state'], probe['do']), ('CONFLICT', None))
        self.assertIn('does not accept the operator secret', probe['reason'])


class Finish(Case):
    def test_finish_reuses_the_port_of_its_running_factory(self):
        w = self.world()
        health = w.fake / 'health.json'
        health.write_text('{"registry_blocked": true}')
        self.assertIn('registry blocked', w.run(start=0)['error'])
        self.assertEqual('STARTED', w.record()['state'])
        driver = DRIVER.replace('count = 0', '''original = m.answer
def first_answer(folder, port):
    problem = original(folder, port)
    pathlib.Path(%r).unlink(missing_ok=True)
    return problem
m.answer = first_answer
count = 0''' % str(health))
        with patch.object(sys.modules[__name__], 'DRIVER', driver):
            self.assertIsNone(w.run('finish')['error'])
        self.assertEqual('HEALTHY', w.record()['state'])

    def test_busy_port_preserves_unfinished_archive(self):
        w = self.unfinished()
        record = w.record()
        target = {key: record[key] for key in ('run', 'context', 'engine_id')}
        driver = DRIVER.replace('count = 0', "m.detect.port_problem = lambda port: 'is in use'\ncount = 0")
        with patch.object(sys.modules[__name__], 'DRIVER', driver):
            other = w.port - 1 if w.port == 65535 else w.port + 1
            for port, state in ((other, 'running'), (w.port, 'exited')):
                with self.subTest(port=port):
                    w.edit_engine(lambda e: e['containers'][P + '-factory'].update(state=state))
                    before = w.engine, {p: p.read_bytes() for p in w.folder.iterdir() if p.is_file()}
                    out = w.run('finish', target={**target, 'recorded_port': w.port, 'port': port}, start=0)
                    self.assertIn('port %d is in use: free it' % port, out['error'])
                    self.assertEqual(before, (w.engine, {p: p.read_bytes() for p in w.folder.iterdir() if p.is_file()}))

    def matrix(self, prepare, steps):
        def one(number):
            w = World()
            try:
                prepare(w)
                if w.run(kill=number) is not None:
                    return number, ['was not killed']
                out = w.run()
                probe = out['probes'][0]
                return number, w.problems() + ([out['error']] if out['error'] else []) + (
                    [] if probe['do'] or probe['state'] == 'PRESENT' else [probe['reason']])
            except Exception as exc:
                return number, [repr(exc)[-600:]]
            finally:
                w.close()
        # Nothing is written between the end of one step and the start of the next, so one of the two is enough.
        points = [n for n, s in enumerate(steps, 1) if n == 1 or s.startswith(('before replace', 'after')) and not s.startswith('after write')]
        with ThreadPoolExecutor(8) as pool:
            bad = [(n, steps[n - 1], problems) for n, problems in pool.map(one, points) if problems]
        self.assertEqual(bad, [])

    def steps(self, prepare):
        w = self.world(); prepare(w); trace = w.base / 'trace'
        w.run(trace=trace)
        self.assertEqual(w.problems(), [])
        return trace.read_text().splitlines()

    def test_killed_at_every_write_of_create(self):
        steps = self.steps(lambda w: None)
        self.assertGreater(len(steps), 60)
        self.assertEqual(steps[-2:], ['after replace archive-init.json', 'after write archive-init.json'])
        self.matrix(lambda w: None, steps)

    def test_killed_at_every_write_of_discard(self):
        def prepare(w):
            w.edit(lambda s: s.update(deaf=True)); w.run(start=0); w.edit(lambda s: s.update(deaf=False))
        steps = self.steps(prepare)
        steps = steps[:steps.index('after unlink archive-init.json') + 1]
        self.assertGreater(len([s for s in steps if s == 'after volume rm']), 5)
        self.matrix(prepare, steps)

    def test_killed_when_healthy(self):
        w = self.world()
        steps = self.steps(lambda w: None)
        write = len(steps) - steps[::-1].index('before write archive-init.json')  # the write of HEALTHY
        self.assertIn('after compose', steps[write - 5:write - 1])
        w.run(kill=write)
        self.assertEqual(w.record()['state'], 'STARTED')
        run, start = w.record()['run'], len(w.calls())
        out = w.run()
        self.assertEqual((out['error'], w.problems(), w.record()['run'] == run, w.writes(start)), (None, [], True, []))

    def test_discard_refused(self):
        meta = lambda text: lambda e: e['volumes'][P + '-state']['files']['control.meta'].update(text=text)
        self.untouched(self.unfinished(meta('{"initialized":true,"high_water":1}')), 'finish', 'already holds projects or grants')
        for text in ('{"initialized":true}', '{"high_water":"0"}', '{"high_water":false}', 'x'):
            self.untouched(self.unfinished(meta(text)), 'finish', 'cannot be read')
        w = self.unfinished(); w.edit(lambda s: s.update(fail=['control.meta -']))
        self.untouched(w, 'finish', 'cannot be read')
        self.untouched(self.unfinished(lambda e: e['volumes'][P + '-mongodata'].update(labels={'ai-factory.archive': '0' * 32})), 'finish',
                       'volume %s-mongodata exists' % P)
        self.untouched(self.unfinished(lambda e: e['volumes'][P + '-mongodata'].update(labels={})), 'finish', 'volume %s-mongodata exists' % P)
        self.untouched(self.unfinished(lambda e: e['containers'][P + '-mongo'].update(labels={})), 'finish', 'container %s-mongo exists' % P)
        def lose(e):
            e['containers'] = {}; del e['volumes'][P + '-state']
        self.untouched(self.unfinished(lose), 'finish', 'is missing, so whether')
        w = self.unfinished(); (w.kit / '.ai-factory-state/archive.json').write_text('{}'); (w.kit / '.ai-factory-state/archive.json').chmod(0o600)
        self.untouched(w, 'finish', 'already connected to this kit')
        self.assertEqual([(p['state'], p['do']) for p in w.run('probe')['probes']], [('CONFLICT', None)])
        w = self.unfinished(); (w.kit / '.ai-factory-state/projects.json').write_text('{'); (w.kit / '.ai-factory-state/projects.json').chmod(0o600)
        self.untouched(w, 'finish', 'the project list cannot be read')

    def test_another_run_than_approved(self):
        for do, w in (('finish', self.unfinished()), ('start', self.created())):
            if do == 'start': w.down()
            (p,) = w.run('probe')['probes']
            record = w.record()
            self.assertEqual((p['do'], p['target']), (do, {'run': record['run'], 'context': 'default', 'engine_id': 'engine-1',
                                                           'recorded_port': w.port, 'port': w.port}))
            for change in ({'run': '0' * 32}, {'context': 'second'}, {'engine_id': 'engine-2'}, {'recorded_port': 1}):
                start, volumes = len(w.calls()), w.engine['volumes']
                self.assertIn('changed since the preview', str(w.run(do, target={**p['target'], **change})['error']), change)
                self.assertEqual((w.calls(start), volumes == w.engine['volumes'], w.record()), ([], True, record))

    def test_another_context_than_the_record(self):
        for do, w in (('finish', self.unfinished()), ('start', self.created()), (None, self.created())):
            if do == 'start': w.down()
            w.context('second', 'engine-2')
            (p,), (named,), (other,) = (w.run('probe', context=c)['probes'] for c in (None, 'default', 'second'))
            self.assertEqual((p['do'], p['refused'], p), (do, None, named))
            self.assertEqual((other['state'], other['do'], other['target']), (p['state'], None, None))
            for text in ('is in Docker context default, not in second', '--context default, or no --context', 'by hand'):
                self.assertIn(text, other['refused'])
            self.assertEqual(do == 'finish', 'finish it there' in other['refused'])
        # Removed by hand, as the text says, the unfinished one no longer stands in the way.
        w = self.unfinished(); w.context('second', 'engine-2')
        w.down(); w.edit_engine(lambda e: e.update(volumes={})); shutil.rmtree(w.folder)
        self.assertIsNone(w.run(context='second')['error'])
        self.assertEqual(('second', 'HEALTHY'), (w.record()['context'], w.record()['state']))

    def test_other_objects_are_never_deleted(self):
        other = {'labels': {}, 'files': {'x': {'text': 'x'}}}
        w = self.unfinished(lambda e: e['volumes'].update({'other': other, P + '-old': other}))
        self.assertIsNone(w.run('finish')['error'])
        self.assertEqual({n: v for n, v in w.engine['volumes'].items() if n not in VOLUMES}, {'other': other, P + '-old': other})

    def test_used_between_the_check_and_the_deletion(self):
        """A server that is still running makes a project after the first look at control.meta."""
        w = self.unfinished()
        script = (w.base / 'bin/docker').read_text()
        plant = ('case "$*" in *"network rm"*) sed -i.bak \'s/high_water\\\\\\\\":0/high_water\\\\\\\\":1/;s/high_water\\\\":0/high_water\\\\":1/\' "{0}/state.json";; esac\n').format(w.fake, P)
        (w.base / 'bin/docker').write_text(script.replace('\nexec', '\n' + plant + 'exec'))
        out = w.run('finish')
        self.assertIn('already holds projects or grants', out['error'])
        self.assertEqual(set(w.engine['volumes']), VOLUMES)
        self.assertTrue((w.folder / 'operator.json').exists())


class ComposeFailure(unittest.TestCase):
    def setUp(self):
        self.engine = Mock(context='default')
        self.engine.listed.return_value = {}
        self.engine.run.return_value = subprocess.CompletedProcess([], 1, b'', b'dependency failed')
        self.engine.rows.return_value = [[P + '-' + service, 'running', 'Up'] for service in archive.SERVICES]

    def test_restart_without_ownership_answer(self):
        for up, reason in ((self.engine.run.return_value, 'failed (exit 1): dependency failed'), (None, 'did not finish in time')):
            self.engine.listed.side_effect = [{}, {}, archive.Unavailable('no answer')]
            self.engine.run.return_value = up
            with self.assertRaises(archive.Unavailable) as caught:
                archive.bring_up(self.engine, Path('archive'), {'run': 'ours', 'state': 'HEALTHY'})
            self.assertEqual(str(caught.exception), 'docker compose up ' + reason
                             + ', and Docker did not list the containers; check Docker, then run setup again')

    def test_restart_advice_when_all_services_are_running(self):
        with self.assertRaises(archive.Blocked) as caught:
            archive.bring_up(self.engine, Path('archive'), {'run': 'ours', 'state': 'HEALTHY'})
        self.assertIn('; read the container logs first, `down` deletes them; then stop the archive with '
                      'docker --context default compose -p ' + P + ' -f archive/' + archive.COMPOSE
                      + ' down (the data stays in the volumes) and run setup again', str(caught.exception))

    def test_failed_up_before_health_wait(self):
        self.engine.rows.return_value = []
        with patch.object(archive, 'answer', return_value=('silent', 'no answer')):
            with self.assertRaises(archive.Blocked) as caught:
                archive.bring_up(self.engine, Path('archive'), {'run': 'ours', 'state': 'STARTED', 'port': 18900})
        error = str(caught.exception)
        self.assertTrue(error.startswith('docker compose up failed (exit 1): dependency failed; postgres is absent'), error)
        self.assertNotIn('did not become healthy', error)


class Healthy(Case):
    """After HEALTHY nothing may delete or replace anything."""

    def test_running_unhealthy_dependency_blocks_restart(self):
        w = self.created()
        w.edit(lambda s: s.update(sick={'mongo': ['running', 'Up 1 second (unhealthy)']}))
        error = w.run('start', start=0)['error']
        self.assertIn('mongo is running, but not healthy', error)
        self.assertTrue(error.startswith('docker compose up failed'), error)
        self.assertNotIn('did not become healthy', error)
        self.assertIn('dependency failed to start', error)
        self.assertLess(error.index('logs ' + P + '-mongo'), error.index('read the container logs first, `down` deletes them'))
        self.assertLess(error.index('read the container logs first, `down` deletes them'), error.index(' down'))

    def test_successful_up_requires_each_named_container(self):
        w = self.created()
        def rename(engine):
            containers = engine['containers']
            containers['other-db'] = containers.pop(P + '-mongo')
        w.edit_engine(rename)
        error = w.run('start')['error']
        self.assertIn('did not provide container ' + P + '-mongo', error)
        self.assertIn('other-db', error)

    def test_restart_timeout_keeps_service_diagnosis(self):
        w = self.created()
        w.edit_engine(lambda e: e['containers'][P + '-mongo'].update(status='Up (starting)'))
        driver = DRIVER.replace('count = 0', '''run = m.Engine.run
def timeout(engine, *args, **kwargs):
    if args[0] == 'compose' and 'up' in args:
        return None
    return run(engine, *args, **kwargs)
m.Engine.run = timeout
count = 0''')
        with patch.object(sys.modules[__name__], 'DRIVER', driver):
            error = w.run('start', start=0)['error']
        self.assertIn('did not finish in time', error)
        self.assertLess(error.index('logs ' + P + '-mongo'), error.index(' down'))

    def test_failed_restart_keeps_volumes(self):
        w = self.unfinished()
        record = w.record()
        record.update(state='HEALTHY', healthy=record['started'])
        (w.folder / 'archive-init.json').write_text(json.dumps(record))
        w.edit_engine(lambda e: e['containers'][P + '-factory'].update(state='exited', status='Exited (1)'))
        w.edit(lambda s: s.update(fail=['compose -p']))
        error = w.run('start', start=0)['error']
        self.assertIn('--no-recreate', next(args for cmd, args in reversed(w.calls()) if cmd == 'compose' and 'up' in args))
        self.assertLess(error.index('logs ' + P + '-factory'), error.index(' down'))
        for text in ('docker compose', 'down', 'setup', 'volumes'):
            self.assertIn(text, error)

    def harmless(self, w, start):
        calls = w.calls(start)
        self.assertEqual([c for c, argv in calls if c in ('volume rm', 'volume create', 'network rm', 'rm', 'run', 'create', 'cp') or '-init' in argv], [])
        self.assertFalse((w.fake / 'unknown').exists())

    def test_every_failure(self):
        lost = lambda e: e['volumes'].pop(P + '-pgdata')
        cases = {
            'stopped': (lambda w: None, None),
            'images pruned': (lambda w: w.edit_engine(lambda e: e.update(images={})), None),
            'missing volume': (lambda w: w.edit_engine(lost), 'data volume %s-pgdata of the archive is missing' % P),
            'another volume': (lambda w: w.edit_engine(lambda e: e['volumes'][P + '-state'].update(labels={})), 'volume %s-state does not carry the label' % P),
            'no operator.json': (lambda w: (w.folder / 'operator.json').unlink(), 'the operator secret file of the archive is missing'),
            'no compose.json': (lambda w: (w.folder / 'compose.json').unlink(), 'the Compose file of the archive is missing'),
            'no saved image': (lambda w: (w.edit_engine(lambda e: e.update(images={})), (w.folder / 'server-image.tar').unlink()), 'the saved server image'),
            'does not answer': (lambda w: w.edit(lambda s: s.update(deaf=True)), 'does not reach it from here'),
            'wrong health': (lambda w: (w.fake / 'health.json').write_text('{"registry_blocked": true}'), 'registry blocked'),
            'engine changed': (lambda w: w.context('default', 'engine-2'), 'leads to another engine'),
        }
        for name, (change, text) in cases.items():
            with self.subTest(name):
                w = self.created(); w.down(); change(w)
                volumes, start = w.engine['volumes'], len(w.calls())
                secret = (w.folder / 'operator.json').read_bytes() if (w.folder / 'operator.json').exists() else None
                record = (w.folder / 'archive-init.json').read_bytes()
                out = w.run('start', start=0 if text else 20)
                if text is None:
                    self.assertEqual((out['error'], w.problems()), (None, []))
                else:
                    self.assertIn(text, out['error'])
                    if 'volume' in name:
                        self.assertIn('bootstrap_host.py restore', out['error'])
                        probe = w.run('probe')['probes'][0]
                        self.assertIn('bootstrap_host.py restore', probe['reason'])
                        self.assertIsNone(probe['do'])
                self.harmless(w, start)
                self.assertTrue(volumes == w.engine['volumes'])
                self.assertTrue(secret == ((w.folder / 'operator.json').read_bytes() if secret else None))
                self.assertEqual(record, (w.folder / 'archive-init.json').read_bytes())
                for action in ('finish', 'create'):  # called at the wrong time
                    start = len(w.calls())
                    self.assertIn('changed since the preview', w.run(action, target={'context': 'default'})['error'])
                    self.assertEqual(w.writes(start), [])

    def test_stopped_is_started_by_setup(self):
        w = self.created(); run = w.record()['run']; w.down()
        shutil.rmtree(w.package)  # an older archive needs only its recorded release and saved image
        out = w.run()
        self.assertEqual(([p['state'] for p in out['probes']], w.record()['run'] == run, w.problems()), (['STOPPED', 'PRESENT'], True, []))

    def test_drop_refuses(self):
        """The one function that deletes Docker objects, called directly."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import archive_init as m\n"
                "class E:\n context = 'c'\n def listed(self, kind): return {n: ('r', '', 'id-of-' + n) for k, n in m.objects()}\n"
                " def do(self, *a): print('DELETED', a)\n"
                "for state, run, kind, name in (('HEALTHY', 'r', 'volume', m.named('state')), ('STARTED', 'x', 'volume', m.named('state')),\n"
                "                               ('STARTED', 'r', 'volume', 'other'), ('STARTED', 'r', 'volume', m.named('state'))):\n"
                " try: m.drop(E(), {'state': state, 'run': run}, kind, name)\n"
                " except m.Blocked as e: print('refused')\n")
        r = subprocess.run([sys.executable, '-B', '-c', code, str(REPO / 'tools')], capture_output=True, text=True)
        self.assertEqual(r.stdout.splitlines()[:3], ['refused'] * 3, r.stderr)
        self.assertEqual(r.stdout.splitlines()[3:], ["DELETED ('volume', 'rm', 'id-of-%s-state')" % P])  # by the listed id

    def test_a_lost_record(self):
        """Without its record an archive is not replaced: neither its secret nor its volumes."""
        w = self.created(); w.down(); (w.folder / 'archive-init.json').unlink()
        w.context('second', 'engine-2'); secret = (w.folder / 'operator.json').read_bytes()
        for context in ('default', 'second'):
            (probe,) = w.run('probe', context=context, new=True)['probes']
            self.assertEqual((probe['state'], probe['do']), ('CONFLICT', None))
        target = {'context': 'second', 'endpoint': 'unix:///run/docker.sock', 'engine_id': 'engine-2', 'arch': 'arm64', 'port': w.port}
        self.assertIn('but no record', w.run('create', target=target)['error'])
        self.assertTrue(secret == (w.folder / 'operator.json').read_bytes())
        self.assertEqual(set(w.engine['volumes']), VOLUMES)


class Engines(Case):
    def probe(self, w, state, text, do=None, **options):
        (p,) = w.run('probe', **options)['probes']
        self.assertEqual((p['state'], p['do']), (state, do), p['reason'])
        self.assertIn(text, ' '.join([p['reason'], *p['notes']]))
        self.assertEqual(w.writes(), [])
        self.assertFalse(w.folder.exists())
        return p

    def test_remote(self):
        for endpoint in ('ssh://user@host', 'tcp://192.0.2.1:2376'):
            w = self.world(); w.context('far', 'engine-2', endpoint)
            self.probe(w, 'WAITING_OWNER', 'Docker context far is not on this machine', context='far', new=True)
            reason = self.probe(w, 'CONFLICT', 'not searched for an archive: far')['reason']
            self.assertNotIn('make far answer', reason)
            self.assertIn('not asked', reason)
            w.edit(lambda s: s['contexts'].pop('default'))
            reason = self.probe(w, 'WAITING_OWNER', 'not asked')['reason']
            self.assertNotIn('asked: far', reason)
            w.context('default')
            self.assertFalse([1 for line in (w.fake / 'calls').read_text().splitlines() if 'far' in json.loads(line)['argv']])
            p = self.probe(w, 'MISSING', 'not searched for an archive: far', 'create', new=True)
            out = w.run('create', target={**p['target'], 'context': 'far'})
            self.assertIn('far is not on this machine', out['error'])

    def test_choice(self):
        w = self.world(); w.context('same')
        self.assertEqual(self.probe(w, 'MISSING', 'context default', 'create')['target']['context'], 'default')
        w.context('second', 'engine-2')
        self.probe(w, 'WAITING_OWNER', 'more than one Docker engine answers (default, second): choose one with --context')
        self.assertEqual(self.probe(w, 'MISSING', '', 'create', context='second')['target']['engine_id'], 'engine-2')
        self.probe(w, 'WAITING_OWNER', 'not known to docker', context='third')

    def test_silent(self):
        w = self.world(); w.context('off', None)
        self.probe(w, 'CONFLICT', 'not searched for an archive: off')
        self.probe(w, 'MISSING', 'not searched for an archive: off', 'create', new=True)
        self.probe(w, 'WAITING_OWNER', 'off does not answer', context='off', new=True)
        w.edit(lambda s: s['contexts'].pop('default'))
        self.probe(w, 'WAITING_OWNER', 'no Docker engine answers', new=True)
        w = self.world(); w.edit(lambda s: s.update(fail=['info --format']))  # which engine it is stays unknown
        self.probe(w, 'WAITING_OWNER', 'no Docker engine answers')

    def test_existing_archives(self):
        w = self.world()
        for new in (False, True):
            self.probe(w, 'CONFLICT', 'search routes', evidence=['search routes'], new=new)
        self.probe(w, 'CONFLICT', '--new-archive does not apply: this kit already has traces of an archive: a', evidence=['a'], new=True)
        w.context('second', 'engine-2')
        w.edit(lambda s: s['engines']['engine-2']['volumes'].update({'factory-storage-data': {'labels': {}, 'files': {}}}))
        for new in (False, True):
            self.probe(w, 'CONFLICT', 'context second holds archive-like objects', context='second', new=new)
        self.probe(w, 'CONFLICT', 'context second holds archive-like objects', context='default')
        self.probe(w, 'MISSING', 'context second holds archive-like objects', 'create', context='default', new=True)

    def test_changed_since_the_preview(self):
        w = self.world(); target = w.run('probe')['probes'][0]['target']
        for change in ({'endpoint': 'unix:///other.sock'}, {'engine_id': 'engine-9'}):
            self.assertIn('leads to another engine than before', w.run('create', target={**target, **change})['error'])
        self.assertEqual(w.writes(), [])

    def test_docker_host_is_not_used(self):
        w = self.world()
        env = {'DOCKER_HOST': 'tcp://192.0.2.1:2375', 'DOCKER_CONTEXT': 'other', 'SOME_TOKEN': 'x'}
        self.probe(w, 'CONFLICT', 'the engine of DOCKER_HOST', env=env)
        self.assertIsNone(w.run(new=True, env=env)['error'])
        seen = {name for line in (w.fake / 'calls').read_text().splitlines() for name in json.loads(line)['env']}
        self.assertEqual(seen & set(env), set())
        for line in (w.fake / 'calls').read_text().splitlines():
            argv = json.loads(line)['argv']
            self.assertTrue(argv[0] == '--context' or argv[:2] == ['context', 'ls'], argv)

    def test_the_way_out_for_docker_host(self):
        w = self.world(); unset, add = 'unset DOCKER_HOST', 'docker context create'
        local, remote = {'DOCKER_HOST': 'unix:///other.sock'}, {'DOCKER_HOST': 'tcp://192.0.2.1:2375'}
        for env, wanted, absent in ((local, [add, unset], 'answer;'), (remote, [unset], add)):
            reason = self.probe(w, 'CONFLICT', '--new-archive', env=env)['reason']
            for text in wanted: self.assertIn(text, reason)
            self.assertNotIn(absent, reason)
        w.context('off', None)
        for env, expected in ((local, True), (None, False)):
            reason = self.probe(w, 'CONFLICT', 'make off answer', env=env)['reason']
            self.assertEqual((expected, expected), (add in reason, unset in reason))
        w.edit(lambda s: s['contexts'].pop('default'))  # DOCKER_HOST leads to the only engine that runs
        for env, expected in ((local, True), (None, False)):
            self.assertEqual(expected, add in self.probe(w, 'WAITING_OWNER', 'no Docker engine answers', env=env)['reason'])

    def test_prerequisites(self):
        for plugin, text in (('compose', 'has no Compose'), ('buildx', 'has no buildx')):
            w = self.world(); w.edit(lambda s: s.update(no_plugin=[plugin]))
            self.probe(w, 'WAITING_OWNER', text)
        w = self.world(); w.context('default', 'engine-2', info=('Ubuntu 24.04', 'x86_64', '27.5.1'))
        self.probe(w, 'WAITING_OWNER', 'Docker Engine 27.5.1 runs directly on Linux and is older than 28', platform='linux')
        self.probe(w, 'MISSING', 'older than 28', 'create', platform='darwin')
        w = self.world(); w.context('default', 'engine-2', info=('Docker Desktop', 'x86_64', '24.0.7'))
        self.probe(w, 'WAITING_OWNER', 'older than 25', platform='darwin')
        w = self.world(); w.context('default', 'engine-2', info=('Docker Desktop', 'riscv64', '29.0.0'))
        self.probe(w, 'WAITING_OWNER', 'arm64 or amd64')
        w = self.world()
        with socket.socket() as s:
            s.bind(('127.0.0.1', w.port)); s.listen()
            self.probe(w, 'CONFLICT', 'port %d is in use: free it or choose another with --archive-port' % w.port)
        (w.base / 'bin/docker').unlink()
        self.probe(w, 'WAITING_OWNER', 'no docker command found')

    def test_records_that_do_not_fit(self):
        w = self.created()
        path = w.folder / 'archive-init.json'
        good = path.read_text()
        for change, text in (({'kit': str(w.base)}, 'another kit folder'), ({'state': 'DONE'}, 'is not a record'), ({'port': '1'}, 'is not a record'),
                             ({'images': {}}, 'is not a record'), ({'images': {'postgres': 'x', 'mongo': 'x', 'server': {}}}, 'is not a record')):
            path.write_text(json.dumps({**json.loads(good), **change}))
            (p,) = w.run('probe')['probes']
            self.assertEqual((p['state'], p['do']), ('CONFLICT', None))
            self.assertIn(text, p['reason'])
            self.assertIsNotNone(w.run('start')['error'])
        for raw in ('', good[:40], 'null'):  # not JSON, or no record in it
            path.write_text(raw)
            self.assertEqual([(p['state'], p['do']) for p in w.run('probe')['probes']], [('CONFLICT', None)])
            for action in ('start', 'finish', 'create', 'configure'):
                self.assertIn('archive-init.json ', w.run(action, target={'context': 'default'})['error'])
        path.write_text(good)
        config = w.kit / '.ai-factory-state/archive.json'
        config.write_text('[]'); config.chmod(0o600)
        self.assertIn('cannot be used', w.run('probe')['probes'][0]['reason'])
        config.write_text(json.dumps({**dict.fromkeys(('operator_secret_file', 'capture_dir', 'search_dir', 'search_routes', 'worker')),
                                      'schema': 1, 'endpoint': 'http://127.0.0.1:1'}))
        self.assertIn('names another endpoint', w.run('probe')['probes'][0]['reason'])
        shutil.rmtree(w.folder)
        self.assertEqual(w.run('probe')['probes'], [None])  # archive.json without a record: not this module's archive


if __name__ == '__main__':
    unittest.main()
