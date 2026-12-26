"""Setup dashboard against a fake Docker CLI and a fake status endpoint."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
import dashboard_init as m
import setup_host as setup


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
        self.images = {}
        self.compose = ''
        self.container_image = None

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
            return answer('%s\t%s\t%s\t%s' % (m.NAME, obj[0], self.compose, obj[1]) if obj else '')
        if args[:2] == ('image', 'inspect'):
            if self.fault == 'image timeout':
                return None
            image = self.image if args[-1] == self.tag else self.images.get(args[-1])
            return answer('arm64\t%s\t%s' % image) if image else answer('', 1)
        if args[:2] == ('container', 'inspect'):
            if self.fault == 'shape':
                return answer('true')
            if self.fault == 'duplicate':
                return answer('true\tid\t%s\tx\n' % self.container[0] * 2)
            if self.fault == 'timeout':
                return None
            return answer('%s\t%s\t%s\t%s' % (str(self.running).lower(), self.container_image, self.owner or self.container[0], self.inputs))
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
            if self.fault == 'port':
                return subprocess.CompletedProcess(args, 125, b'',
                    b"docker: Error response from daemon: bind: address already in use\n\nRun 'docker run --help' for more information\n")
            self.container_image = args[-1]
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
                self.tag = value('--tag')
                ident = 'bad' if self.fault == 'id' else 'sha256:%064x' % len(self.writes)
                self.image = ident, json.dumps(labels)
                self.images[ident] = self.image
        elif args[:2] == ('image', 'rm'):
            assert json.loads(self.images[args[-1]][1])[m.LABEL] == self.container[0] and self.running
            if self.fault == 'cleanup':
                return answer('', 1)
            del self.images[args[-1]]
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
        body = json.dumps(dict(projects=[dict(id=i) for i in self.ids])).encode()
        return body.rjust(getattr(self, 'payload_size', 0))[:size]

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
        self.assertIn('not created yet', p['reason'])
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.docker.writes)
        self.apply_plan(p)
        self.assertIsNone(self.preview()['do'])
        self.assertEqual(self.preview()['state'], 'PRESENT')
        self.assertEqual(len(self.docker.writes), 4)
        args = self.docker.writes[-1]
        record = m.record_at(self.folder, self.root)
        run = record['run']
        self.assertEqual(self.docker.tag, 'factory-dashboard:setup-' + run)
        self.assertEqual(args, (
            'run', '--label', 'ai-factory.dashboard=' + run, '--label', 'ai-factory.dashboard.inputs=' + p['target']['inputs'],
            '--detach', '--platform', 'linux/arm64', '--label', 'app=ai-factory-dashboard', '--network', 'a' * 64,
            '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
            '--user', '%d:%d' % (os.getuid(), os.getgid()), '--pids-limit', '32', '--memory', '128m',
            '--name', 'factory-dashboard', '--restart', 'unless-stopped', '--publish', '127.0.0.1:8732:8732',
            '--mount', f'type=bind,src={m.projects.dashboard_path(self.root)},dst=/inputs/projects.json,readonly',
            '--mount', f'type=bind,src={self.folder}/feed,dst=/inputs/feed,readonly',
            '--mount', f'type=bind,src={self.git},dst=/inputs/projects/one/.git,readonly', record['image']))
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
        self.assertEqual(len(self.docker.writes), 13)

    def test_git_file_and_link(self):
        self.git.rmdir()
        self.git.write_text('gitdir: elsewhere')
        self.apply_plan()
        self.assertNotIn(str(self.git), str(self.docker.writes[-1]))
        self.git.unlink()
        self.git.symlink_to(self.home)
        self.assertEqual(self.preview()['state'], 'PRESENT')

    def test_external_edits_and_identity(self):
        self.apply_plan()
        path = m.projects.dashboard_path(self.root)
        data = path.read_bytes()
        path.write_bytes(b'[]')
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        path.write_bytes(data)
        network = self.docker.network
        self.docker.network = None
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        self.docker.network = network
        self.docker.compose = 'foreign'
        self.assertEqual(self.preview()['state'], 'CONFLICT')
        self.docker.compose = ''
        self.docker.container_image = 'sha256:' + 'd' * 64
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        self.docker.container_image = self.docker.image[0]
        key = self.docker.image[0]
        labels = json.loads(self.docker.image[1])
        self.docker.images[key] = key, json.dumps(dict(labels, **{m.LABEL: 'foreign'}))
        self.assertEqual(self.preview()['state'], 'OUTDATED')
        self.docker.images[key] = self.docker.image
        (self.folder / 'bin/factory-dashboard').chmod(0o600)
        self.assertEqual(self.preview()['state'], 'OUTDATED')

    def test_port_and_reason(self):
        self.docker.fault = 'port'
        with self.assertRaisesRegex(m.Blocked, 'address already in use'):
            self.apply_plan()
        for help_line in ("See 'docker run --help'.", "Run 'docker run --help' for more information"):
            result = subprocess.CompletedProcess([], 1, b'', ('reason\n' + help_line + '\n  \n').encode())
            self.assertTrue(m.archive.said(result).endswith('reason'))
        self.assertEqual(m.archive.said(subprocess.CompletedProcess([], 1, b'', b"See 'docker run --help'.\n")),
                         m.archive.ending(subprocess.CompletedProcess([], 1)))
        self.docker.fault = ''
        self.apply_plan()
        with patch.object(m.detect, 'port_problem', return_value='busy'):
            self.assertEqual(self.preview()['state'], 'PRESENT')
        self.docker.running = False
        plan = self.preview()
        with patch.object(m.detect, 'port_problem', return_value='busy'):
            self.assertEqual(self.preview()['reason'], 'busy')
            with self.assertRaisesRegex(m.Blocked, 'busy'):
                self.apply_plan(plan)
        self.assertIsNotNone(self.docker.container)

    def test_engine_delays_and_buildx(self):
        self.docker.security = ''
        self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        self.docker.security = '[]'
        self.apply_plan()
        for fault in ('timeout', 'image timeout'):
            self.docker.fault = fault
            self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        for fault in ('shape', 'duplicate'):
            self.docker.fault = fault
            self.assertEqual(self.preview()['state'], 'CONFLICT')
        self.docker.fault = 'buildx'
        self.assertEqual(self.preview()['state'], 'PRESENT')
        self.docker.running = False
        self.apply_plan()
        self.release('new')
        self.assertEqual(self.preview()['state'], 'WAITING_OWNER')

    def test_typed_errors(self):
        self.apply_plan()
        with patch.object(m, 'requirements', side_effect=m.Blocked('docker info changed')):
            self.assertEqual(self.preview()['state'], 'CONFLICT')
        with patch.object(m.archive.Engine, 'run', return_value=None):
            with self.assertRaises(m.archive.Unavailable):
                m.archive.Engine(self.home).do('info')
        for cmd in ('ps', 'context'):
            original = self.docker.run

            def silent(cli, home, args, *rest):
                if args[0] != cmd:
                    return original(cli, home, args, *rest)

            with patch.object(m.detect, 'run_docker', silent):
                self.assertEqual(self.preview()['state'], 'WAITING_OWNER')
        with patch.object(m.archive.shutil, 'which', return_value=None):
            self.assertEqual(self.preview()['state'], 'WAITING_OWNER')

    def test_desktop(self):
        with patch.object(m.sys, 'platform', 'linux'), patch.object(m.archive.Engine, 'info', return_value=dict(
                system='Docker Desktop', version='27', machine='aarch64', id='engine')):
            self.assertEqual(self.preview()['state'], 'MISSING')

    def test_lost_record_and_private_feed(self):
        feed = self.folder / 'feed'
        self.folder.mkdir(mode=0o700)
        feed.mkdir(mode=0o700)
        saved = feed / '.kit-abcdefgh'
        saved.write_bytes(b'keep')
        feed.chmod(0o755)
        self.assertEqual(self.preview()['state'], 'CONFLICT')
        feed.chmod(0o700)
        self.apply_plan()
        self.assertEqual(saved.read_bytes(), b'keep')
        (self.folder / m.RECORD).unlink()
        row = self.preview()
        self.assertEqual(row['state'], 'CONFLICT')
        self.assertIn('--remove', row['reason'])
        self.assertIn(m.RECORD, row['reason'])
        (self.root / m.kit.STATE / m.DB.CONFIG).unlink()
        self.assertIn('move', self.preview()['reason'])

    def test_cleanup_after_health_record(self):
        self.apply_plan()
        old = self.docker.image[0]
        self.release('next')

        def after_health(engine, previous, record):
            self.assertEqual(previous, old)
            self.assertEqual(m.record_at(self.folder, self.root)['state'], 'HEALTHY')

        with patch.object(m, 'discard_image', side_effect=after_health) as remove:
            self.apply_plan()
            remove.assert_called_once()

    def test_sweep(self):
        self.apply_plan()
        work = self.folder / 'tmp12345678'
        (work / 'src').mkdir(parents=True)
        (work / 'src/file').touch()
        link = self.folder / 'tmpabcdefgh'
        link.symlink_to(self.folder / 'feed')
        stray = self.folder / '.kit-abcd0123'
        stray.touch()
        stage = self.folder / 'bin/.kit-abcdefgh'
        stage.touch()
        keep = self.folder / 'bin/.kit-short'
        keep.touch()
        self.docker.running = False
        self.apply_plan()
        self.assertTrue(link.is_symlink() and keep.exists())
        directory = self.folder / '.kit-12345678'
        directory.mkdir()
        regular = self.folder / 'tmp00000000'
        regular.touch()
        other = self.folder / 'tmp87654321'
        other.mkdir()
        (other / 'unrelated').touch()
        stage.symlink_to(keep)
        m.sweep(self.folder)
        self.assertTrue(stage.is_symlink() and other.exists())
        stage.unlink()
        (self.folder / 'bin').rename(self.folder / 'saved')
        (self.folder / 'bin').symlink_to(self.folder / 'feed')
        marker = self.folder / 'feed/.kit-12345678'
        marker.touch()
        unrelated = self.folder / 'tmpshort'
        unrelated.mkdir()
        m.sweep(self.folder)
        self.assertTrue(marker.exists() and unrelated.exists() and directory.exists() and regular.exists())
        alias = self.home / 'alias'
        alias.symlink_to(self.folder / 'feed')
        context = alias / 'tmp12345678'
        context.mkdir()
        m.sweep(alias)
        self.assertTrue(context.exists() and marker.exists())
        for path in (work, stray, stage):
            self.assertFalse(path.exists())

    def test_status_limit(self):
        self.payload_size = 8 * 2**20
        self.assertTrue(m.healthy(self.ids))
        self.payload_size += 1
        self.assertFalse(m.healthy(self.ids))

    def test_preserve_images(self):
        self.apply_plan()
        record = m.record_at(self.folder, self.root)
        old = record['image']
        engine = m.archive.Engine(self.home, 'local', self.folder)
        with patch.object(engine, 'image') as inspect:
            m.discard_image(engine, '', record)
            m.discard_image(engine, old, record)
            inspect.assert_not_called()
        self.assertIn(old, self.docker.images)
        self.release('changed')
        self.ids = ['wrong']
        with self.assertRaisesRegex(m.Blocked, 'expected project ids'):
            self.apply_plan()
        self.assertIn(old, self.docker.images)
        self.docker.images[old] = old, '["not labels"]'
        m.discard_image(engine, old, m.record_at(self.folder, self.root))
        self.assertIn(old, self.docker.images)
        with patch.object(engine, 'image', return_value=None):
            m.discard_image(engine, old, m.record_at(self.folder, self.root))
        self.docker.images[old] = self.docker.image
        m.discard_image(engine, old, m.record_at(self.folder, self.root))
        self.assertIn(old, self.docker.images)
        self.docker.images[old] = old, json.dumps({m.LABEL: 'foreign'})
        m.discard_image(engine, old, m.record_at(self.folder, self.root))
        self.assertIn(old, self.docker.images)

    def test_rebuild(self):
        self.apply_plan()
        old = self.docker.image[0]
        self.release('next')
        self.apply_plan()
        self.assertNotIn(old, self.docker.images)
        self.docker.fault = 'cleanup'
        self.release('again')
        self.apply_plan()
        self.assertEqual(self.preview()['state'], 'PRESENT')
        self.assertEqual(self.docker.writes[-1][:2], ('image', 'rm'))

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
            failed = self.preview()
            self.assertEqual(failed['state'], 'CONFLICT')
            repair = 'docker --context local network rm ' + m.NAME if kind == 'network' else 'rename or remove'
            self.assertIn(repair, failed['reason'])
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

    def test_binary_link_and_directory_race(self):
        self.apply_plan()
        binary = self.folder / 'bin/factory-dashboard'
        binary.symlink_to(binary.rename(self.home / 'publisher'))
        self.assertEqual('OUTDATED', self.preview()['state'])
        binary.unlink()
        self.docker.running = False
        original = m.archive.write_json

        def change_mode(path, record):
            original(path, record)
            (self.folder / 'bin').chmod(0o755)

        with patch.object(m.archive, 'write_json', side_effect=change_mode):
            with self.assertRaisesRegex(m.Blocked, 'bin'):
                self.apply_plan()

    def test_engine(self):
        approved = dict(context='local', engine_id='engine')
        self.assertEqual(self.preview(engine_target=approved), self.preview())
        self.assertEqual('CONFLICT', self.preview(engine_target=dict(approved, engine_id='other'))['state'])
        self.apply_plan()
        self.assertEqual(self.preview(context='other')['state'], 'CONFLICT')
        self.assertEqual(self.preview(engine_target=dict(approved, context='archive', engine_id='other')), self.preview())
        self.docker.engine = 'another'
        changed = dict(approved, engine_id=self.docker.engine)
        self.assertEqual(self.preview(engine_target=changed)['state'], 'CONFLICT')
        self.assertEqual(self.preview(engine_target=changed), self.preview())
        self.assertIn('Switch back', self.preview()['reason'])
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
        self.docker.images[self.docker.image[0]] = self.docker.image[0], '{}'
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


class Cards(unittest.TestCase):
    def test_ids_and_limits(self):
        listed = [dict(name='First', root='/first', capabilities={}),
                  dict(name='Existing', root='/existing', capabilities={'dashboard':
                       dict(id='first', name='Original', aliases=[dict(id='first-2', task='check')])})]
        installs = [('Bad', '/a,b'), ('Quoted', '/a"b'), ('_FIRST', '/third'), ('___', '/dots'),
                    ('X' * 64, '/long'), ('x' * 64, '/long2')] + [('card%d' % i, '/work/%d' % i) for i in range(27)]
        rows, notes = m.detect.planned_cards(listed, installs, False)
        self.assertEqual(['first-3', 'first', 'first-4', 'project', 'x' * 63, 'x' * 61 + '-2'],
                         [cap['id'] for _, cap in rows[:6]])
        self.assertEqual(32, len(rows))
        self.assertEqual(3, len(notes))
        for name, note in zip(['Bad', 'Quoted', 'card26'], notes):
            self.assertIn(name, note)
        self.assertIn('32', notes[-1])
        self.assertEqual(rows, m.detect.planned_cards(listed, installs, False)[0])
        rows, notes = m.detect.planned_cards(listed, installs[2:3], True)
        self.assertEqual([('/existing', listed[1]['capabilities']['dashboard']),
                          ('/third', dict(id='first-3', name='_FIRST'))], rows)
        self.assertEqual(['dashboard off for First'], notes)
        self.assertEqual(rows, m.detect.planned_cards(listed + [dict(name='_FIRST', root='/third',
                         capabilities={'dashboard': rows[-1][1]})], [], True)[0])

    def test_install_target_and_pointer_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            folder = home / 'project'
            (folder / '.git').mkdir(parents=True)
            s = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit'))
            survey = s.s = m.detect.Survey(home, s.root, [], None)
            s.table, s.actions, s.reasons, s.left_out = {'notes': []}, [], [], []
            for module in ('kit', 'project list', 'dashboard'):
                survey.add(module, 'PRESENT', 'ready')
            cap = dict(id='alpha', name='Alpha')
            survey.cards = [(str(folder), cap)]
            s.add('install', 'install', [], 'Alpha', folder)
            install = s.actions[0]
            for state in ('WAITING_OWNER', 'CONFLICT'):
                survey.managed_dashboard = m.archive.row(state, 'engine')
                s.dashboard_actions()
                self.assertIsNone(install['target'])
                self.assertEqual([install], s.actions)
                with patch.object(s, 'project') as call:
                    s.do_install(install)
                    call.assert_called_once_with('install', folder, '--no-capture')
                if state == 'CONFLICT':
                    self.assertIn('conflict', s.row('dashboard')['action'])
            target = dict(context='chosen', ids=['alpha'])
            survey.managed_dashboard = m.archive.row('MISSING', 'build', 'ensure', target, ['needs network'])
            with patch.object(m.detect.interpreter_trust, 'drive_mount', return_value='drvfs'):
                s.dashboard_actions()
            self.assertIn('drive mount', ' '.join(s.table['notes']))
            self.assertEqual(cap, install['target'])
            self.assertEqual(['install', 'dashboard'], [a['kind'] for a in s.actions])
            self.assertIn('alpha', s.actions[-1]['what'])
            self.assertIn('needs network', s.actions[-1]['what'])
            self.assertIn('1 card (alpha)', s.actions[-1]['what'])
            self.assertIn('Stop reminder', s.actions[-1]['what'])
            with patch.object(s, 'project') as command:
                s.do_install(install)
                command.assert_called_once_with('install', folder, '--no-capture', '--dashboard-id', 'alpha', '--dashboard-name', 'Alpha')
            self.assertEqual(target, s.actions[1]['target'])
            s.actions = [install]
            s.reasons.append('instructions left out')
            s.left_out.append('instructions')
            install['target'] = None
            s.dashboard_actions()
            self.assertEqual(cap, install['target'])
            self.assertEqual(['install', 'dashboard', 'pointer'], [a['kind'] for a in s.actions])
            s.actions = [install]
            install['target'] = None
            with patch.object(s, 'ready', return_value=['kit']):
                s.dashboard_actions()
            self.assertIsNone(install['target'])
            self.assertEqual([install], s.actions)
            config = survey.state / m.DB.CONFIG
            config.parent.mkdir(parents=True)
            survey.doc = dict(projects=[dict(name='Alpha', root=str(folder), capabilities={})])
            (home / m.FOLDER).mkdir()
            (home / m.FOLDER / m.RECORD).touch()
            wanted = m.configuration(home / m.FOLDER, s.root)
            for cfg in (dict(wanted, feed='/other'), wanted, None, wanted):
                if cfg is None:
                    config.write_bytes(b'{')
                else:
                    m.archive.write_json(config, cfg)
                with patch.object(m, 'probe', return_value=m.archive.row('CONFLICT', 'engine')):
                    survey.dashboard({})
                self.assertEqual(cfg == wanted, survey.dashboard_configured)
                self.assertIn('dashboard off for Alpha', survey.notes)
                if cfg != wanted:
                    survey.cards = [(str(folder), cap)]
                    s.dashboard_actions()
                    self.assertIsNone(install['target'])
            survey.cards = [(str(folder), cap)]
            install['target'] = None
            survey.managed_dashboard = m.archive.row('OUTDATED', 'refresh', 'ensure', target)
            with patch.object(s, 'ready', return_value=['kit']):
                s.dashboard_actions()
            self.assertEqual(cap, install['target'])
            self.assertEqual([install], s.actions)
            install['target'] = None
            survey.managed_dashboard = m.archive.row('WAITING_OWNER', 'offline')
            s.dashboard_actions()
            self.assertEqual(cap, install['target'])
            self.assertEqual([install], s.actions)
            install['target'] = None
            survey.managed_dashboard = m.archive.row('CONFLICT', 'wrong engine')
            s.dashboard_actions()
            self.assertEqual(cap, install['target'])
            self.assertNotIn('create', s.row('dashboard')['action'])
            survey.managed_dashboard = m.archive.row('PRESENT', 'ok')
            install['target'] = None
            s.dashboard_actions()
            self.assertEqual(cap, install['target'])
            self.assertEqual([install], s.actions)
            s.actions = []
            s.restore()
            with patch.object(setup, 'dashboard_pointer', return_value='alpha'):
                s.dashboard_actions()
            self.assertEqual(['restore', 'pointer'], [a['kind'] for a in s.actions])
            self.assertEqual('alpha', s.actions[1]['target'])
            s.actions = []
            s.add('install', 'skipped', [], 'Invalid', home / 'bad,path')
            s.add('enable', 'capture', [], 'Alpha', folder)
            with patch.object(setup, 'dashboard_pointer', return_value='alpha'):
                s.dashboard_actions()
            self.assertEqual([None, None], [a['target'] for a in s.actions])
            self.assertEqual(['install', 'enable'], [a['kind'] for a in s.actions])
            s.actions = []
            with patch.object(m.detect.interpreter_trust, 'drive_mount', return_value=None):
                s.dashboard_actions()
                self.assertEqual('pointer', s.actions[0]['kind'])
                self.assertIn('project install', s.actions[0]['what'])
                with patch.object(setup.detect, 'render', return_value=''):
                    rendered = setup.render(dict(reasons=[], status='NOOP', done=[s.public(s.actions[0])]))
                self.assertIn('project [Alpha]', rendered)
                with patch.object(s, 'project') as command:
                    s.do_pointer(s.actions.pop())
                    command.assert_called_once_with('install', folder)
                self.assertIn('project install', s.run_notes[-1])
                s.dashboard_actions()
                self.assertEqual([], s.actions)
                s.pointer_attempts.clear()
                with patch.object(setup, 'dashboard_pointer', return_value='wrong'):
                    s.dashboard_actions()
                self.assertEqual('pointer', s.actions.pop()['kind'])
                with patch.object(setup, 'dashboard_pointer', return_value=cap['id']):
                    s.dashboard_actions()
                self.assertFalse(s.actions)
                folder.rename(home / 'gone')
                s.dashboard_actions()
                self.assertFalse(s.actions)
                self.assertIn('missing', s.table['notes'][-1])

    def test_survey_approval_and_unmanaged_traces(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            s = m.detect.Survey(home, home / 'kit', [], None)
            s.own_archive = dict(target=dict(context='same', engine_id='one', endpoint='unix:///x'))
            s.state.mkdir(parents=True)
            (s.state / m.DB.GENERATED).touch()
            s.doc = dict(projects=[dict(name='Alpha', root='/alpha', capabilities={})])
            facts = dict(contexts=[])
            with patch.object(m.detect, 'port_problem', return_value=None), patch.object(m, 'probe', return_value=m.archive.row(
                    'MISSING', 'ready')) as probe:
                s.dashboard(facts, [('Beta', '/beta')])
                self.assertEqual(s.own_archive['target'], probe.call_args.args[-1])
                self.assertEqual(['alpha', 'beta'], [cap['id'] for _, cap in s.cards])
                s.dashboard(facts, [('Invalid', '/a,b')])
                self.assertIn('no dashboard card for Invalid', ' '.join(s.notes))
                self.assertNotIn('not searched', ' '.join(s.notes))
                self.assertNotIn('--no-dashboard', s.rows[-1]['action'])
                probe.return_value = m.archive.row('WAITING_OWNER', 'offline')
                s.dashboard(facts)
                self.assertIn('--no-dashboard', s.rows[-1]['action'])
                probe.return_value = m.archive.row('MISSING', 'empty')
                s.doc = None
                s.dashboard(facts)
                self.assertEqual('none', s.rows[-1]['action'])
                probe.return_value = m.archive.row('STOPPED', 'empty', 'remove', dict(ids=[], context='local'))
                s.dashboard(facts)
                self.assertIn('remove', s.rows[-1]['action'])
                probe.reset_mock()
                s.doc = dict(projects=[dict(name='Alpha', root='/alpha', capabilities={})])
                s.dashboard(facts)
                (s.state / m.projects.REMINDER_REG).touch()
                s.dashboard(facts)
                self.assertEqual('CONFLICT', s.rows[-1]['state'])
                self.assertEqual(1, probe.call_count)
                folder = home / m.FOLDER
                folder.mkdir()
                (folder / m.RECORD).touch()
                s.dashboard(facts)
                self.assertEqual(2, probe.call_count)
                self.assertIsNone(probe.call_args.args[-1])
                s.own_archive = None
                with patch.object(m.archive, 'read_record', return_value={'context': 'recorded'}) as read:
                    s.dashboard(facts)
                    self.assertIsNone(probe.call_args.args[-1])
                    read.assert_not_called()
                    (folder / m.RECORD).unlink()
                    (s.state / m.projects.REMINDER_REG).unlink()
                    s.dashboard(facts)
                    self.assertEqual({'context': 'recorded'}, probe.call_args.args[-1])
                    read.assert_called_once()
                probe.return_value = m.archive.row('MISSING', 'ready', 'ensure')
                s.dashboard(dict(contexts=[dict(name='silent', answered=False, dashboards=[]),
                                          dict(name='awake', answered=True, dashboards=[])]))
                self.assertIn('silent', s.notes[-2])
                self.assertNotIn('awake', s.notes[-2])
                for recorded, step, contexts in ((False, 'ensure', []), (False, None, ['silent']), (True, 'ensure', ['silent'])):
                    s.notes.clear()
                    if recorded:
                        (folder / m.RECORD).touch()
                    probe.return_value = m.archive.row('MISSING', 'ready', step)
                    s.dashboard(dict(contexts=[dict(name=n, answered=False, dashboards=[]) for n in contexts]))
                    self.assertFalse(any('not searched' in note for note in s.notes))
                (folder / m.RECORD).unlink()
                with patch.object(m.detect, 'port_problem', return_value='in use'):
                    s.dashboard(facts)
                    self.assertEqual('CONFLICT', s.rows[-1]['state'])
                before = probe.call_count
                s.dashboard({'contexts': [dict(name='other', dashboards=['external'])]})
                self.assertEqual(before, probe.call_count)
                self.assertEqual('CONFLICT', s.rows[-1]['state'])

    def test_unmanaged_and_broken(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            s = m.detect.Survey(home, home / 'kit', [], None)
            s.state.mkdir(parents=True)
            m.archive.write_json(s.state / m.DB.CONFIG,
                                 dict(schema=2, binary='/usr/bin/local', projects=str(s.state / m.DB.GENERATED), feed='/custom/feed'))
            with patch.object(m, 'choose') as choose, patch.object(m.archive, 'read_record') as read:
                s.dashboard({})
                self.assertEqual('PRESENT', s.rows[-1]['state'])
                (s.state / m.DB.GENERATED).write_bytes(b'edited')
                with self.assertRaisesRegex(m.projects.Blocked, 'Delete.*dashboard-projects.json.*setup'):
                    s.dashboard({})
                self.assertIsNone(s.managed_dashboard)
                choose.assert_not_called()
                read.assert_not_called()
            s.doc_error = 'unreadable'
            s.dashboard({})
            self.assertEqual('CONFLICT', s.rows[-1]['state'])
            self.assertIsNone(s.managed_dashboard)
            folder = home / m.FOLDER
            folder.mkdir()
            (folder / m.RECORD).touch()
            s.dashboard({})
            self.assertEqual('CONFLICT', s.managed_dashboard['state'])

    def test_remote_message(self):
        with patch.object(m.archive, 'endpoints', return_value={'foreign': 'ssh://other'}):
            with self.assertRaises(m.Blocked) as refusal:
                m.archive.open_engine(Path('/home'), dict(context='foreign'), Path('/dashboard'))
            self.assertIn('foreign', str(refusal.exception))
            self.assertNotIn('archive', str(refusal.exception))
            self.assertIn('not on this machine', str(refusal.exception))
        with patch.object(m.archive, 'endpoints', return_value={'local': 'unix:///docker.sock'}), patch.object(m.archive, 'Engine') as cls:
            cls.return_value.info.return_value = dict(id='one')
            self.assertEqual(cls.return_value, m.archive.open_engine(Path('/home'),
                             dict(context='local', endpoint='unix:///docker.sock', engine_id='one'), Path('/dashboard')))

    def test_first_project_and_last_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            s = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit', capture=[], new_archive=False))
            survey = s.s = m.detect.Survey(home, s.root, [], None)
            s.actions, s.reasons, s.left_out = [], [], []
            for module in ('kit', 'python pin', 'archive', 'capture worker'):
                survey.add(module, 'PRESENT', 'ready')
            survey.add('project list', 'MISSING', 'empty')
            survey.add('dashboard', 'MISSING', 'empty')
            target = dict(ids=[], context='default')
            survey.managed_dashboard = m.archive.row('MISSING', 'empty')
            s.dashboard_actions()
            self.assertFalse(s.actions)
            self.assertFalse(s.waiting())
            survey.managed_dashboard = m.archive.row('STOPPED', 'empty', 'remove', target)
            s.dashboard_actions()
            self.assertEqual(['dashboard'], [a['kind'] for a in s.actions])
            self.assertIn('remove', s.actions[-1]['what'])
            self.assertIsNotNone(s.unsettled(s.actions[0]))
            survey.managed_dashboard = m.archive.row('STOPPED', 'empty')
            self.assertIsNone(s.unsettled(s.actions[0]))
            self.assertFalse(s.waiting())
            self.assertIsNotNone(s.unsettled(dict(s.actions[0], target=dict(ids=['a']))))
            survey.rows[-1]['state'] = 'CONFLICT'
            survey.managed_dashboard = m.archive.row('CONFLICT', 'record')
            self.assertIn('dashboard', ' '.join(s.waiting()))
            for state in ('WAITING_OWNER', 'CONFLICT', 'PARTIAL', 'STOPPED', 'OUTDATED'):
                survey.rows[-1]['state'] = state
                survey.managed_dashboard = m.archive.row(state, 'fix')
                survey.cards = [('/work', dict(id='work', name='Work'))]
                self.assertIn('dashboard', ' '.join(s.waiting()))
            survey.managed_dashboard = None
            self.assertFalse(s.waiting())

    def test_survey_switch_and_dependencies(self):
        home = Path('/owner')
        args = SimpleNamespace(home=home, kit=home / 'kit', capture=[], new_archive=False, project=[], context=None, python=None,
                               archive_port=None, no_dashboard=True)
        s = setup.Setup(args)
        survey = m.detect.Survey(home, s.root, [], None)
        survey.add('kit', 'CONFLICT', 'unavailable')
        survey.add('project list', 'PRESENT', 'present')
        with patch.object(m.detect, 'Survey', return_value=survey), patch.object(survey, 'run', return_value={'notes': []}) as run, \
                patch.object(survey, 'dashboard') as probe, patch.object(s, 'plan') as plan:
            def install():
                s.add('install', 'first', [], 'One', home / 'one')
                return True

            plan.return_value = True
            s.look()
            run.assert_called_once_with(defer_dashboard=True)
            self.assertFalse(s.table['notes'])
            survey.rows.pop()
            plan.side_effect = install
            s.look()
            self.assertIn('--dashboard-id', ' '.join(s.table['notes']))
            probe.assert_not_called()
            self.assertEqual('OFF', s.state('dashboard'))
            args.no_dashboard = False
            survey.rows.pop()
            s.look()
            probe.assert_called_once_with(None, [('One', str(home / 'one'))])
            survey.add('dashboard', 'MISSING', 'build')
            survey.cards = [(str(home / 'one'), dict(id='a', name='A'))]
            survey.managed_dashboard = m.archive.row('MISSING', 'ready', 'ensure', dict(ids=['a'], context='local'))
            s.dashboard_actions()
            self.assertIn('kit', s.row('dashboard')['action'])
            self.assertIsNone(s.actions[0]['target'])
            self.assertEqual(['install'], [a['kind'] for a in s.actions])
            survey.rows[0]['state'] = 'PRESENT'
            survey.add('python pin', 'PRESENT', 'ready')
            plan.side_effect = None
            plan.return_value = False
            s.look()
            self.assertFalse(s.actions)
            self.assertIn('blockers', s.row('dashboard')['action'])
            self.assertNotIn('create', s.row('dashboard')['action'])

            def leave_out():
                s.reasons.append('other module left out')
                s.left_out.append('instructions')
                return True

            plan.side_effect = leave_out
            s.look()
            self.assertEqual(['dashboard'], [a['kind'] for a in s.actions])
            self.assertIn('restores cards', ' '.join(s.table['notes']))
            self.assertIn('--no-dashboard', s.actions[0]['what'])
            survey.notes.clear()
            survey.dashboard_configured = True
            s.look()
            self.assertNotIn('register', s.actions[0]['what'])
            self.assertNotIn('restores cards', ' '.join(s.table['notes']))
            plan.side_effect = ValueError('bad registration')
            s.look()
            self.assertEqual([], s.actions)
            self.assertIn('bad registration', s.reasons[0])

    def test_global_and_partial_stops(self):
        home = Path('/owner')
        s = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit'))
        s.s = m.detect.Survey(home, s.root, [], None)
        s.s.add('python pin', 'PRESENT', 'ready')
        s.s.interpreter = '/python'
        s.actions, s.reasons = [], ['instructions left out']
        with patch.object(s, 'base_problem', return_value=None), patch.object(setup.host, 'load_run', return_value=None), \
                patch.object(s, 'phase1_actions') as first, patch.object(s, 'archive_actions'), patch.object(s, 'project_actions'):
            first.return_value = False
            self.assertFalse(s.plan())
            first.return_value = True
            self.assertTrue(s.plan())
            s.s.own_archive = dict(refused='unsafe')
            self.assertFalse(s.plan())

    def test_pointer_refusal_is_only_a_note(self):
        home = Path('/owner')
        s = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit', apply=True, exclusive_window=True, preview_id='approved'))
        s.table, s.actions, s.reasons = {'notes': []}, [], []
        s.add('pointer', 'refresh', [], 'One', home / 'one', 'one')

        def look():
            if s.pointer_attempts:
                s.actions = []
            return s.actions

        with patch.object(s, 'look', side_effect=look), patch.object(s, 'identify', return_value='approved'), \
                patch.object(s, 'waiting', return_value=[]), patch.object(s, 'project', side_effect=setup.Stop('refused')):
            result, code = s.run()
        self.assertEqual((0, 'NOOP', []), (code, result['status'], result['done']))
        self.assertIn('refused', ' '.join(result['notes']))
        s.pointer_attempts.clear()
        s.add('pointer', 'refresh', [], 'One', home / 'one', 'one')
        with patch.object(s, 'look', side_effect=look), patch.object(s, 'identify', return_value='approved'), \
                patch.object(s, 'waiting', return_value=[]), patch.object(s, 'project'), \
                patch.object(setup, 'dashboard_pointer', return_value='one'):
            result, code = s.run()
        self.assertEqual((0, 'APPLIED', ['pointer']), (code, result['status'], [a['kind'] for a in result['done']]))

    def test_guarded_import_and_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            s = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit'))
            s.s = m.detect.Survey(home, s.root, [], None)
            s.s.cards = [('/repo', dict(id='a', name='A'))]
            (home / m.FOLDER).mkdir(mode=0o700)
            calls = []

            def run(argv, home, env):
                calls.append(argv[2])
                self.assertIn('--apply', argv)
                if argv[2] == 'dashboard-import':
                    src = Path(argv[argv.index('--from') + 1])
                    self.assertEqual(src.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(src.read_bytes(), m.DB.generated_bytes(s.s.cards))
                    return 0, dict(status='APPLIED')
                self.assertEqual(str(home), str(argv[argv.index('--home') + 1]))
                return 1, dict(status='BLOCKED', reason='fixture refusal')

            def ensure(home, root, release, entries, target, configure):
                configure(['--binary', 'binary'])

            with patch.object(setup.host, 'run_child', run), patch.object(s, 'release'), patch.object(m, 'ensure', ensure):
                with self.assertRaisesRegex(setup.Stop, 'project dashboard: fixture refusal'):
                    s.do_dashboard(dict(target={}))
                self.assertEqual(['dashboard-import', 'dashboard'], calls)
                self.assertFalse(list((home / m.FOLDER).iterdir()))
                with patch.object(m.kit, 'regular', return_value=m.DB.generated_bytes(s.s.cards)):
                    with self.assertRaisesRegex(setup.Stop, 'project dashboard: fixture refusal'):
                        s.do_dashboard(dict(target={}))
                self.assertEqual(['dashboard-import', 'dashboard', 'dashboard'], calls)
                with patch.object(m.projects, 'private_json', return_value={'schema': 2}):
                    with self.assertRaisesRegex(setup.Stop, 'project dashboard: fixture refusal'):
                        s.do_dashboard(dict(target={}))
                calls.clear()
                s.docker = 'stale'
                with patch.object(m.projects, 'private_json', return_value=m.configuration(home / m.FOLDER, s.root)):
                    s.do_dashboard(dict(target={}))
                self.assertIsNone(s.docker)
                self.assertEqual(['dashboard-import'], calls)
                with patch.object(setup.host, 'run_child', return_value=(0, dict(status='APPLIED'))), \
                        patch.object(setup.detect, 'exists', return_value=False) as exists:
                    def register(argv, *args):
                        if argv[2] == 'dashboard':
                            exists.return_value = True
                        return 0, dict(status='APPLIED')

                    s.do_dashboard(dict(target={}))
                    self.assertFalse(s.run_notes)
                    with patch.object(setup.host, 'run_child', side_effect=register):
                        s.do_dashboard(dict(target={}))
                        s.do_dashboard(dict(target={}))
                    self.assertEqual(1, len(s.run_notes))
                    self.assertIn('Codex', s.run_notes[0])

    def test_manual_restart_and_no_reminder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with patch.object(m.projects.DB, 'load_config', return_value={'schema': 2}):
                self.assertIn('setup', m.projects.dashboard_restart(root))
            with patch.object(m.projects.DB, 'load_config', return_value={'schema': 1}):
                self.assertIn('restart', m.projects.dashboard_restart(root))
            args = SimpleNamespace(remove=False, no_reminder=True, python=None, python_undo=None,
                                   binary=None, source='source', go=None, projects='projects', feed='feed', apply=False)
            with patch.object(m.DB, 'build_config', return_value={}), patch.object(m.DB, 'validate_projects', return_value=[]), \
                    patch.object(m.projects, 'reminder_plan', return_value=({}, [], None)):
                self.assertIn('publish', m.projects.dashboard(root, args)['effect'])


if __name__ == '__main__':
    unittest.main()
