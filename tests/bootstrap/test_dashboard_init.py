"""Setup dashboard against a fake Docker CLI and a fake status endpoint."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import dashboard_init as m


class Docker:
    def __init__(self):
        self.network = self.container = self.image = None
        self.engine = 'engine'
        self.version, self.security = '28.0', '[]'
        self.running = True
        self.writes = []
        self.fail = None
        self.fault = ''
        self.owner = None

    def run(self, cli, home, args, context, data, limit, more):
        def answer(value='', status=0):
            return subprocess.CompletedProcess(args, status, value.encode(), b'')

        def value(key):
            return str(args[args.index(key) + 1])

        labels = dict(a.split('=', 1) for a, b in zip(args[1:], args) if b == '--label')
        if args[0] == 'context':
            return answer('local\tunix:///run/docker.sock')
        if args == m.detect.DOCKER_ASKS['info']:
            return answer('Linux\taarch64\t%s\t%s' % (self.engine, self.version))
        if args[0] == 'info':
            return answer(self.security)
        if self.fault == 'buildx' and args[:2] == ('buildx', 'version'):
            return answer('', 1)
        if args[:2] == ('buildx', 'version'):
            return answer('buildx')
        if args[0] == 'ps' or args[:2] == ('network', 'ls'):
            obj = self.container if args[0] == 'ps' else self.network
            return answer('%s\t%s\t\t%s' % (m.NAME, obj[0], obj[1]) if obj else '')
        if args[:2] == ('image', 'inspect'):
            return answer('arm64\t%s\t%s' % self.image) if self.image else answer('', 1)
        if args[:2] == ('container', 'inspect'):
            return answer('%s\t%s\t%s\t%s' % (str(self.running).lower(), self.image[0], self.owner or self.container[0], self.inputs))
        self.writes.append(args)
        if self.fail == len(self.writes):
            return answer('', 1)
        if args[:2] == ('network', 'create'):
            if self.fault == 'network':
                return answer()
            self.network = labels[m.LABEL], 'a' * 64
        elif args[0] == 'rm':
            assert args[-1] == self.container[1]
            self.container = None
        elif args[0] == 'run':
            assert self.network and not self.container and args[-1] == self.image[0]
            self.container = labels[m.LABEL], 'c' * 64
            self.inputs = labels[m.INPUTS]
            self.running = True
        elif args[:2] == ('buildx', 'build'):
            assert more['BUILDX_CONFIG'] == str(home / m.FOLDER / 'buildx')
            if value('--target') == 'publisher':
                out = Path(value('--output').split('dest=')[1])
                out.mkdir()
                binary = out / 'factory-dashboard'
                binary.write_bytes(b'publisher')
                binary.chmod(0o600 if self.fault == 'mode' else 0o755)
            else:
                if self.fault == 'label':
                    labels.clear()
                self.image = 'sha256:' + 'b' * 64, json.dumps(labels)
                Path(value('--iidfile')).write_text('bad' if self.fault == 'id' else self.image[0])
        else:
            raise AssertionError(args)
        return answer()


class Dashboard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / 'kit'
        self.folder = self.home / m.FOLDER
        self.git = self.home / 'repo/.git'
        self.git.mkdir(parents=True)
        self.entries = [(str(self.git.parent), dict(id='one', name='One'))]
        self.docker = Docker()
        self.facts = dict(contexts=[dict(name='local', endpoint='unix:///run/docker.sock', answered=True)])
        self.ids = ['one']
        self.package = self.home / 'release'
        (self.package / m.FILES).mkdir(parents=True)
        self.release('first')
        for obj, attr, replacement in (

                (m.archive.shutil, 'which', lambda *a, **kw: 'fake'),
                (m.detect, 'run_docker', self.docker.run), (m.detect, 'port_problem', lambda port: None),
                (m.http.client, 'HTTPConnection', lambda *a, **kw: self), (m, 'WAIT', 0)):
            p = patch.object(obj, attr, replacement)
            p.start()
            self.addCleanup(p.stop)

    def release(self, body):
        name = m.FILES + 'Dockerfile.setup'
        (self.package / name).write_text(body)
        m.archive.write_json(self.package / 'release-manifest.json', dict(files=[dict(path=name, sha256=m.digest(body.encode()))]))

    def request(self, method, path):
        self.assertEqual((method, path), ('GET', '/api/status'))

    def getresponse(self):
        return self

    status = 200

    def read(self, size):
        return json.dumps(dict(projects=[dict(id=i) for i in self.ids])).encode()

    def close(self):
        pass

    def preview(self, **kw):
        return m.probe(self.home, self.root, self.package, self.entries, docker=self.facts, **kw)

    def configure(self, argv):
        cfg = m.configuration(self.folder, self.root)
        self.assertEqual(argv, ['--binary', cfg['binary'], '--projects', cfg['projects'], '--feed', cfg['feed']])
        self.assertTrue(os.access(cfg['binary'], os.X_OK))
        self.assertTrue(Path(cfg['feed']).is_dir())
        m.kit.atomic(Path(cfg['projects']), m.DB.generated_bytes(self.entries))
        m.archive.write_json(self.root / m.kit.STATE / m.DB.CONFIG, cfg)

    def apply_plan(self, plan=None, callback=None):
        plan = plan or self.preview()
        self.assertTrue(plan['do'], plan)
        m.ensure(self.home, self.root, self.package, self.entries, plan['target'], callback or self.configure)

    def test_create_update_noop(self):
        p = self.preview()
        self.assertEqual(p['state'], 'MISSING', p)
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.docker.writes)
        self.apply_plan(p)
        self.assertIsNone(self.preview()['do'])
        self.assertEqual(self.preview()['state'], 'PRESENT')
        self.assertEqual(len(self.docker.writes), 4)
        args = self.docker.writes[-1]
        self.assertIn('127.0.0.1:8732:8732', args)
        self.assertIn('linux/arm64', args)
        self.assertTrue(any(str(self.git) in str(a) for a in args))
        self.assertFalse(any(str(self.home) in a for a, b in zip(args[1:], args) if b == '--label'))
        self.git.rmdir()
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        self.apply_plan()
        self.assertFalse(any(str(self.git) in str(a) for a in self.docker.writes[-1]))
        self.assertEqual(len(self.docker.writes), 6)
        self.entries[0][1]['name'] = 'Updated'
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        self.apply_plan()
        self.release('second')
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        self.apply_plan()
        self.assertEqual(self.preview()['state'], 'PRESENT')
        self.assertEqual(len(self.docker.writes), 12)

    def test_empty(self):
        self.apply_plan()
        feed = self.folder / 'feed/keep'
        feed.write_text('saved')
        self.entries = []
        m.projects.dashboard_path(self.root).unlink()
        self.assertEqual(self.preview()['do'], 'remove')
        self.apply_plan()
        self.assertIsNone(self.preview()['do'])
        self.assertEqual(feed.read_text(), 'saved')
        self.assertIsNone(self.docker.container)
        self.assertTrue(self.docker.network)

    def test_interruptions(self):
        self.docker.fail = 1
        with self.assertRaises(m.Blocked):
            self.apply_plan()
        self.assertEqual(self.preview()['state'], 'PARTIAL')
        self.docker.fail = None

        def interrupted(argv):
            self.configure(argv)
            raise RuntimeError()

        with self.assertRaises(RuntimeError):
            self.apply_plan(callback=interrupted)
        self.assertFalse(self.docker.network)
        self.docker.fail = len(self.docker.writes) + 2
        with self.assertRaises(m.Blocked):
            self.apply_plan()
        self.assertIsNotNone(self.docker.network)
        self.apply_plan()
        self.docker.running = False
        self.assertEqual(self.preview()['state'], 'STOPPED')
        self.apply_plan()
        self.assertEqual(self.docker.writes[-2][0], 'rm')
        self.docker.container = None
        self.apply_plan()
        self.ids = ['other']
        self.assertEqual(self.preview()['state'], 'STOPPED')
        with self.assertRaises(m.Blocked):
            self.apply_plan()
        self.ids = ['one']
        self.apply_plan()
        self.assertEqual(self.preview()['state'], 'PRESENT')

    def test_foreign(self):
        plan = self.preview()
        for kind in ('network', 'container'):
            setattr(self.docker, kind, ('', 'f' * 64))
            self.assertEqual(self.preview()['state'], 'CONFLICT')
            with self.assertRaises(m.Blocked):
                self.apply_plan(plan)
            setattr(self.docker, kind, None)
        self.assertFalse(self.docker.writes)
        self.apply_plan()
        self.entries = []
        plan = self.preview()
        self.docker.container = 'other', 'd' * 64
        with self.assertRaises(m.Blocked):
            self.apply_plan(plan)
        self.assertTrue(self.docker.container)

    def test_record_and_config(self):
        cfg = self.root / m.kit.STATE / m.DB.CONFIG
        m.archive.write_json(cfg, dict(schema=1))
        self.assertIsNone(self.preview())
        cfg.unlink()
        self.apply_plan()
        m.archive.write_json(cfg, dict(schema=1))
        self.assertEqual(self.preview()['state'], 'CONFLICT')
        cfg.unlink()
        m.archive.write_json(self.folder / m.RECORD, {})
        self.assertEqual(self.preview()['state'], 'CONFLICT')
        (self.folder / m.RECORD).unlink()
        self.docker.container = self.docker.network = None
        self.assertEqual(self.preview()['state'], 'CONFLICT')

    def test_refusals(self):
        plan = self.preview()
        with patch.object(m.detect, 'port_problem', return_value='in use'):
            self.assertEqual(self.preview()['state'], 'CONFLICT')
        with patch.object(m.sys, 'platform', 'linux'):
            self.docker.version = '27.1'
            self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        self.docker.version = '28'
        for security in ('name=rootless', 'name=userns'):
            self.docker.security = json.dumps([security])
            self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        self.docker.security = '[]'
        with patch.object(os, 'getuid', return_value=0):
            self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        self.assertEqual(self.preview(context='missing')['state'], 'WAITING_OWNER')
        self.entries[0][1]['id'] = 'changed'
        with self.assertRaises(m.Blocked):
            self.apply_plan(plan)
        self.docker.engine = 'other'
        with self.assertRaises(m.Blocked):
            self.apply_plan(plan)
        self.assertFalse(self.docker.writes)

    def test_engine(self):
        approved = dict(context='local', engine_id='engine')
        self.assertEqual(self.preview(engine_target=approved), self.preview())
        self.apply_plan()
        self.assertEqual(self.preview(context='other')['state'], 'CONFLICT')
        self.assertEqual(self.preview(engine_target=dict(approved, engine_id='other'))['state'], 'CONFLICT')
        self.docker.engine = 'another'
        changed = dict(approved, engine_id=self.docker.engine)
        self.assertEqual(self.preview(engine_target=changed)['state'], 'CONFLICT')
        self.assertEqual(self.preview()['state'], 'CONFLICT')
        self.docker.engine = ''
        self.assertEqual(self.preview()['state'], 'WAITING_OWNER')

    def test_changed_config_and_source(self):
        plan = self.preview()
        (self.package / m.FILES / 'Dockerfile.setup').write_text('drift')
        with self.assertRaisesRegex(m.Blocked, 'changed dashboard source'):
            self.apply_plan(plan)
        self.release('fixed')
        with self.assertRaisesRegex(m.Blocked, 'configuration'):
            self.apply_plan(callback=lambda argv: None)
        self.assertFalse(self.docker.container)
        self.apply_plan()
        (self.folder / 'bin/factory-dashboard').unlink()
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        self.apply_plan()
        self.assertEqual(self.preview()['state'], 'PRESENT')

    def test_permission_and_lock(self):
        plan = self.preview()
        with m.archive.lock(self.folder, 'dashboard'):
            with self.assertRaisesRegex(m.Blocked, 'another setup'):
                self.apply_plan(plan)
        self.folder.chmod(0o755)
        self.assertEqual(self.preview()['state'], 'CONFLICT')
        self.folder.chmod(0o700)
        (self.folder / 'feed').symlink_to(self.git)
        self.assertEqual(self.preview()['state'], 'CONFLICT')
        self.assertFalse(self.docker.writes)

    def test_missing_and_ambiguous_engine(self):
        self.facts['contexts'] = []
        self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        self.facts['contexts'] = [dict(name=name, endpoint='unix:///local', answered=True) for name in ['a', 'b']]
        with patch.object(m.archive.Engine, 'info', lambda e: dict(id=e.context)):
            self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        self.facts['contexts'][0]['endpoint'] = 'ssh://remote'
        self.assertEqual(self.preview(context='a')['state'], 'WAITING_OWNER')

    def test_malformed_record(self):
        self.apply_plan()
        path = self.folder / m.RECORD
        doc = json.loads(path.read_bytes())
        for key, value in [('schema', True), ('kit', '/other'), ('run', 'x'), ('state', 'broken'),
                           ('engine_id', 1), ('image', 'tag'), ('source', ''), ('binary', 'x')]:
            with self.subTest(key=key):
                m.archive.write_json(path, dict(doc, **{key: value}))
                self.assertEqual(self.preview()['state'], 'CONFLICT')
        m.archive.write_json(path, doc)
        path.chmod(0o644)
        self.assertEqual(self.preview()['state'], 'CONFLICT')

    def test_interrupted_after_configuration(self):
        def change(argv):
            self.configure(argv)
            self.git.rmdir()

        with self.assertRaisesRegex(m.Blocked, 'inputs changed'):
            self.apply_plan(callback=change)
        self.assertFalse(self.docker.network)
        self.apply_plan()
        self.docker.inputs = 'old'
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        self.apply_plan()
        self.docker.image = self.docker.image[0], '{}'
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        self.apply_plan()
        (self.folder / 'bin/factory-dashboard').write_bytes(b'changed')
        self.assertEqual(self.preview()['state'], 'OUTDATED')

    def test_dockerfile(self):
        import re
        root = Path(__file__).resolve().parents[2]
        manual = (root / m.FILES / 'Dockerfile').read_text()
        setup = (root / m.FILES / 'Dockerfile.setup').read_text()
        self.assertEqual(manual[manual.index('ENTRYPOINT'):], setup[setup.index('ENTRYPOINT'):])
        self.assertEqual(len(re.findall(r'@sha256:[0-9a-f]{64} ', setup)), 2)
        self.assertIn('npm ci --ignore-scripts', setup)
        self.assertIn('GOOS=$TARGETOS GOARCH=$TARGETARCH', setup)

    def test_approval_and_ownership(self):
        self.apply_plan()
        self.docker.running = False
        plan = self.preview()
        for kind in ('network', 'container'):
            obj = getattr(self.docker, kind)
            setattr(self.docker, kind, (obj[0], 'short'))
            self.assertEqual(self.preview()['state'], 'CONFLICT')
            setattr(self.docker, kind, obj)
        original = m.owned
        with patch.object(m, 'owned') as listing:
            def race(engine, kind, run):
                if kind == 'container' and listing.call_count >= 6:
                    self.docker.container = 'another', 'd' * 64
                return original(engine, kind, run)
            listing.side_effect = race
            with self.assertRaisesRegex(m.Blocked, 'foreign'):
                self.apply_plan(plan)
        self.assertEqual(len(self.docker.writes), 4)

    def test_engine_prerequisites(self):
        self.docker.fault = 'buildx'
        self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        self.docker.fault = ''
        self.docker.security = 'null'
        self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        self.docker.security = '[]'
        with patch.object(m.archive, 'MACHINES', {}):
            self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        self.assertEqual(self.preview(context='other', engine_target=self.preview()['target'])['state'], 'CONFLICT')
        self.assertFalse(self.docker.writes)

    def test_build_refusals(self):
        for fault, reason in (('mode', 'publisher'), ('id', 'image id'), ('label', 'built dashboard'), ('network', 'verify dashboard network')):
            with self.subTest(fault=fault):
                self.docker.fault = fault
                with self.assertRaisesRegex(m.Blocked, reason):
                    self.apply_plan()
                self.assertIsNone(self.docker.container)

    def test_mount_and_manifest(self):
        with patch.object(self, 'root', self.home / 'quoted,kit'):
            self.assertIn('mount path', self.preview()['reason'])
        plan = self.preview()
        self.release('next')
        with self.assertRaisesRegex(m.Blocked, 'preview changed'):
            self.apply_plan(plan)
        self.assertFalse(self.docker.writes)
        with patch.object(m, 'sources', return_value={'../outside': 'bad'}):
            with self.assertRaisesRegex(m.Blocked, 'source path'):
                self.apply_plan()

    def test_response_and_conflicts(self):
        self.apply_plan()
        self.docker.owner = 'stranger'
        self.assertEqual(self.preview()['state'], 'CONFLICT')
        self.docker.owner = None
        self.status = 503
        self.assertEqual(self.preview()['state'], 'STOPPED')
        self.status = 200
        self.ids = ['one', 'one']
        self.assertEqual(self.preview()['state'], 'STOPPED')
        self.ids = ['one']
        with patch.object(self, 'read', side_effect=OSError):
            self.assertEqual(self.preview()['state'], 'STOPPED')
        m.kit.atomic(m.projects.dashboard_path(self.root), b'[]')
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        (self.root / m.kit.STATE / m.DB.CONFIG).write_bytes(b'null')
        self.assertEqual(self.preview()['state'], 'CONFLICT')

    def test_manifest_changed_during_build(self):
        plan = self.preview()
        original = m.sources
        with patch.object(m, 'sources', side_effect=[original(self.package), {}]):
            with self.assertRaisesRegex(m.Blocked, 'release changed'):
                self.apply_plan(plan)
        self.assertFalse(self.docker.writes)

    def test_unmanaged_empty(self):
        self.entries = []
        self.assertIsNone(self.preview()['do'])
        self.assertEqual(self.preview()['state'], 'MISSING')
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.docker.writes)


if __name__ == '__main__':
    unittest.main()
