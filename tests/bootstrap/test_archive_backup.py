"""Backup CLI against docker_fake.py. No socket or Docker daemon is required."""
import hashlib
import importlib.util
import json
from pathlib import Path
import signal
import shutil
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
if 'interrupt' in sys.argv:
    sys.argv.remove('interrupt')
    def interrupt(*args):
        raise KeyboardInterrupt
    backup.add_missing = interrupt
if 'publish' in sys.argv:
    sys.argv.remove('publish')
    def publish(stage, target):
        import os, signal, stat
        assert stage.is_file() and stage.name.startswith('.kit-')
        assert stat.S_IMODE(stage.stat().st_mode) == 0o600
        assert not target.exists()
        m.kit.rename_exclusive_original(stage, target)
        os.kill(os.getpid(), signal.SIGKILL)
    m.kit.rename_exclusive_original = m.kit.rename_exclusive
    m.kit.rename_exclusive = publish
if 'race' in sys.argv:
    sys.argv.remove('race')
    real = m.remove_seed
    def race(engine, record, **kwargs):
        path = engine.folder.parents[1] / 'fake/state.json'
        state = json.loads(path.read_text())
        objects = state['engines']['engine-1']
        if record['state'] == 'FILLING' and m.named('seed') in objects['containers']:
            del objects['containers'][m.named('seed')]['labels'][m.LABEL]
        elif record['state'] == 'FILLING':
            next(iter(objects['volumes'].values()))['labels'].clear()
        else:
            objects['containers'][m.named('seed')]['labels'].clear()
        path.write_text(json.dumps(state))
        real(engine, record, **kwargs)
    m.remove_seed = race
if 'full' in sys.argv:
    sys.argv.remove('full')
    def fail(source, path):
        with source, path.open('wb') as out:
            out.write(source.read(1024))
            raise OSError(28, 'disk full')
    backup.copy_file = fail
m.WAIT = 0
m.port_problem = lambda port: None
def health(folder, port):
    state = json.loads((folder.parents[1] / 'fake/state.json').read_text())
    record = json.loads((folder / m.RECORD).read_text())
    services = state['engines'][record['engine_id']]['containers']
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

    def cli(self, *args, code=0, full=False, busy=False):
        w = self.w
        restoring = hasattr(self, 'source')
        verb, flag, path = ('restore', '--from', self.source) if restoring else ('backup', '--to', self.dest)
        script = CLI.replace('lambda port: None', "lambda port: 'port occupied'") if busy else CLI
        r = subprocess.run([sys.executable, '-B', '-c', script, str(fixture.REPO / 'tools'), verb, '--home', str(w.home),
                            '--kit', str(w.kit), flag, str(path), '--json', *args, *(['full'] if full else [])],
                           capture_output=True, text=True, start_new_session=True,
                           env={'PATH': str(w.base / 'bin'), 'HOME': str(w.home)}, timeout=120)
        if code == -signal.SIGKILL:
            self.assertEqual(r.returncode, code, r.stderr)
            return
        self.assertEqual((r.returncode, r.stderr), (code, ''), r.stdout)
        output = r.stdout + r.stderr + (w.fake / 'calls').read_text()
        for secret in (self.saved_secrets if restoring else w.secrets()):
            self.assertNotIn(secret, output)
        return json.loads(r.stdout)

    def apply(self, plan, code=0):
        return self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', code=code)

    def test_set(self):
        w = self.w
        (w.folder / 'search/key').write_bytes(b'private')
        (w.folder / 'search/key').chmod(0o600)
        queue = w.folder / 'capture/capture-queue'
        queue.mkdir(mode=0o700)
        (queue / 'turn').touch(mode=0o600)
        (w.folder / 'capture/a.status.jsonl').touch(mode=0o600)
        (w.folder / 'search/.kit-private').touch(mode=0o600)
        binary = {'hex': 'ff0001', 'owner': [8, 9], 'mode': 0o640, 'copies': 1000000}
        w.edit_engine(lambda e: e['volumes'][fixture.P + '-state']['files'].update(binary=binary))
        plan = self.cli()
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertFalse(any(cmd in ('stop', 'rm', 'create') for cmd, _ in w.calls()[len(self.before):]))
        self.assertEqual(len(plan['volumes']), 6)
        result = self.apply(plan)
        folder = Path(result['path'])
        manifest = json.loads((folder / 'set.json').read_text())
        for part in ('capture/capture-queue', 'capture/a.status.jsonl', 'search/.kit-private'):
            self.assertFalse((folder / part).exists(), part)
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

    def test_disk_full_during_volume_copy(self):
        # Exceed the pipe capacity so Docker also fails when the copier stops reading.
        def large_volume(engine):
            files = engine['volumes'][fixture.P + '-state']['files']
            files['large'] = {'hex': 'ff', 'copies': 4000000}
        self.w.edit_engine(large_volume)
        plan = self.cli()
        result = self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', code=1, full=True)
        self.assert_failed_and_restarted(result)
        self.assertEqual(result['reason'], 'disk full')

    def test_docker_copy_failure(self):
        plan = self.cli()
        self.w.edit(lambda s: s.update(fail=['cp -a ' + fixture.P + '-seed:']))
        result = self.apply(plan, code=1)
        self.assert_failed_and_restarted(result)
        self.assertIn('docker cp failed', result['reason'])

    def test_failures_restart(self):
        w = self.w
        plan = self.cli()
        result = self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', code=1, full=True)
        self.assertEqual(result['restart'], 'started')
        self.assertFalse(list(self.dest.iterdir()))
        plan = self.cli()
        for changes in ({'ran': [' cp ', fixture.P + '-mongo']}, {'exit': 137}, {'oom': True},
                        {'fail': ['stop --time']}, {'interrupt': [' cp ', signal.SIGTERM]},
                        {'interrupt': [' stop ', signal.SIGHUP]}, {'interrupt': [' create ', signal.SIGINT]}):
            with self.subTest(changes=changes):
                w.edit(lambda s: s.update({'exit': 1, 'oom': False, 'fail': [], 'interrupt': None, 'ran': None, **changes}))
                result = self.apply(plan, code=1)
                self.assertEqual((result['backup'], result['restart']), ('failed', 'started'))
                self.assertEqual(list(self.dest.iterdir()), [])
                self.assertEqual(w.problems(), [])
                plan = self.cli()

    def assert_failed_and_restarted(self, result):
        self.assertEqual((result['backup'], result['restart']), ('failed', 'started'))
        for service in self.ids:
            self.assertEqual(self.w.engine['containers'][fixture.P + '-' + service]['state'], 'running')
        self.assertFalse(list(self.dest.iterdir()))

    def test_terminal_interrupt_waits_for_stop(self):
        self.w.edit(lambda s: s.update(interrupt_group=True))
        result = self.apply(self.cli(), code=1)
        self.assertTrue(self.w.read().get('stop_finished'))
        self.assertEqual(result['reason'], 'interrupted by SIGINT')
        self.assert_failed_and_restarted(result)

    def test_incomplete_volume(self):
        for changes in (dict(omit_marker='operator.json'), dict(cut_tar=True, omit_marker=None)):
            with self.subTest(changes=changes):
                self.w.edit(lambda s: s.update(changes))
                result = self.apply(self.cli(), code=1)
                self.assert_failed_and_restarted(result)
                self.assertIn('tar', result['reason'])
                if changes.get('omit_marker'):
                    self.assertIn(changes['omit_marker'], result['reason'])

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
        compose = w.folder / 'compose.json'
        original_model = compose.read_text()
        model = json.loads(original_model)
        model['services']['factory']['ports'].append('127.0.0.1:9999:8777')
        compose.write_text(json.dumps(model))
        self.assertIn('compose.json', self.cli(code=1)['reason'])
        compose.write_text(original_model)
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
        for labels in ({}, {'ai-factory.archive': record['run']}):
            w.edit_engine(lambda e: e['containers'].update({
                fixture.P + '-seed': dict(e['containers'][fixture.P + '-mongo'], labels=labels)}))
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

    def test_interrupted_seed(self):
        w = self.w
        name = fixture.P + '-seed'
        w.edit(lambda s: s.update(kill_after='create --name'))
        self.apply(self.cli(), code=-signal.SIGKILL)
        w.edit(lambda s: s.update(kill_after=None))
        original = w.read()
        for changes in (dict(state='exited'), dict(labels={}),
                        dict(labels={'ai-factory.archive': w.record()['run'], 'ai-factory.restore': 'other'}),
                        dict(labels={'ai-factory.archive': w.record()['run'], 'com.docker.compose.project': 'other'})):
            w.edit_engine(lambda e: e['containers'][name].update(changes))
            self.cli(code=1)
            self.assertIn(name, w.engine['containers'])
            w.write(original)
        plan = self.cli()
        self.assertIn(name, ' '.join(plan['notes']))
        self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', 'race', code=1)
        self.assertIn(name, w.engine['containers'])
        w.write(original)
        self.apply(plan)
        self.assertNotIn(name, w.engine['containers'])

    def test_missing_volume(self):
        w = self.w
        w.edit_engine(lambda e: e['volumes'].pop(fixture.P + '-state'))
        driver = fixture.DRIVER.replace('count = 0', "m.answer = lambda folder, port: ('silent', 'offline')\ncount = 0")
        with patch.object(fixture, 'DRIVER', driver):
            probe = w.run('probe')['probes'][0]
        self.assertIsNone(probe['do'])
        self.assertIn('bootstrap_host.py restore', probe['reason'])

    def test_restarting(self):
        name = fixture.P + '-mongo'
        self.w.edit_engine(lambda e: e['containers'][name].update(state='restarting'))
        command = 'docker --context default stop ' + name
        self.assertIn(command, self.cli(code=1)['reason'])
        self.w.edit_engine(lambda e: e['containers'][name].update(state='running', status='Up (unhealthy)'))
        self.assertIn(command, ' '.join(self.cli()['notes']))

    def test_restart_before_copy(self):
        w = self.w
        w.edit(lambda s: s.update(ran=['stop --time 180 ' + self.ids['postgres'], fixture.P + '-factory']))
        result = self.apply(self.cli(), code=1)
        self.assertIn('running again', result['reason'])
        self.assertFalse(any(cmd == 'cp' for cmd, _ in w.calls()[len(self.before):]))

    def test_partial_sizes(self):
        self.w.edit(lambda s: s.update(df=fixture.P + '-state 1 2MB'))
        plan = self.cli()
        self.assertEqual(plan['required'], plan['reserve'] + plan['folder_bytes'] + 2000000)
        self.w.edit(lambda s: s.update(df=fixture.P + '-state 1 999TB'))
        self.assertIn('free', self.cli(code=1)['reason'])

    def test_database_exit(self):
        self.w.edit(lambda s: s.update(db_exit=42))
        result = self.apply(self.cli())
        manifest = json.loads((Path(result['path']) / 'set.json').read_text())
        self.assertEqual(manifest['clean_stop'], 'not observed')
        for service in ('postgres', 'mongo'):
            self.assertIn(service + ' exited with code 42', ' '.join(result['notes']))

    def test_short_lived_container(self):
        visitor = dict(id='guest', labels={}, state='running', mounts=[], networks=[])
        self.w.edit_engine(lambda e: e['containers'].update(guest=visitor))
        self.w.edit(lambda s: s.update(fail=[' guest']))
        self.assertIn('cannot check', self.cli(code=1)['reason'])
        self.w.edit(lambda s: s.update(fail=[], vanish='guest'))
        self.cli()
        self.w.edit(lambda s: s.update(vanish=fixture.P + '-mongo'))
        self.assertIn('cannot check', self.cli(code=1)['reason'])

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



class Restore(unittest.TestCase):
    setUp, cli, apply = Backup.setUp, Backup.cli, Backup.apply

    def prepare(self):
        w = self.w
        self.saved_secrets = w.secrets()
        self.source = Path(self.apply(self.cli())['path'])
        w.edit_engine(lambda e: e.update(containers={}, networks={}, volumes={}, images={}))
        # A backup from the old core carries its own image and release identity.
        shutil.rmtree(w.package)

    def test_other_engine_and_template(self):
        w = self.w
        compose = w.folder / 'compose.json'
        model = json.loads(compose.read_text())
        model['services']['mongo']['healthcheck']['retries'] += 1
        compose.write_text(json.dumps(model))
        tag = w.record()['images']['server']['tag']
        image = w.engine['images'][tag]
        image['id'] = 'sha256:' + 'a' * 64
        self.prepare()
        w.edit_engine(lambda e: e['images'].update({tag: image}))
        ports = model['services']['factory'].pop('ports')
        compose.write_text(json.dumps(model))
        self.assertIn('compose.json', self.cli(code=1)['reason'])
        model['services']['factory']['ports'] = ports
        model['services']['mongo']['healthcheck']['retries'] += 1
        compose.write_text(json.dumps(model))
        self.apply(self.cli())
        self.assertEqual(json.loads(compose.read_text()), model)
        self.assertEqual(w.record()['images']['server']['id'], image['id'])
        del self.source
        self.cli()

    def test_lost_engine_while_filling(self):
        w = self.w
        self.prepare()
        shutil.rmtree(w.folder)
        w.edit(lambda s: s.update(kill_after='volume create'))
        self.apply(self.cli(), code=-signal.SIGKILL)
        first = w.record()['restore']
        w.context('default', 'engine-2')
        plan = self.cli()
        self.assertIn('start over', ' '.join(plan['notes']))
        start = len(w.calls())
        self.apply(plan, code=-signal.SIGKILL)
        self.assertNotEqual(first, w.record()['restore'])
        self.assertTrue(w.record()['copy_credentials'])
        self.assertEqual(w.record()['engine_id'], 'engine-2')
        self.assertNotIn('volume rm', w.writes(start))
        w.context('second', 'engine-3')
        w.edit(lambda s: s['contexts'].pop('default'))
        self.assertEqual(self.cli()['target']['context'], 'second')

    def test_switch_after_fill(self):
        w = self.w
        self.prepare()
        w.edit(lambda s: s.update(kill_after='compose -p'))
        self.apply(self.cli(), code=-signal.SIGKILL)
        w.context('second', 'engine-2')
        start = len(w.calls())
        for kind in ('volumes', 'containers', 'networks'):
            self.assertIn(kind, self.cli('--context', 'second', code=1)['reason'])
            w.edit_engine(lambda e: e[kind].clear())
        plan = self.cli('--context', 'second')
        self.assertIn('start over', ' '.join(plan['notes']))
        self.assertFalse(w.writes(start))
        w.edit(lambda s: s.update(kill_after=None))
        self.cli('--context', 'second', '--apply', '--preview-id', plan['preview_id'], '--exclusive-window')
        self.assertEqual(w.record()['state'], 'HEALTHY')
        self.assertEqual(w.record()['engine_id'], 'engine-2')
        self.assertNotIn('volume rm', w.writes(start))

    def test_change_set(self):
        w = self.w
        other = Path(self.apply(self.cli())['path'])
        self.prepare()
        w.edit(lambda s: s.update(kill_after='cp -a - '))
        self.apply(self.cli(), code=-signal.SIGKILL)
        self.source = other
        w.edit(lambda s: s.update(kill_after='compose -p'))
        self.apply(self.cli(), code=-signal.SIGKILL)
        self.assertEqual(w.record()['state'], 'FILLED')
        w.edit(lambda s: s.update(kill_after=None))
        self.source = next(p for p in self.dest.iterdir() if p != other)
        start = len(w.calls())
        self.assertIn('same set', self.cli(code=1)['reason'])
        w.edit_engine(lambda e: e['volumes'].clear())
        self.cli(code=1)
        w.edit_engine(lambda e: e['containers'].clear())
        self.cli(code=1)
        self.assertFalse(w.writes(start))
        w.edit_engine(lambda e: e['networks'].clear())
        self.apply(self.cli())
        self.assertEqual(w.record()['state'], 'HEALTHY')
        self.assertNotIn('volume rm', w.writes(start))

    def test_short_lived_container(self):
        self.prepare()
        visitor = dict(id='guest', labels={}, state='running', mounts=[], networks=[])
        self.w.edit_engine(lambda e: e['containers'].update(guest=visitor))
        self.w.edit(lambda s: s.update(fail=[' guest']))
        self.assertIn('cannot check', self.cli(code=1)['reason'])
        self.w.edit(lambda s: s.update(fail=[], vanish='guest'))
        self.cli()

    def test_interrupted_restore(self):
        self.prepare()
        plan = self.cli()
        reason = self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', 'interrupt', code=1)['reason']
        self.assertIn('interrupted', reason)
        self.assertIn('restore is not finished', reason)
        self.assertIn('preview', reason)
        self.assertIn('restore', reason)
        self.assertNotIn('setup', reason)
        self.apply(self.cli())

    def test_round_trip(self):
        self.prepare()
        plan = self.cli()
        self.assertIn('--id OLD_ID', ' '.join(plan['notes']))
        self.assertEqual(self.apply(plan)['status'], 'APPLIED')
        self.assertEqual(self.w.record()['state'], 'HEALTHY')
        self.assertEqual(self.w.secrets(), self.saved_secrets)
        self.assertEqual(self.cli(code=1)['status'], 'BLOCKED')

    def test_retry(self):
        w = self.w
        self.prepare()
        for command, expected in [('volume create', 'FILLING'), ('create --name', 'FILLING'), ('cp -a - ', 'FILLING'),
                                  ('compose -p', 'FILLED')]:
            with self.subTest(command=command):
                w.edit(lambda s: s.update(kill_after=command))
                self.apply(self.cli(), code=-signal.SIGKILL)
                w.edit(lambda s: s.update(kill_after=None))
                self.assertEqual(w.record()['state'], expected)
                if command == 'create --name':
                    before = w.read()
                    plan = self.cli()
                    self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', 'race', code=1)
                    self.assertIn(fixture.P + '-seed', w.engine['containers'])
                    w.write(before)
                self.assertIn('restore', w.run('probe')['probes'][0]['reason'])
        start = len(w.calls())
        self.apply(self.cli())
        self.assertEqual(w.record()['state'], 'HEALTHY')
        self.assertFalse(set(w.writes(start)) & {'rm', 'volume rm', 'volume create', 'cp'})
        self.assertEqual(w.secrets(), self.saved_secrets)

    def test_protect(self):
        w = self.w
        self.prepare()
        w.edit(lambda s: s.update(fail=['cp -a - ']))
        reason = self.apply(self.cli(), code=1)['reason']
        self.assertIn('restore is not finished', reason)
        self.assertIn('preview', reason)
        self.assertIn('restore', reason)
        self.assertNotIn('setup', reason)
        w.edit(lambda s: s.update(fail=[]))
        original = w.read()
        name = next(iter(w.engine['volumes']))
        for key in ('ai-factory.archive', 'ai-factory.restore'):
            w.edit_engine(lambda e: e['volumes'][name]['labels'].pop(key))
            self.assertIn('volume', self.cli(code=1)['reason'])
            w.write(original)
        w.edit_engine(lambda e: e['containers'].update(visitor=dict(
            id='visitor', labels={}, state='exited', mounts=[[name, '/other']], networks=[])))
        self.assertIn('uses', self.cli(code=1)['reason'])
        w.write(original)
        plan = self.cli()
        self.assertIn('Discard', ' '.join(plan['notes']))
        self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', 'race', code=1)
        self.assertIn(name, w.engine['volumes'])
        self.assertFalse(any(command == 'volume rm' for command, _ in w.calls()))

    def test_absent_folder(self):
        w = self.w
        (w.folder / 'search/key').write_bytes(b'private')
        (w.folder / 'search/key').chmod(0o600)
        self.prepare()
        shutil.rmtree(w.folder)
        plan = self.cli()
        self.assertFalse(w.folder.exists())
        self.apply(dict(plan, preview_id='stale'), code=1)
        self.assertFalse(w.folder.exists())
        w.folder.mkdir(mode=0o700)
        (w.folder / '.kit-unfinished').write_bytes(b'partial')
        self.assertIn('copy project credentials', ' '.join(self.cli()['notes']))
        self.cli('--apply', '--preview-id', plan['preview_id'], '--exclusive-window', 'publish', code=-signal.SIGKILL)
        self.assertEqual((w.folder / 'operator.json').stat().st_nlink, 1)
        self.apply(self.cli())
        self.assertFalse(list(w.folder.glob('.kit-*')))
        self.assertEqual((w.folder / 'search/key').read_bytes(), b'private')
        self.assertEqual(w.problems(), [])

    def test_bad_set(self):
        self.prepare()
        folder = self.source
        start = len(self.w.calls())
        for path in (folder / '.DS_Store', folder / 'volumes/extra'):
            path.touch(mode=0o600)
            self.assertIn(str(path.relative_to(folder)), self.cli(code=1)['reason'])
            path.unlink()
        tar = folder / 'volumes/state.tar'
        saved = tar.read_bytes()
        tar.write_bytes(b'!' + saved[1:])
        reason = self.cli(code=1)['reason']
        self.assertIn('damaged', reason)
        self.assertIn('volumes/state.tar', reason)
        tar.write_bytes(saved)
        path = folder / 'operator.json'
        saved = path.read_bytes()
        path.unlink()
        self.assertIn('operator.json', self.cli(code=1)['reason'])
        path.symlink_to(self.w.folder / 'operator.json')
        self.cli(code=1)
        path.unlink()
        path.write_bytes(saved[::-1])
        path.chmod(0o600)
        self.cli(code=1)
        self.assertEqual(len(self.w.calls()), start)

    def test_conflicts(self):
        w = self.w
        live = w.read()
        self.prepare()
        empty = w.read()
        start = len(w.calls())
        self.assertIn('port', self.cli(code=1, busy=True)['reason'])
        self.cli('--context', 'absent', code=1)
        w.edit_engine(lambda e: e['info'].__setitem__(1, 'x86_64'))
        self.assertIn('architecture', self.cli(code=1)['reason'])
        w.write(empty)
        w.edit_engine(lambda e: e['info'].__setitem__(3, '24.0'))
        self.assertIn('25', self.cli(code=1)['reason'])
        w.write(empty)
        w.edit(lambda s: s.update(no_plugin=['compose']))
        self.assertIn('Compose', self.cli(code=1)['reason'])
        w.write(empty)
        self.cli('--apply', code=1)
        config = w.kit / '.ai-factory-state/archive.json'
        config.write_text(json.dumps(dict(schema=1, endpoint='http://127.0.0.1:54321', operator_secret_file='',
                                          capture_dir='', search_dir='', search_routes='', worker={})))
        config.chmod(0o600)
        self.assertIn('port', self.cli(code=1)['reason'])
        config.unlink()
        path = w.folder / 'archive-init.json'
        record = w.record()
        for changed in (dict(record, run='f' * 32), dict(record, kit=str(w.base))):
            path.write_text(json.dumps(changed))
            self.cli(code=1)
        path.write_text(json.dumps(record))
        operator = w.folder / 'operator.json'
        original = operator.read_bytes()
        operator.write_text(json.dumps(dict(id='operator', secret='different')))
        self.cli(code=1)
        operator.write_bytes(original)
        plan = self.cli()
        self.apply(dict(plan, preview_id='stale'), code=1)
        for kind in ('containers', 'networks', 'volumes'):
            w.edit_engine(lambda e: e.update({kind: live['engines']['engine-1'][kind]}))
            self.assertIn('Before a restore', self.cli(code=1)['reason'])
            w.write(empty)
        w.write(live)
        w.context('second', 'engine-2')
        self.assertIn('volumes', self.cli('--context', 'second', code=1)['reason'])
        w.write(empty)
        self.assertFalse(set(w.writes(start)) & {'volume rm', 'volume create', 'rm', 'compose', 'cp', 'load', 'pull'})

    def test_credentials_and_approval(self):
        w = self.w
        path = w.folder / 'search/key'
        path.write_bytes(b'private')
        path.chmod(0o600)
        self.prepare()
        path.unlink()
        plan = self.cli()
        self.assertIn('search/key', ' '.join(plan['notes']))
        manifest = self.source / 'set.json'
        manifest.write_bytes(manifest.read_bytes() + b' ')
        self.apply(plan, code=1)
        self.apply(self.cli())
        self.assertFalse(path.exists())


if __name__ == '__main__':
    unittest.main()
