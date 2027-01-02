"""One managed archive and one clean set. Replay Docker calls in process for crash tests."""
import argparse
from contextlib import ExitStack, redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tarfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docker_fake as docker
import test_archive_backup as suite
from storage_source import SOURCE, storage_package
import archive_import
import archive_update as update

init = update.init
backup = update.backup
OLD, NEW = next(iter(update.PAIRS))


class Update(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage_package()
        case = suite.Backup()
        cls.addClassCleanup(case.doCleanups)
        case.setUp()
        w = cls.w = case.w
        record = w.record()
        server = record['images']['server']
        original = server['tag']
        server['tag'] = original.replace(record['release'][:12], OLD[:12])
        record['release'] = OLD
        init.write_json(w.folder / init.RECORD, record)
        init.write_json(w.folder / init.COMPOSE, init.compose_model(record))
        engine = w.engine
        image = engine['images'].pop(original)
        image['labels'][init.SOURCE] = OLD
        engine['images'][server['tag']] = image
        engine['containers'][update.FACTORY]['image'] = server['tag']
        engine['volumes'][init.named('state')]['files']['control.meta']['text'] = '{"initialized":true,"high_water":3}'
        w.edit_engine(lambda e: e.update(engine))
        cls.source = Path(case.apply(case.cli())['path'])
        cls.baseline = w.read()
        cls.files = {name: (w.folder / name).read_bytes() for name in (init.RECORD, init.COMPOSE, init.SERVER_TAR)}
        cls.original = record

    def setUp(self):
        w = self.w
        self.state = copy.deepcopy(self.baseline)
        self.engine = self.state['engines']['engine-1']
        self.services = self.engine['containers']
        for name, data in self.files.items():
            init.kit.atomic(w.folder / name, data)
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.args = argparse.Namespace(home=str(w.home), kit=str(w.kit), backup=str(self.source), apply=False,
                                       preview_id=None, exclusive_window=True)
        self.patches.enter_context(patch.object(init.detect, 'CLONE', SOURCE))
        self.patches.enter_context(patch.dict(os.environ, PATH=str(w.base / 'bin')))
        self.patches.enter_context(patch.object(init.detect, 'EXTRA_BIN', ()))
        self.patches.enter_context(patch.object(init.detect, 'run_docker', self.docker))
        self.patches.enter_context(patch.object(init, 'WAIT', 0))
        self.patches.enter_context(patch.object(update.time, 'sleep', side_effect=lambda seconds: self.assertEqual(seconds, 3)))
        self.patches.enter_context(patch.object(init, 'port_problem', return_value=None))
        self.patches.enter_context(patch.object(init, 'answer', self.answer))
        self.ps = self.patches.enter_context(patch.object(update.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'')))
        self.patches.enter_context(patch.object(update.host, 'on_drive', return_value=[]))
        self.bad = set()
        self.after = lambda args: None

    def docker(self, cli, home, args, context, data, limit, more, reader=None, writer=None):
        args = list(map(str, args))
        line = ' '.join(args)
        if args == list(init.detect.DOCKER_ASKS['contexts']):
            result = b'default\tunix:///run/docker.sock\n'
        else:
            try:
                reply = docker.ask(self.w.fake, self.state, self.engine, args, line)
            except docker.Failed as exc:
                return subprocess.CompletedProcess(args, 1, b'', str(exc).encode())
            if reply is None:
                with patch.dict(os.environ, more):
                    result = docker.act(self.w.fake, self.state, 'engine-1', args, reader.read() if reader else data)
                self.after(args)
            else:
                result = reply.encode() + b'\n' if reply else b''
        if writer:
            writer.write(result)
            result = None
        return subprocess.CompletedProcess(args, 0, result, b'')

    def answer(self, folder, port):
        c = self.services.get(update.FACTORY)
        if not c or c['state'] != 'running' or c['image'] in self.bad:
            return 'silent', 'unhealthy server'

    def preview(self):
        self.args.apply = False
        plan = update.run(self.args)
        self.args.preview_id = plan.get('preview_id')
        return plan

    def apply(self):
        self.args.apply = True
        return update.run(self.args)

    def assert_old(self):
        self.assertEqual(self.w.record()['state'], 'HEALTHY')
        self.assertEqual(self.w.record()['release'], OLD)
        self.assertEqual(self.services[update.FACTORY]['image'], self.original['images']['server']['tag'])
        self.assertIsNone(self.answer(None, None))

    def test_restart_loop(self):
        self.preview()

        def loop(args):
            if args[0] == 'compose':
                self.services[update.FACTORY]['state'] = 'restarting'

        self.after = loop
        with self.assertRaisesRegex(update.Blocked, 'server is stopped.*UPDATING'):
            self.apply()
        server = self.services[update.FACTORY]
        self.assertEqual(server['state'], 'exited')
        server['state'] = 'restarting'
        with self.assertRaisesRegex(update.Blocked, 'unstable'):
            backup.containers(init.open_engine(self.w.home, self.w.record()), self.w.record())
        self.assertIn(init.UPDATE_WARNING, self.preview()['notes'])
        ident = server['id']
        server['id'] = 'replacement'
        with self.assertRaisesRegex(update.Blocked, 'stale'):
            self.apply()
        server.update(id=ident, state='running', started='later')
        self.after = lambda args: None
        self.assertEqual(self.apply()['status'], 'RETURNED')
        self.assert_old()

    def test_early_failure(self):
        for state in ('restarting', 'dead', 'exited'):
            with self.subTest(state=state):
                self.preview()

                def crash(args):
                    if args[0] == 'compose':
                        self.services[update.FACTORY]['state'] = state
                        self.after = lambda args: None

                self.after = crash
                with patch.object(init, 'WAIT', 180), self.assertRaisesRegex(
                        update.Blocked, state + '.*old server is back'):
                    self.apply()
                self.assert_old()

    def test_sweep_build(self):
        self.preview()
        stray = self.w.folder / '.kit-left'
        stray.mkdir()
        (stray / 'nested').symlink_to(self.w.kit)
        marker = self.w.kit / 'keep'
        marker.touch()
        link = self.w.folder / '.kit-link'
        link.symlink_to(self.w.kit)
        self.apply()
        self.assertFalse(stray.exists())
        self.assertFalse(link.is_symlink())
        self.assertTrue(marker.exists())

    def late_sync(self):
        write = init.write_json

        def late(path, doc):
            write(path, doc)
            if doc.get('state') == 'HEALTHY':
                raise OSError('late sync')

        self.preview()
        with patch.object(init, 'write_json', late), self.assertRaisesRegex(update.Blocked, 'OSError.*HEALTHY'):
            self.apply()

    def test_late_sync_update(self):
        self.late_sync()
        self.assertEqual(self.w.record()['release'], NEW)
        self.assertEqual(self.services[update.FACTORY]['image_id'], self.w.record()['images']['server']['id'])
        self.assertIsNone(self.answer(None, None))

    def test_late_sync_return(self):
        def fail_new(args):
            if args[0] == 'compose' and not self.bad:
                self.bad.add(self.services[update.FACTORY]['image'])

        self.after = fail_new
        self.late_sync()
        self.assert_old()

    def test_signal_before_commit(self):
        self.preview()
        verify = update.check_server
        checks = 0

        def interrupt(engine, record, factory):
            nonlocal checks
            verify(engine, record, factory)
            if record['release'] == NEW:
                checks += 1
                if checks == 2:
                    signal.raise_signal(signal.SIGTERM)

        with patch.object(update, 'check_server', interrupt), self.assertRaisesRegex(update.Blocked, 'SIGTERM.*old server is back'):
            self.apply()
        self.assert_old()

    def test_stopped_database(self):
        self.services[init.named('mongo')]['state'] = 'exited'
        with self.assertRaisesRegex(update.Blocked, 'docker --context default start ' + init.named('mongo')):
            self.preview()

    def test_second_health(self):
        self.preview()
        answers = iter([None, ('silent', 'lost health')])

        def answer(folder, port):
            return next(answers, None) if self.services[update.FACTORY]['image'] != self.original['images']['server']['tag'] else None

        with patch.object(init, 'answer', answer), patch.object(update.time, 'sleep') as sleep, self.assertRaisesRegex(
                update.Blocked, 'lost health.*old server is back'):
            self.apply()
        sleep.assert_any_call(3)
        self.assert_old()

    def return_after_fault(self, fault):
        self.preview()
        old = self.original['images']['server']['tag']

        def crash_new(args):
            if args[0] != 'compose':
                return
            if self.services[update.FACTORY]['image'] == old:
                self.patches.enter_context(patch.object(init, 'answer', answer))
            else:
                self.services[update.FACTORY]['state'] = 'exited'

        self.after = crash_new
        answers = 0

        def answer(folder, port):
            nonlocal answers
            server = self.services[update.FACTORY]
            answers += 1
            if answers == 2:
                return fault(server)
            server['state'] = 'running'
            return self.answer(folder, port)

        with patch.object(init, 'WAIT', 30), \
                patch.object(update.time, 'sleep') as sleep, self.assertRaisesRegex(
                    update.Blocked, 'exited.*old server is back'):
            self.apply()
        self.assertEqual(answers, 4)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [3, init.POLL, 3])
        self.assert_old()

    def test_return_restart(self):
        def restart(server):
            server['state'] = 'restarting'
            return self.answer(None, None)

        self.return_after_fault(restart)

    def test_return_second_health(self):
        self.return_after_fault(lambda server: ('silent', 'lost health'))

    def test_return_late_inspect(self):
        original, answers = init.Engine.rows, []

        def late(server):
            def timeout(engine, *args, **options):
                if args[:2] == ('container', 'inspect') and not answers:
                    answers.append(None)  # what Engine.rows returns when Docker does not answer in time
                    return None
                return original(engine, *args, **options)

            self.patches.enter_context(patch.object(init.Engine, 'rows', timeout))

        self.return_after_fault(late)

    def test_second_identity(self):
        self.preview()

        def corrupt(seconds):
            if self.services[update.FACTORY]['image'] != self.original['images']['server']['tag']:
                self.services[update.FACTORY]['image_id'] = 'changed'

        with patch.object(update.time, 'sleep', corrupt), self.assertRaisesRegex(update.Blocked, 'image id.*old server is back'):
            self.apply()
        self.assert_old()

    def test_editor(self):
        self.ps.return_value.stdout = b'vim ' + os.fsencode(self.w.folder / init.COMPOSE) + b' setup'
        with patch.object(init, 'QUICK', 0):
            update.wait_compose(self.w.folder)

    def test_ps_locale(self):
        update.wait_compose(self.w.folder)
        self.assertEqual(self.ps.call_args.kwargs['env']['LC_ALL'], 'en_US.UTF-8')

    def test_unhealthy_new(self):
        self.preview()

        def fail_once(args):
            if args[0] == 'compose':
                self.bad.add(self.services[update.FACTORY]['image'])
                self.after = lambda args: None

        self.after = fail_once
        with self.assertRaisesRegex(update.Blocked, 'unhealthy server.*old server is back'):
            self.apply()
        self.assert_old()

    def test_wrong_image(self):
        self.preview()

        def corrupt(args):
            if args[0] == 'compose':
                self.services[update.FACTORY]['image_id'] = 'unexpected'
                self.after = lambda args: None

        self.after = corrupt
        with self.assertRaisesRegex(update.Blocked, 'image id.*old server is back'):
            self.apply()
        self.assert_old()

    def test_signal_during_compose(self):
        self.preview()

        def interrupt(args):
            if args[0] == 'compose':
                signal.raise_signal(signal.SIGTERM)
                self.after = lambda args: None

        self.after = interrupt
        with self.assertRaisesRegex(update.Blocked, 'SIGTERM.*old server is back'):
            self.apply()
        self.assert_old()

    def test_two_unhealthy_and_empty_images(self):
        self.preview()
        self.after = lambda args: self.bad.update(self.engine['images'])
        with self.assertRaisesRegex(update.Blocked, 'UPDATING'):
            self.apply()
        self.assertEqual(self.services[update.FACTORY]['state'], 'exited')
        self.engine['images'].clear()
        self.bad.clear()
        self.after = lambda args: None
        self.resume()

    def resume(self):
        self.args.backup = None
        self.assertEqual(self.w.record()['state'], 'UPDATING')
        self.preview()
        self.assertEqual(self.apply()['status'], 'RETURNED')
        self.assert_old()

    def test_database_restart(self):
        self.preview()

        def restart(args):
            if args[0] == 'compose':
                self.services[init.named('mongo')]['started'] = 'later'
                self.after = lambda args: None

        self.after = restart
        with self.assertRaisesRegex(update.Blocked, 'restarted.*old server is back'):
            self.apply()
        self.assert_old()

    def test_database_replaced(self):
        self.preview()

        def replace(args):
            if args[0] == 'compose':
                self.services[init.named('mongo')]['id'] = 'replacement'

        self.after = replace
        with self.assertRaisesRegex(update.Blocked, 'replaced.*UPDATING'):
            self.apply()
        self.assertEqual(self.services[update.FACTORY]['state'], 'exited')

    def test_stale_id_and_window(self):
        self.preview()
        self.args.exclusive_window = False
        with self.assertRaisesRegex(update.Blocked, 'exclusive-window'):
            self.apply()
        self.args.exclusive_window = True
        self.services[update.FACTORY]['id'] = 'replacement'
        with self.assertRaisesRegex(update.Blocked, 'stale'):
            self.apply()

    def test_refusals(self):
        w = self.w
        init.write_json(w.folder / init.COMPOSE, {})
        with self.assertRaisesRegex(update.Blocked, 'compose.json'):
            self.preview()
        init.kit.atomic(w.folder / init.COMPOSE, self.files[init.COMPOSE])
        with patch.object(update, 'PAIRS', set()), self.assertRaisesRegex(update.Blocked, 'pair'):
            self.preview()
        with patch.object(update.shutil, 'disk_usage', return_value=argparse.Namespace(free=0)), self.assertRaisesRegex(
                update.Blocked, 'space'):
            self.preview()
        with patch.object(init, 'answer', return_value=('bad', 'offline')), self.assertRaisesRegex(update.Blocked, 'offline'):
            self.preview()
        for name in init.SERVICES:
            with self.subTest(service=name):
                c = self.services[init.named(name)]
                c['state'] = 'exited'
                with self.assertRaisesRegex(update.Blocked, 'running'):
                    self.preview()
                c['state'] = 'running'
        self.args.kit = str(w.home)
        with self.assertRaisesRegex(update.Blocked, 'kit'):
            self.preview()
        self.args.kit = str(w.kit)
        self.engine['volumes'][init.named('state')]['labels'].clear()
        with self.assertRaises(update.Blocked):
            self.preview()

    def test_refuse_sets(self):
        dest = self.w.base / 'copy'
        shutil.copytree(self.source, dest)
        self.addCleanup(shutil.rmtree, dest)
        self.args.backup = str(dest)
        path = dest / 'set.json'
        manifest = json.loads(path.read_text())
        for field, value, error in [('time', '2000-01-01T00:00:00Z', '24 hours'), ('time', '2100-01-01T00:00:00Z', '24 hours'),
                                    ('clean_stop', 'not observed', 'clean stop')]:
            init.write_json(path, dict(manifest, **{field: value}))
            with self.assertRaisesRegex(update.Blocked, error):
                self.preview()
        volume = dest / 'volumes/state.tar'
        raw = b'{"initialized":true,"high_water":0}'
        with tarfile.open(volume, 'w') as tar:
            item = tarfile.TarInfo('./control.meta')
            item.size = len(raw)
            tar.addfile(item, io.BytesIO(raw))
        with self.assertRaisesRegex(update.Blocked, 'damaged'):
            self.preview()
        manifest['files']['volumes/state.tar'].update(size=volume.stat().st_size, sha256=backup.checksum(volume))
        init.write_json(path, manifest)
        with self.assertRaisesRegex(update.Blocked, 'high_water'):
            self.preview()
        self.args.backup = None
        with self.assertRaisesRegex(update.Blocked, 'backup'):
            self.preview()

    def test_backup_identity(self):
        original, digest, manifest = backup.verify_set(self.source)
        for field in ('release', 'run'):
            changed = dict(original, **{field: 'other'})
            with self.subTest(field=field), patch.object(backup, 'verify_set', return_value=(changed, digest, manifest)):
                with self.assertRaisesRegex(update.Blocked, 'another archive'):
                    self.preview()

    def test_release_pins(self):
        record = copy.deepcopy(self.original)
        record['images']['mongo'] += 'other'
        init.write_json(self.w.folder / init.RECORD, record)
        init.write_json(self.w.folder / init.COMPOSE, init.compose_model(record))
        with self.assertRaisesRegex(update.Blocked, 'image of mongo'):
            self.preview()

    def test_stale_engine_and_unfinished_archive(self):
        self.engine['info'][2] = 'other'
        with self.assertRaisesRegex(update.Blocked, 'engine'):
            self.preview()
        init.write_json(self.w.folder / init.RECORD, dict(self.original, state='STARTED'))
        with self.assertRaisesRegex(update.Blocked, 'finished'):
            self.preview()

    def test_changed_flags_and_mounts(self):
        server = self.services[update.FACTORY]
        for key in ('args', 'mounts', 'ro'):
            before = server[key]
            server[key] = []
            with self.subTest(key=key), self.assertRaisesRegex(update.Blocked, 'mounts'):
                self.preview()
            server[key] = before

    def test_noop_without_set(self):
        self.args.backup = None
        with patch.object(backup, 'checksum', return_value=OLD), patch.object(backup, 'verify_set', side_effect=AssertionError):
            self.assertEqual(self.preview()['status'], 'NOOP')

    def test_failed_save_leaves_the_old_archive(self):
        self.preview()
        with patch.object(init.Engine, 'stream', side_effect=update.Blocked('save failed')), self.assertRaisesRegex(
                update.Blocked, 'save failed'):
            self.apply()
        self.assert_old()
        self.assertEqual((self.w.folder / init.SERVER_TAR).read_bytes(), self.files[init.SERVER_TAR])

    def test_both_directions_wait(self):
        self.preview()
        self.patches.enter_context(patch.object(init, 'QUICK', 0))
        self.ps.return_value.stdout = b'docker-compose -f ' + os.fsencode(self.w.folder / init.COMPOSE) + b' up -d factory'
        self.after = lambda args: self.bad.update(self.engine['images']) if args[0] == 'compose' else None
        with self.assertRaisesRegex(update.Blocked, 'Compose is still'):
            self.apply()
        self.bad.clear()
        self.after = lambda args: None
        with self.assertRaisesRegex(update.Blocked, 'Compose is still'):
            self.preview()
        self.ps.return_value.stdout = b''
        self.preview()
        self.ps.return_value.stdout = b'docker-compose -f ' + os.fsencode(self.w.folder / init.COMPOSE) + b' up -d factory'
        with self.assertRaisesRegex(update.Blocked, 'Compose is still'):
            self.apply()
        self.ps.return_value.stdout = b''
        self.resume()

    def test_crash_and_refusals(self):
        self.preview()

        def killed(args):
            if args[0] == 'rm':
                raise SystemExit

        self.after = killed
        with self.assertRaises(SystemExit):
            self.apply()
        self.assertNotIn(update.FACTORY, self.services)
        w = self.w
        refusal = init.probe(w.home, w.kit)['refused']
        self.assertIn('compose down', refusal)
        self.assertIn('update-archive', refusal)
        for action in (lambda: backup.preview(w.home, w.kit, self.source.parent),
                       lambda: backup.restore_preview(w.home, w.kit, self.source, None),
                       lambda: archive_import.preview(self.args, w.home, w.kit)):
            with self.assertRaisesRegex(update.Blocked, 'update-archive'):
                action()
        self.after = lambda args: None
        self.resume()

    def test_stop_during_return_creation(self):
        self.preview()

        def crash(args):
            if args[0] == 'compose':
                factory = self.services[update.FACTORY]
                if factory['image'] == self.original['images']['server']['tag']:
                    factory['state'] = 'created'
                    raise SystemExit
                self.bad.add(factory['image'])

        self.after = crash
        with self.assertRaises(SystemExit):
            self.apply()
        self.after = lambda args: None
        self.resume()

    def test_crash_after_each_write(self):
        write = init.write_json
        for forward, cut in [(True, 1), (True, 2), (True, 3), (False, 3), (False, 4)]:
            with self.subTest(forward=forward, write=cut):
                self.preview()
                writes = []

                def crash(path, doc):
                    write(path, doc)
                    writes.append(path.name)
                    if len(writes) == cut:
                        raise SystemExit

                if not forward:
                    self.bad.add(init.PREFIX + ':' + NEW[:12] + '-' + self.original['arch'])
                with patch.object(init, 'write_json', crash), self.assertRaises(SystemExit):
                    self.apply()
                self.after = lambda args: None
                self.bad.clear()
                if forward and cut == 3:
                    self.assertEqual(self.w.record()['release'], NEW)
                    self.assertEqual(self.preview()['status'], 'NOOP')
                elif not forward and cut == 4:
                    self.assert_old()
                else:
                    self.resume()
                self.args.backup = str(self.source)
                if forward and cut == 3:
                    self.services.clear()
                    self.services.update(copy.deepcopy(self.baseline['engines']['engine-1']['containers']))
                    for name, data in self.files.items():
                        init.kit.atomic(self.w.folder / name, data)

    def test_backup_and_restore(self):
        self.preview()
        self.apply()
        self.args.to = str(self.source.parent)
        self.args.apply = False
        self.args.preview_id = backup.backup(self.args)['preview_id']
        self.args.apply = True
        self.args.source = backup.backup(self.args)['path']
        self.engine.update(containers={}, networks={}, volumes={}, images={})
        self.services = self.engine['containers']
        self.args.context = None
        self.args.apply = False
        leftover = self.w.folder / '.kit-crashed'
        leftover.mkdir()
        (leftover / 'partial').touch()
        self.args.preview_id = backup.restore(self.args)['preview_id']
        self.args.apply = True
        backup.restore(self.args)
        self.assertFalse(leftover.exists())
        self.assertEqual(self.w.record()['release'], NEW)
        self.assertEqual(self.w.record()['state'], 'HEALTHY')
        self.assertEqual(self.services[update.FACTORY]['image_id'], self.w.record()['images']['server']['id'])

    def test_success(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = update.host.main(['update-archive', '--home', self.args.home, '--kit', self.args.kit,
                                     '--backup', self.args.backup, '--json'])
        self.assertEqual(code, 0, out.getvalue())
        self.args.preview_id = json.loads(out.getvalue())['preview_id']
        self.assertEqual(self.apply()['status'], 'UPDATED')
        self.assertEqual(self.w.record()['release'], NEW)
        for db in update.DATABASES:
            service = init.named(db)
            self.assertEqual(self.services[service], self.baseline['engines']['engine-1']['containers'][service])
        self.args.backup = None
        self.assertEqual(self.preview()['status'], 'NOOP')


if __name__ == '__main__':
    unittest.main()
