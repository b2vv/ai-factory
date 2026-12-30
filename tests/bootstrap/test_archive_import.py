"""Exercise takeover entirely through the fake Docker CLI."""
import copy
import json
import signal
import tarfile
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))
import test_archive_backup as suite
from storage_source import SOURCE

fixture = suite.fixture

CLI = suite.CLI.replace("    record = json.loads((folder / m.RECORD).read_text())", """
    if not (folder / m.RECORD).exists():
        operator = folder / m.OPERATOR
        assert operator.stat().st_mode & 0o777 == 0o600
        expected = state['engines']['engine-1']['volumes']['old-' + m.PREFIX + '-server-config']
        assert operator.read_text() == expected['files']['operator.json']['text']
        assert port == 18900
        return state.get('original_problem')
    record = json.loads((folder / m.RECORD).read_text())""")

CLI = CLI.replace("import archive_backup as backup", """
m.detect.CLONE = pathlib.Path(sys.argv.pop(1))
import archive_backup as backup""")


class Import(unittest.TestCase):
    clone = SOURCE
    apply = suite.Backup.apply

    def setUp(self):
        suite.Backup.setUp(self)
        w = self.w
        self.saved_secrets = w.secrets()
        self.app = ('p%40ss%3A%2B%2Fword', 'p@ss:+/word')
        model = json.loads((w.folder / 'compose.json').read_text())

        def legacy(e):
            for service, item in model['services'].items():
                c = e['containers'].pop(item['container_name'])
                c['labels'] = {'com.docker.compose.project': 'old'}
                c.update(env=['%s=%s' % pair for pair in item.get('environment', {}).items()])
                if service == 'factory':
                    command = item['command']
                    command[command.index('-listen') + 1] = '0.0.0.0:8780'
                    c.update(path='/factory', args=command + ['-session-extracts'],
                             ports={'8780/tcp': [{'HostIp': '127.0.0.1', 'HostPort': str(w.port)}]})
                else:
                    c['version'] = 'postgres (PostgreSQL) 17.5' if service == 'postgres' else 'db version v7.0.16'
                e['containers']['old-' + service] = c
            config = e['volumes'][fixture.P + '-server-config']['files']['config.json']
            config['text'] = config['text'].replace(self.saved_secrets[2], self.app[0])
            e['networks'].clear()
            for c in e['containers'].values():
                for mount in c['mounts']:
                    original = mount[0]
                    mount[0] = '/old/state' if original.endswith('-state') else 'old-' + original
                    e['volumes'][mount[0]] = e['volumes'].pop(original)
        w.edit_engine(legacy)
        shutil.rmtree(w.folder)
        path = w.kit / '.ai-factory-state/archive.json'
        path.write_text(json.dumps(dict(schema=1, endpoint='http://127.0.0.1:%d' % w.port,
                                        operator_secret_file='/old/operator.json', capture_dir='/old/capture',
                                        search_dir='/old/search', search_routes='', worker={})))
        path.chmod(0o600)
        self.original = w.engine
        self.addCleanup(self.check_original)

    def check_original(self):
        for verb, argv in self.w.calls(len(self.before)):
            if verb in ('rm', 'rename', 'volume rm', 'network rm', 'compose'):
                self.assertFalse(any(arg in self.ids.values() or arg.startswith(('old-', '/old/')) for arg in argv), verb)
            if verb == 'cp':
                self.assertFalse(any(argv[-1].startswith(value + ':') for value in self.ids.values()), verb)

    def cli(self, *args, code=0):
        w = self.w
        if hasattr(self, 'source'):
            return suite.Backup.cli(self, *args, code=code)
        script = CLI
        if getattr(self, 'fail_sync', False):
            script = script.replace('sys.exit(m.host.main())', '''
real_sync = backup.sync
def sync(path):
    if list(path.glob('*/set.json')) and not list(path.glob('*.partial')):
        raise OSError('sync after rename')
    real_sync(path)
backup.sync = sync
sys.exit(m.host.main())''')
        cmd = [sys.executable, '-B', '-c', script, str(fixture.REPO / 'tools'), str(self.clone), 'import',
               '--home', str(w.home), '--kit', str(w.kit), '--to', str(self.dest),
               '--compose-project', 'old', '--json', *args]
        r = subprocess.run(cmd, capture_output=True, text=True, start_new_session=True,
                           env={'PATH': str(w.base / 'bin'), 'HOME': str(w.home)}, timeout=120)
        if code == -signal.SIGKILL:
            self.assertEqual(r.returncode, code, r.stderr)
            return
        self.assertEqual((r.returncode, r.stderr), (code, ''), r.stdout)
        for secret in (*self.saved_secrets, *self.app):
            self.assertNotIn(secret, r.stdout + (w.fake / 'calls').read_text())
        return json.loads(r.stdout)

    def test_missing_storage(self):
        self.clone = self.w.base
        result = self.cli(code=1)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertIn('storage package is missing', result['reason'])
        self.assertIn('checkout of the repository', result['reason'])

    def test_mount_order(self):
        plan = self.cli()
        self.w.edit_engine(lambda e: e['containers']['old-postgres']['mounts'].reverse())
        self.assertEqual(self.cli()['preview_id'], plan['preview_id'])

    def test_bind_size(self):
        self.assertIn('Unknown size of factory data.', self.cli()['notes'])
        folder = self.w.base / 'state'
        folder.mkdir()
        (folder / 'data').write_bytes(b'x' * 321)
        (folder / 'link').symlink_to(self.w.fake)
        def local(e):
            e['volumes'][str(folder)] = e['volumes'].pop('/old/state')
            for mount in e['containers']['old-factory']['mounts']:
                if mount[0] == '/old/state':
                    mount[0] = str(folder)
        self.w.edit_engine(local)
        self.assertEqual(self.cli()['volumes']['factory'], 321)
        folder.rename(self.w.base / 'real-state')
        folder.symlink_to(self.w.base / 'real-state')
        self.assertIn('Unknown size of factory data.', self.cli()['notes'])

    def test_sync_failure(self):
        self.fail_sync = True
        result = self.apply(self.cli(), code=1)
        self.assertEqual((result['backup'], result['restart']), ('failed', 'started'))
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_no_operator_answer(self):
        plan = self.cli()
        self.w.edit(lambda s: s.update(fail=['cp -a ' + self.ids['factory']], original_problem=['foreign', 'wrong operator']))
        result = self.apply(plan, code=1)
        self.assertEqual(result['restart'], 'failed')
        self.assertIn('wrong operator', result['restart_reason'])
        self.assertTrue(Path(result['start_file']).exists())

    def test_databases_starting(self):
        plan = self.cli()
        self.w.edit(lambda s: s.update(fail=['cp -a ' + self.ids['factory']], starting=True))
        result = self.apply(plan, code=1)
        self.assertEqual(result['restart'], 'failed')
        self.assertEqual(self.w.engine['containers']['old-factory']['state'], 'exited')

    def test_listener(self):
        self.assertEqual(self.cli()['status'], 'PREVIEW')
        args = self.original['containers']['old-factory']['args'].copy()
        index = args.index('-listen')
        del args[index:index + 2]
        for address in (None, '127.0.0.1:8780', '[::1]:8780', '0.0.0.0:8777', 'bad:port', '0.0.0.0:65536'):
            with self.subTest(address=address):
                flags = args if address is None else args + ['--listen=' + address]
                self.w.edit_engine(lambda e: e['containers']['old-factory'].update(args=flags))
                self.assertIn('listen', self.cli(code=1)['reason'])

    def add_foreign(self):
        self.w.edit_engine(lambda e: e['containers'].update(
            foreign=dict(e['containers']['old-postgres'], labels={}, mounts=[], id='c' * 64)))

    def test_foreign_inspection(self):
        self.add_foreign()
        self.cli()
        formats = [args[3] for _, args in self.w.calls(len(self.before))
                   if args[:3] == ['container', 'inspect', '--format'] and args[-1] == 'c' * 64]
        self.assertEqual(formats, ['[{{json .Id}},{{json .State}},{{json .Mounts}}]'])

    def test_foreign_disappears(self):
        self.add_foreign()
        self.w.edit(lambda s: s.update(vanish='foreign'))
        self.assertEqual(self.cli()['status'], 'PREVIEW')
        self.assertNotIn('foreign', self.w.engine['containers'])

    def test_takeover(self):
        plan = self.cli()
        self.assertFalse(self.w.folder.exists())
        self.assertEqual(self.w.engine, self.original)
        self.assertFalse(any(cmd in ('stop', 'start', 'rm', 'create', 'pull', 'save') for cmd, _ in self.w.calls(len(self.before))))
        result = self.apply(plan)
        self.source = Path(result['path'])
        self.assertTrue(Path(result['start_file']).is_file())
        recovery = result['start_command']
        self.assertEqual(Path(result['start_file']).read_text(), recovery + '\n')
        self.assertEqual(self.w.engine['volumes'], self.original['volumes'])
        self.assertTrue(all(c['state'] == 'exited' for c in self.w.engine['containers'].values()))
        for name, owner in [('state', 0), ('pgdata', 999), ('mongodata', 999)]:
            with tarfile.open(self.source / ('volumes/' + name + '.tar')) as tar:
                self.assertEqual(tar.next().uid, owner)
        self.assertEqual(json.loads((self.source / 'operator.json').read_bytes())['secret'], self.saved_secrets[0])
        manifest = self.source / 'set.json'
        raw = manifest.read_bytes()
        for invalid in ({}, None, {'project': 'old'}):
            doc = json.loads(raw)
            doc['imported_from'] = invalid
            manifest.write_text(json.dumps(doc))
            self.assertIn('imported_from', self.cli(code=1)['reason'])
        manifest.write_bytes(raw)
        for name in ('postgres-setup', 'mongo-setup'):
            with tarfile.open(self.source / ('volumes/' + name + '.tar')) as tar:
                self.assertEqual(tar.getmember('app.pw').mode, 0o400)
                expected = self.app[1] if name.startswith('postgres') else self.saved_secrets[4]
                self.assertEqual(tar.extractfile('app.pw').read(), expected.encode())
                bootstrap = 'superuser.pw' if name.startswith('postgres') else 'root.pw'
                self.assertEqual(tar.extractfile(bootstrap).read(), self.saved_secrets[1 if name.startswith('postgres') else 3].encode())
        self.assertEqual((self.source / 'operator.json').read_bytes(),
                         self.original['volumes']['old-' + fixture.P + '-server-config']['files']['operator.json']['text'].encode())
        self.add_foreign()
        self.w.edit(lambda s: s.update(vanish='foreign'))
        self.assertEqual(self.cli()['status'], 'PREVIEW')
        self.assertNotIn('foreign', self.w.engine['containers'])
        self.w.edit(lambda s: s.pop('vanish'))
        original = self.w.engine
        for change in ('running', 'restarted', 'gone', 'shared', 'replaced'):
            with self.subTest(change=change):
                def stale(e):
                    old = e['containers']['old-factory']
                    if change == 'running':
                        old['state'] = 'running'
                    elif change == 'restarted':
                        old['finished'] = 'later'
                    elif change == 'gone':
                        e['containers'].pop('old-factory')
                    elif change == 'shared':
                        e['containers']['foreign'] = dict(old, labels={}, id='b' * 64, state='running')
                    else:
                        old['id'] = 'a' * 64
                self.w.edit_engine(stale)
                self.assertEqual(self.cli(code=1)['status'], 'BLOCKED')
                self.w.edit_engine(lambda e: e.update(copy.deepcopy(original)))
        self.w.edit(lambda s: s.update(fail=['cp -a - ']))
        self.apply(self.cli(), code=1)
        self.assertIn('imported_from', self.w.record())
        self.w.edit(lambda s: s.update(fail=[]))
        self.w.edit_engine(lambda e: e['containers']['old-factory'].update(state='running'))
        self.cli(code=1)
        self.w.edit_engine(lambda e: e['containers']['old-factory'].update(state='exited'))
        self.w.edit(lambda s: s.update(false_answer=True))
        self.apply(self.cli(), code=1)
        self.assertEqual(self.w.record()['state'], 'FILLED')
        self.w.edit(lambda s: s.update(false_answer=False))
        result = self.apply(self.cli())
        self.assertEqual(result['status'], 'APPLIED')
        self.assertIn('down', str(result['notes']))
        self.assertIn(recovery, '\n'.join(result['notes']))
        self.assertNotIn('imported_from', self.w.record())
        self.assertEqual(self.w.record()['server_flags'], ['-session-extracts'])
        self.assertIn('-session-extracts', json.loads((self.w.folder / 'compose.json').read_bytes())['services']['factory']['command'])
        del self.source
        self.cli = suite.Backup.cli.__get__(self)
        result = self.apply(self.cli())
        self.assertIn('/old/capture', str(result['notes']))
        self.assertIn('/old/search', str(result['notes']))
        self.assertNotIn('imported_from', json.loads((Path(result['path']) / 'set.json').read_bytes()))

    def test_always_restart_policy(self):
        self.w.edit_engine(lambda e: e['containers']['old-mongo'].update(restart_policy='always'))
        reason = self.cli(code=1)['reason']
        self.assertIn('mongo', reason)
        self.assertIn('docker --context default update --restart unless-stopped ' + self.ids['mongo'], reason)

    def test_refusals(self):
        for change in [dict(args=['-unknown=private-value']), dict(env=['STORAGE_DEBUG=private-value']),
                       dict(health={'Status': 'unhealthy'}), dict(state='paused'), dict(ports={}),
                       dict(path='/another'), dict(mounts=[])]:
            with self.subTest(change=change):
                self.w.edit_engine(lambda e: e['containers']['old-factory'].update(change))
                self.assertNotIn('private-value', str(self.cli(code=1)))
                self.w.edit_engine(lambda e: e.update(copy.deepcopy(self.original)))
        self.w.edit_engine(lambda e: e['containers']['old-postgres'].update(version='postgres (PostgreSQL) 17.50'))
        self.assertIn('version', self.cli(code=1)['reason'])

    def test_credentials_and_database_refusals(self):
        for key, value in [('mongo_enabled', False), ('postgres_enabled', False), ('capture_enabled', False),
                           ('mongo_uri', 'mongodb://other:private-value@elsewhere:27017'),
                           ('postgres_dsn', 'postgres://other@postgres:5432/db')]:
            with self.subTest(key=key):
                def bad_config(e):
                    files = next(v['files'] for v in e['volumes'].values() if 'config.json' in v['files'])
                    config = json.loads(files['config.json']['text'])
                    config[key] = value
                    files['config.json']['text'] = json.dumps(config)
                self.w.edit_engine(bad_config)
                self.assertNotIn('private-value', str(self.cli(code=1)))
                self.w.edit_engine(lambda e: e.update(copy.deepcopy(self.original)))
        for key, value in [('env', []), ('state', 'restarting'), ('version', 'other')]:
            self.w.edit_engine(lambda e: e['containers']['old-mongo'].update({key: value}))
            self.assertEqual(self.cli(code=1)['status'], 'BLOCKED')
            self.w.edit_engine(lambda e: e.update(copy.deepcopy(self.original)))
        self.w.edit_engine(lambda e: e['containers'].update(
            foreign=dict(e['containers']['old-postgres'], id='c' * 64, labels={})))
        self.assertIn('another container', self.cli(code=1)['reason'])

    def test_bad_files(self):
        for name, value in [('operator.json', '{}'), ('operator.json', '{"id":"operator","secret":" "}'),
                            ('config.json', '{private-value'), ('root.pw', ''), ('superuser.pw', ' ')]:
            with self.subTest(name=name):
                def broken(e):
                    item = next(v['files'][name] for v in e['volumes'].values() if name in v['files'])
                    item['text'] = value
                self.w.edit_engine(broken)
                refusal = self.cli(code=1)
                self.assertEqual(refusal['status'], 'BLOCKED')
                if name == 'config.json':
                    self.assertEqual(refusal['reason'], 'reading the old archive failed (JSONDecodeError)')
                self.w.edit_engine(lambda e: e.update(copy.deepcopy(self.original)))

    def test_stale_preview_and_endpoint(self):
        plan = self.cli()
        self.w.edit_engine(lambda e: e['containers']['old-factory'].update(started='changed'))
        self.assertIn('preview', self.apply(plan, code=1)['reason'])
        self.assertFalse(self.w.folder.exists())
        path, = self.w.kit.glob('*/archive.json')
        path.write_text(path.read_text().replace(str(self.w.port), '18901'))
        self.assertIn('port', self.cli(code=1)['reason'])
        path.unlink()
        self.assertIn('archive.json', self.cli(code=1)['reason'])

    def test_interrupted(self):
        plan = self.cli()
        self.w.edit(lambda s: s.update(interrupt_group=True))
        result = self.apply(plan, code=1)
        self.assertEqual(result['restart'], 'started')
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_copy_failure(self):
        plan = self.cli()
        for failure in ('stop --time 180 ' + self.ids['mongo'], 'cp -a ' + self.ids['factory'], 'cp -a ' + self.ids['postgres'],
                        'cp -a ' + self.ids['mongo']):
            with self.subTest(failure=failure):
                self.w.edit(lambda s: s.update(fail=[failure]))
                result = self.apply(plan, code=1)
                if failure.startswith('cp'):
                    self.assertIn('docker cp failed', result['reason'])
                self.assertEqual(result['restart'], 'started')
                self.assertTrue(all(c['state'] == 'running' for c in self.w.engine['containers'].values()))
                self.assertEqual(list(self.dest.iterdir()), [])
                self.w.edit(lambda s: s.update(fail=[]))
                plan = self.cli()

    def test_restart_failure(self):
        plan = self.cli()
        self.w.edit(lambda s: s.update(fail=['cp -a ' + self.ids['factory'], 'start ' + self.ids['mongo']]))
        result = self.apply(plan, code=1)
        self.assertEqual((result['backup'], result['restart']), ('failed', 'failed'))
        self.assertTrue(Path(result['start_file']).is_file())
        self.assertEqual(self.w.engine['containers']['old-postgres']['state'], 'running')
        self.assertEqual(self.w.engine['containers']['old-factory']['state'], 'exited')

    def test_killed(self):
        plan = self.cli()
        self.w.edit(lambda s: s.update(kill_after='cp -a ' + self.ids['postgres']))
        self.apply(plan, code=-signal.SIGKILL)
        recovery, = self.dest.glob('*.start.txt')
        self.assertEqual(recovery.stat().st_mode & 0o777, 0o600)
        databases, wait, server = recovery.read_text().splitlines()
        self.assertEqual(databases.split()[-2:], [self.ids[k] for k in ('postgres', 'mongo')])
        self.assertIn('Wait', wait)
        self.assertEqual(server.split()[-1], self.ids['factory'])
        reason = self.cli(code=1)['reason']
        self.assertIn(str(recovery), reason)
        self.assertIn(str(recovery.with_suffix('').with_suffix('.partial')), reason)


if __name__ == '__main__':
    unittest.main()
