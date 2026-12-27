"""Backup CLI against docker_fake.py. No socket or Docker daemon is required."""
import hashlib
import importlib.util
import json
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tarfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('backup_fixture', Path(__file__).with_name('test_archive_init.py'))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)

CLI = """
import sys
sys.path.insert(0, sys.argv.pop(1))
import archive_init as m
m.detect.EXTRA_BIN = ()
m.host.on_drive = lambda places: []
import json, pathlib
import archive_backup as backup
if 'full' in sys.argv:
    sys.argv.remove('full')
    def fail(source, path):
        with source, path.open('wb') as out:
            out.write(source.read(1024))
            raise OSError(28, 'disk full')
    backup.copy_file = fail
m.WAIT = 0
def health(folder, port):
    state = json.loads((folder.parents[1] / 'fake/state.json').read_text())
    services = state['engines']['engine-1']['containers']
    if any(services.get(m.named(service), {}).get('state') != 'running' for service in m.SERVICES):
        return 'silent', 'archive is stopped'
m.answer = health
sys.exit(m.host.main())
"""


class Backup(unittest.TestCase):
    def setUp(self):
        with patch.object(fixture, 'free_port', return_value=18900):
            w = self.w = fixture.World()
        self.addCleanup(w.close)
        w.edit(lambda s: s.update(deaf=True))
        driver = fixture.DRIVER.replace('count = 0', 'm.port_problem = lambda port: None\nm.answer = lambda folder, port: None\ncount = 0')
        with patch.object(fixture, 'DRIVER', driver):
            out = w.run()
        self.assertEqual((out['error'], w.problems()), (None, []), out['probes'])
        self.ids = {n: w.engine['containers'][fixture.P + '-' + n]['id'] for n in ('factory', 'mongo', 'postgres')}
        self.dest = w.base / 'sets'
        self.dest.mkdir(mode=0o700)
        self.before = w.calls()

    def cli(self, *args, code=0, full=False):
        w = self.w
        r = subprocess.run([sys.executable, '-B', '-c', CLI, str(fixture.REPO / 'tools'), 'backup', '--home', str(w.home),
                            '--kit', str(w.kit), '--to', str(self.dest), '--json', *args, *(['full'] if full else [])],
                           capture_output=True, text=True,
                           env={'PATH': str(w.base / 'bin'), 'HOME': str(w.home)}, timeout=120)
        self.assertEqual((r.returncode, r.stderr), (code, ''), r.stdout)
        output = r.stdout + r.stderr + (w.fake / 'calls').read_text()
        for secret in w.secrets():
            self.assertNotIn(secret, output)
        return json.loads(r.stdout)

    def apply(self, plan, code=0):
        return self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', code=code)

    def test_set(self):
        w = self.w
        (w.folder / 'search/key').write_bytes(b'private')
        (w.folder / 'search/key').chmod(0o600)
        binary = {'hex': 'ff0001', 'owner': [8, 9], 'mode': 0o640, 'copies': 1000000}
        w.edit_engine(lambda e: e['volumes'][fixture.P + '-state']['files'].update(binary=binary))
        plan = self.cli()
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertFalse(any(cmd in ('stop', 'rm', 'create') for cmd, _ in w.calls()[len(self.before):]))
        self.assertEqual(len(plan['volumes']), 6)
        result = self.apply(plan)
        folder = Path(result['path'])
        manifest = json.loads((folder / 'set.json').read_text())
        self.assertEqual(manifest['clean_stop'], 'observed')
        self.assertEqual(result['restart'], 'started')
        self.assertEqual((folder / 'search/key').read_bytes(), b'private')
        self.assertEqual(set(p.name for p in folder.iterdir()), fixture.FILES - {'lock', 'logs', 'buildx'} | {'volumes', 'set.json'})
        for p in [folder, *folder.rglob('*')]:
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700 if p.is_dir() else 0o600)
            if p.is_file() and p.name != 'set.json':
                self.assertEqual(manifest['files'][str(p.relative_to(folder))],
                                 {'size': p.stat().st_size, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()})
        with tarfile.open(folder / 'volumes/state.tar') as tar:
            self.assertEqual(tar.extractfile('binary').read(3), b'\xff\x00\x01')
            self.assertEqual(tar.getmember('binary').size, 3000000)
            self.assertEqual(tar.getmember('.').uid, 999)
            self.assertEqual((tar.getmember('binary').uid, tar.getmember('binary').mode), (8, 0o640))
        self.assertEqual(w.problems(), [])
        self.assertEqual([argv[-1] for command, argv in w.calls() if command == 'stop'],
                         [self.ids[s] for s in ('factory', 'mongo', 'postgres')])

    def test_refuse_restore(self):
        w = self.w
        initial = w.record()
        for state in ('FILLING', 'FILLED'):
            record = dict(initial, state=state, restore='a' * 32)
            (w.folder / 'archive-init.json').write_text(json.dumps(record))
            for do in ('probe', 'start', 'finish', 'create', 'configure'):
                out = w.run(do)
                self.assertIn('restore', out['error'] or out['probes'][0]['reason'])
            self.assertIn('restore', self.cli(code=1)['reason'])
            self.assertEqual(w.record(), record)
            for invalid in (dict(record, restore='short'), dict(record, state='HEALTHY'), dict(record, state='STARTED'),
                            {k: v for k, v in record.items() if k != 'restore'}):
                (w.folder / 'archive-init.json').write_text(json.dumps(invalid))
                self.assertIn('not a record', w.run('probe')['probes'][0]['reason'])

    def test_failures_restart(self):
        w = self.w
        plan = self.cli()
        result = self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', code=1, full=True)
        self.assertEqual(result['restart'], 'started')
        self.assertFalse(list(self.dest.iterdir()))
        plan = self.cli()
        for changes in ({'ran': [' cp ', fixture.P + '-mongo']}, {'exit': 137}, {'oom': True}, {'fail': ['cp ' + fixture.P + '-seed:']},
                        {'fail': ['stop --time']}, {'interrupt': [' cp ', signal.SIGTERM]},
                        {'interrupt': [' stop ', signal.SIGHUP]}, {'interrupt': [' create ', signal.SIGINT]}):
            with self.subTest(changes=changes):
                w.edit(lambda s: s.update({'exit': 1, 'oom': False, 'fail': [], 'interrupt': None, 'ran': None, **changes}))
                result = self.apply(plan, code=1)
                self.assertEqual((result['backup'], result['restart']), ('failed', 'started'))
                self.assertEqual(list(self.dest.iterdir()), [])
                self.assertEqual(w.problems(), [])
                plan = self.cli()

    def test_restart_failure_keeps_set(self):
        w = self.w
        plan = self.cli()
        w.edit(lambda s: s.update(fail=['compose -']))
        result = self.apply(plan, code=1)
        self.assertEqual((result['backup'], result['restart']), ('complete', 'failed'))
        self.assertIn('setup', result['restart_reason'])
        self.assertTrue((Path(result['path']) / 'set.json').exists())
        w.edit(lambda s: s.update(fail=[]))
        plan = self.cli()
        second = self.apply(plan)
        self.assertEqual(second['restart'], 'not needed')
        self.assertEqual(json.loads((Path(second['path']) / 'set.json').read_text())['clean_stop'], 'not observed')
        self.assertEqual(len(list(self.dest.iterdir())), 2)

    def test_before_stop(self):
        w = self.w
        plan = self.cli()
        original = w.read()
        self.apply(dict(plan, preview_id='stale'), code=1)
        self.cli('--apply', '--preview-id', plan['preview_id'], code=1)
        path = w.folder / 'archive-init.json'
        record = w.record()
        path.unlink()
        self.cli(code=1)
        for wrong in (dict(record, state='STARTED'), dict(record, kit=str(w.base))):
            path.write_text(json.dumps(wrong))
            path.chmod(0o600)
            self.cli(code=1)
        path.write_text(json.dumps(record))
        w.edit_engine(lambda e: e['volumes'].pop(next(iter(e['volumes']))))
        self.apply(plan, code=1)
        w.write(original)
        good = self.dest
        for bad in (Path('relative'), self.dest / 'absent', w.folder, w.kit, w.base / 'link'):
            if bad.name == 'link':
                bad.symlink_to(good)
            self.dest = bad
            self.cli(code=1)
        self.dest = good
        (w.folder / 'search/link').symlink_to(w.folder / 'operator.json')
        self.cli(code=1)
        (w.folder / 'search/link').unlink()
        w.edit(lambda s: s.update(df='\n'.join('%s 1 999TB' % n for n in fixture.VOLUMES)))
        self.assertIn('free', self.apply(plan, code=1)['reason'])
        w.write(original)
        w.edit_engine(lambda e: e['info'].__setitem__(2, 'different'))
        self.apply(plan, code=1)
        w.write(original)
        w.edit_engine(lambda e: e['containers'][fixture.P + '-mongo']['labels'].clear())
        self.apply(plan, code=1)
        w.write(original)
        for mode in (0o755, 0o500):
            self.dest.chmod(mode)
            self.apply(plan, code=1)
        self.dest.chmod(0o700)
        (self.dest / '.git').touch()
        self.cli(code=1)
        (self.dest / '.git').unlink()
        old = self.dest / 'ai-factory-archive-old.partial'
        old.mkdir()
        w.edit(lambda s: s.update(df='unknown'))
        notes = ' '.join(self.cli()['notes'])
        self.assertIn('unknown', notes)
        self.assertIn('.partial', notes)
        self.assertTrue(old.is_dir())
        w.write(original)
        tag = w.record()['images']['server']['tag']
        w.edit_engine(lambda e: e['images'][tag]['labels'].clear())
        self.apply(plan, code=1)
        w.write(original)
        w.edit_engine(lambda e: e['containers'].update({fixture.P + '-seed': dict(e['containers'][fixture.P + '-mongo'], labels={})}))
        self.apply(plan, code=1)
        w.write(original)
        for ref in list(w.engine['images']):
            w.edit_engine(lambda e: e['images'][ref].update(arch='wrong'))
            self.apply(plan, code=1)
            w.write(original)
            w.edit_engine(lambda e: e['images'].pop(ref))
            self.assertIn('docker', self.apply(plan, code=1)['reason'])
            w.write(original)
        for vol in list(w.engine['volumes']):
            w.edit_engine(lambda e: e['volumes'][vol]['labels'].clear())
            self.apply(plan, code=1)
            w.write(original)
        w.edit_engine(lambda e: e['containers'].update(other=dict(e['containers'][fixture.P + '-mongo'], id='other', labels={})))
        self.assertIn('volume', self.apply(plan, code=1)['reason'])
        self.assertFalse(any(cmd == 'stop' for cmd, _ in w.calls()))

    def test_one_stopped(self):
        self.w.edit_engine(lambda e: e['containers'][fixture.P + '-mongo'].update(state='exited', exit=137))
        result = self.apply(self.cli())
        self.assertEqual(self.w.engine['containers'][fixture.P + '-mongo']['state'], 'exited')
        self.assertEqual(self.w.engine['containers'][fixture.P + '-factory']['state'], 'running')
        self.assertEqual(json.loads((Path(result['path']) / 'set.json').read_text())['clean_stop'], 'not observed')

    def test_absent(self):
        self.w.down()
        result = self.apply(self.cli())
        self.assertEqual(self.w.engine['containers'], {})
        self.assertEqual(result['restart'], 'not needed')

