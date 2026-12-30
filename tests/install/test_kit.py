from contextlib import contextmanager, redirect_stdout
import ctypes
import hashlib
import io
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('kit',Path(__file__).resolve().parents[2]/'tools/kit.py')
k=importlib.util.module_from_spec(spec);spec.loader.exec_module(k)

class KitTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name).resolve();self.src=self.base/'release';self.src.mkdir()
        self.root=self.base/'fake-home'/'toolkit'
        self.release({'docs/a.md':'one','optional/x.md':'optional'})

    def release(self, files, version='1'):
        # Only disposable fixture files, not a real installation.
        for p in self.src.rglob('*'):
            if p.is_file():p.unlink()
        entries=[]
        for name,text in files.items():
            p=self.src/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text)
            entries.append({'path':name,'sha256':k.digest(p.read_bytes()),'component':'optional' if name.startswith('optional/') else 'core'})
        (self.src/'release-manifest.json').write_bytes(k.encode({'schema_version':2,'version':version,'components':{'core':{},'optional':{}},'files':entries}))
        (self.src/'checksums.sha256').write_text(''.join(k.digest(p.read_bytes())+'  '+str(p.relative_to(self.src))+'\n' for p in sorted(self.src.rglob('*')) if p.is_file()))

    def apply(self,components=()):
        p=k.plan(self.src,self.root,components)
        return k.apply(self.src,self.root,components,p['plan_id'])

    def restore(self,tx):
        p=k.rollback_plan(self.root,tx)
        return k.rollback(self.root,tx,p.get('plan_id'))

    def test_recovery_state_clean(self):
        s = k.recovery_state(self.root)
        self.assertEqual(s['state'], 'CLEAN')

    def test_recovery_state_committed(self):
        r = self.apply()
        s = k.recovery_state(self.root)
        self.assertEqual(s['state'], 'COMMITTED')
        self.assertEqual(s['id'], r['transaction'])
        self.assertEqual(s['unproven'], [])

    def test_recovery_state_pending(self):
        self.apply()
        self.release({'docs/a.md': 'two'}, '2')
        orig = k.guarded_write

        def fail(path, *args):
            orig(path, *args)
            raise OSError('after write')

        with patch.object(k, 'guarded_write', side_effect=fail):
            with self.assertRaises(OSError):
                self.apply()
        s = k.recovery_state(self.root)
        self.assertEqual(s['state'], 'PENDING')
        self.assertEqual(s['id'], k.pending(self.root))
        self.assertIn('docs/a.md', s['paths'])

    def test_recovery_state_unreferenced(self):
        orig = k.atomic

        def stop(p, *a, **kw):
            if Path(p).name == 'pending.json':
                raise KeyboardInterrupt()
            return orig(p, *a, **kw)

        with patch.object(k, 'atomic', side_effect=stop):
            with self.assertRaises(KeyboardInterrupt):
                self.apply()
        s = k.recovery_state(self.root, history=())
        self.assertEqual(s['state'], 'UNREFERENCED')
        self.assertIsNotNone(s['id'])
        self.assertIsNone(k.pending(self.root))

    def test_recovery_state_rolled_back(self):
        r = self.apply()
        self.restore(r['transaction'])
        s = k.recovery_state(self.root)
        self.assertEqual(s['state'], 'ROLLED_BACK')
        self.assertEqual(s['id'], r['transaction'])
        self.assertIn('docs', s['paths'])

    def test_recovery_state_rolled_back_selects_new_id(self):
        first = self.apply()['transaction']; self.restore(first)
        second = self.apply()['transaction']; self.restore(second)
        self.assertIsNone(k.recovery_state(self.root, history=())['id'])
        self.assertEqual(second, k.recovery_state(self.root, history=[first])['id'])

    def test_recovery_state_accounts_recorded_restoration_stage(self):
        self.apply()
        self.release({'other/b.md': 'new'}, '2')
        second = self.apply()['transaction']
        target = self.root/'docs/a.md'
        rename = k.rename_exclusive
        def stop(stage, destination):
            if destination != target:
                return rename(stage, destination)
            raise KeyboardInterrupt()
        with patch.object(k, 'rename_exclusive', side_effect=stop), self.assertRaises(KeyboardInterrupt):
            self.restore(second)
        record = k.read_tx(self.root/k.STATE/'receipts'/(second+'.json'))['restorations'][str(target)]
        stage = target.parent/record['stage']
        self.assertTrue(stage.exists())
        s = k.recovery_state(self.root)
        self.assertEqual(('PENDING', second), (s['state'], s['id']))
        self.assertIn(str(stage.relative_to(self.root)), s['paths'])
        self.assertEqual([], s['unproven'])
        stage.write_bytes(b'edited')
        self.assertIn(str(stage.relative_to(self.root)), k.recovery_state(self.root)['unproven'])

    def test_recovery_state_sole_receipt_without_history_has_id(self):
        orig = k.atomic
        def stop(p, *a, **kw):
            if Path(p).name == 'pending.json':
                raise KeyboardInterrupt()
            return orig(p, *a, **kw)
        with patch.object(k, 'atomic', side_effect=stop), self.assertRaises(KeyboardInterrupt):
            self.apply()
        receipts = list((self.root/k.STATE/'receipts').glob('*.json'))
        self.assertEqual(1, len(receipts))
        s = k.recovery_state(self.root)
        self.assertEqual(('UNREFERENCED', receipts[0].stem), (s['state'], s['id']))
        self.assertIsNone(k.recovery_state(self.root, history=[receipts[0].stem])['id'])

    def test_recovery_state_reports_plan_ids(self):
        p = k.plan(self.src, self.root, ())
        r = k.apply(self.src, self.root, (), p['plan_id'])
        self.assertEqual({r['transaction']: p['plan_id']}, k.recovery_state(self.root)['plans'])

    def test_recovery_state_refuses_unproven_setup(self):
        state = lambda: self.root / k.STATE
        def receipt():
            return next((state() / 'receipts').glob('*.json'))
        cases = {
            'group-writable receipts': lambda: os.chmod(state() / 'receipts', 0o770),
            'other-writable state': lambda: os.chmod(state(), 0o702),
            'nonempty lock': lambda: (state() / 'lock').write_text('x'),
            'lock directory': lambda: (state() / 'lock').mkdir(),
            'object with other content': lambda: (state() / 'objects' / ('0' * 64)).write_bytes(b'x'),
            'hard-linked receipt': lambda: os.link(receipt(), self.base / 'extra-link'),
            'symlinked installed record': lambda: (
                os.replace(state() / 'installed.json', self.base / 'moved.json'),
                os.symlink(self.base / 'moved.json', state() / 'installed.json')),
        }
        for name, damage in cases.items():
            with self.subTest(name):
                self.root = self.base / ('setup-' + name.replace(' ', '-'))
                self.apply()
                (state() / 'objects').mkdir(mode=0o700, exist_ok=True)
                if (state() / 'lock').exists() and name == 'lock directory':
                    (state() / 'lock').unlink()
                self.assertEqual('COMMITTED', k.recovery_state(self.root)['state'])
                damage()
                self.assertEqual('AMBIGUOUS', k.recovery_state(self.root)['state'])
                if os.path.lexists(self.base / 'extra-link'):
                    os.unlink(self.base / 'extra-link')

    def test_recovery_state_accepts_older_0755_setup(self):
        self.apply()
        for name in ('receipts', 'objects'):
            d = self.root / k.STATE / name
            d.mkdir(mode=0o700, exist_ok=True)
            os.chmod(d, 0o755)
        self.assertEqual('COMMITTED', k.recovery_state(self.root)['state'])

    def test_recovery_state_ambiguous_and_read_only(self):
        self.apply()
        (self.root / k.STATE / 'receipts' / 'junk.txt').write_text('x')
        before = sorted((str(p), p.lstat().st_mtime_ns) for p in self.root.rglob('*'))
        s = k.recovery_state(self.root)
        after = sorted((str(p), p.lstat().st_mtime_ns) for p in self.root.rglob('*'))
        self.assertEqual(s['state'], 'AMBIGUOUS')
        self.assertEqual(before, after)

    def test_private_setup_directories(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        self.apply()
        for name in ('receipts', 'objects'):
            self.assertEqual((self.root / k.STATE / name).stat().st_mode & 0o777, 0o700)

    def test_python_approval_plan_apply_drift_and_noop(self):
        identity = {'path': '/fixture/python', 'resolved': '/fixture/python-3.13', 'sha256': 'a' * 64}
        with patch.object(k, 'interpreter_identity', return_value=identity) as observed, patch('subprocess.run') as probe:
            plan = k.python_plan(self.root, identity['path'])
            self.assertFalse(self.root.exists())
            probe.assert_not_called()
            self.assertEqual('APPLIED', k.python_set(self.root, identity['path'], plan['plan_id'])['status'])
            probe.assert_called_once()
            self.assertEqual([identity['resolved'], '-I', '-B'], probe.call_args.args[0][:3])
            self.assertEqual('-c', probe.call_args.args[0][3])
            self.assertEqual(dict(env={}, stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=True),
                             probe.call_args.kwargs)
            pin = k.read_pin(self.root)
            self.assertEqual(0o600, (self.root / k.STATE / k.HOST).stat().st_mode & 0o777)
            equal = k.python_plan(self.root, identity['path'])
            self.assertEqual('NOOP', k.python_set(self.root, identity['path'], equal['plan_id'])['status'])
            self.assertEqual(pin, k.read_pin(self.root))
            probe.assert_called_once()
            self.assertEqual(identity['path'], k.approved_interpreter(self.root))
            with self.assertRaisesRegex(ValueError, 'differs'):
                k.approved_interpreter(self.root, '/fixture/other')
            observed.return_value = dict(identity, resolved='/fixture/retarget')
            with self.assertRaisesRegex(ValueError, 'interpreter changed'):
                k.approved_interpreter(self.root)
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(1, k.python_main(['status', '--root', str(self.root)]))
            self.assertIn('interpreter changed', output.getvalue())
            with self.assertRaisesRegex(ValueError, 'stale'):
                k.python_set(self.root, identity['path'], equal['plan_id'])
            probe.assert_called_once()
            updated = k.python_plan(self.root, identity['path'])
            probe.side_effect = lambda *a, **kw: setattr(observed, 'return_value', identity)
            with self.assertRaisesRegex(ValueError, 'changed during probe'):
                k.python_set(self.root, identity['path'], updated['plan_id'])
            self.assertEqual(pin, k.read_pin(self.root))

    def test_python_approval_binds_each_axis_and_probe_failures(self):
        import subprocess as sp
        identity = {'path': '/fixture/python', 'resolved': '/fixture/python-3.13', 'sha256': 'a' * 64}
        with patch.object(k, 'interpreter_identity', return_value=identity) as observed, patch('subprocess.run') as probe:
            base = k.python_plan(self.root, identity['path'])
            for axis, change in (('requested spelling', dict(identity, path='/fixture/python3')),
                                 ('resolved target', dict(identity, resolved='/fixture/python-3.14')),
                                 ('candidate digest', dict(identity, sha256='b' * 64))):
                with self.subTest(axis=axis):
                    observed.return_value = change
                    with self.assertRaisesRegex(ValueError, 'stale'):
                        k.python_set(self.root, identity['path'], base['plan_id'])
            observed.return_value = identity
            (self.root / k.STATE).mkdir(parents=True, mode=0o700)
            k.atomic(self.root / k.STATE / k.HOST, k.encode({'schema': 1, 'python': dict(identity, sha256='c' * 64, approved_at='x')}))
            with self.assertRaisesRegex(ValueError, 'stale'):  # Only the prior pin changed.
                k.python_set(self.root, identity['path'], base['plan_id'])
            (self.root / k.STATE / k.HOST).unlink()
            lock = k.lock
            def drifting(root):
                observed.return_value = dict(identity, sha256='d' * 64); return lock(root)
            with patch.object(k, 'lock', side_effect=drifting), self.assertRaisesRegex(ValueError, 'changed before lock'):
                k.python_set(self.root, identity['path'], base['plan_id'])
            observed.return_value = identity
            probe.assert_not_called()
            for error in (sp.CalledProcessError(1, 'probe'), sp.TimeoutExpired('probe', 5), OSError('missing')):
                with self.subTest(error=type(error).__name__):
                    probe.side_effect = error
                    with self.assertRaisesRegex(ValueError, 'probe failed'):
                        k.python_set(self.root, identity['path'], base['plan_id'])
                    self.assertIsNone(k.read_pin(self.root))
            probe.side_effect = None
            for flags in (['--plan-id', base['plan_id']], ['--exclusive-window']):
                with self.subTest(flags=flags), redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(1, k.python_main(['set', '--root', str(self.root), identity['path'], *flags]))
                self.assertIn('STALE_OR_MISSING_PLAN', out.getvalue())
            self.assertIsNone(k.read_pin(self.root))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(0, k.python_main(['set', '--root', str(self.root), identity['path'],
                                                   '--plan-id', base['plan_id'], '--exclusive-window']))
            self.assertEqual(identity, {key: k.read_pin(self.root)[key] for key in identity})

    def test_python_probe_version_boundary(self):
        identity = {'path': '/fixture/python', 'resolved': '/fixture/python', 'sha256': 'a' * 64}
        host = self.root / k.STATE / k.HOST
        version = (3, 12, 0)

        def probe(argv, **options):
            fake_sys = SimpleNamespace(version_info=version, exit=sys.exit)
            def import_sys(name, *args):
                self.assertEqual('sys', name)
                return fake_sys
            # Execute the actual probe expression with synthetic sys.version_info.
            with self.assertRaises(SystemExit) as result:
                exec(argv[4], {'__builtins__': {'__import__': import_sys}})
            code = result.exception.code
            if code and options.get('check'):
                raise subprocess.CalledProcessError(code, argv)
            return subprocess.CompletedProcess(argv, code)

        with patch.object(k, 'interpreter_identity', return_value=identity), patch('subprocess.run', side_effect=probe) as run:
            plan = k.python_plan(self.root, identity['path'])
            with self.assertRaisesRegex(ValueError, 'probe failed'):
                k.python_set(self.root, identity['path'], plan['plan_id'])
            self.assertFalse(host.exists())
            version = (3, 13, 0)
            self.assertEqual('APPLIED', k.python_set(self.root, identity['path'], plan['plan_id'])['status'])
            self.assertTrue(host.exists())
            self.assertEqual(2, run.call_count)

    def test_python_approval_holds_lock_through_postcheck_and_write(self):
        identity = {'path': '/fixture/python', 'resolved': '/fixture/python', 'sha256': 'a' * 64}
        events = []
        held = False
        atomic = k.atomic

        @contextmanager
        def lock(root):
            nonlocal held
            self.assertEqual(self.root, root)
            self.assertFalse(held)
            held = True; events.append('enter')
            try:
                yield
            finally:
                held = False; events.append('exit')

        def observe(path):
            self.assertEqual(identity['path'], path)
            if events: self.assertTrue(held)
            events.append('identity')
            return identity

        def probe(*args, **kwargs):
            self.assertTrue(held); events.append('probe')

        def write(path, raw):
            self.assertTrue(held)
            self.assertEqual(self.root/k.STATE/k.HOST, path)
            events.append('write'); atomic(path, raw)

        with patch.object(k, 'interpreter_identity', return_value=identity):
            plan = k.python_plan(self.root, identity['path'])
        with patch.object(k, 'lock', side_effect=lock), patch.object(k, 'interpreter_identity', side_effect=observe), \
                patch('subprocess.run', side_effect=probe), patch.object(k, 'atomic', side_effect=write):
            self.assertEqual('APPLIED', k.python_set(self.root, identity['path'], plan['plan_id'])['status'])
        self.assertEqual(['identity', 'enter', 'identity', 'probe', 'identity', 'write', 'exit'], events)

    def test_first_unpinned_cli_install_requires_fresh_root(self):
        self.root.mkdir(parents=True)
        foreign = self.root / 'owner.txt'; foreign.write_text('owner')
        result = subprocess.run([sys.executable, '-B', k.__file__, 'install', '--root', str(self.root),
                                 '--package', str(self.src)], capture_output=True, text=True)
        self.assertEqual(1, result.returncode, result.stdout)
        self.assertIn('fresh root', result.stdout)
        self.assertEqual('owner', foreign.read_text())
        self.assertFalse((self.root / k.STATE).exists())

    def test_non_embedding_payload_and_vendor_writes_survive_pin_drift(self):
        self.apply()
        pin = {'path': '/fixture/missing-python', 'resolved': '/fixture/missing-python',
               'sha256': '0' * 64, 'approved_at': 'fixture'}
        k.atomic(self.root / k.STATE / k.HOST, k.encode({'schema': 1, 'python': pin}))
        self.release({'docs/a.md': 'updated'}, '2')
        result = self.apply()
        self.assertEqual('APPLIED', result['status'])
        self.assertEqual('ROLLED_BACK', self.restore(result['transaction'])['status'])
        vendor = k._sibling('vendors')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, vendor.main(['add', '--root', str(self.root), '--name', 'codex',
                                           '--host', 'codex-cli', '--from-example', 'codex', '--apply'], k))
            self.assertEqual(0, vendor.main(['assign', '--root', str(self.root), '--role', 'coder=codex:balanced', '--apply'], k))
        self.assertEqual(pin, k.read_pin(self.root))

    def test_host_pin_requires_private_regular_file(self):
        pin = self.root / k.STATE / k.HOST
        k.atomic(pin, k.encode({'schema': 1, 'python': {'path': '/fixture/python',
                 'resolved': '/fixture/python', 'sha256': 'a' * 64, 'approved_at': 'fixture'}}))
        self.assertIsNotNone(k.read_pin(self.root))
        os.link(pin, pin.with_suffix('.link'))
        with self.assertRaises(ValueError): k.read_pin(self.root)
        pin.with_suffix('.link').unlink()
        pin.chmod(0o644)
        with self.assertRaises(ValueError): k.read_pin(self.root)

    def test_interpreter_effect_table_matches_command_choices(self):
        import argparse
        def parser_args(parser, *args, **kwargs):
            sub = next((action for action in parser._actions if isinstance(action, argparse._SubParsersAction)), None)
            choices = set(sub.choices) if sub else set(next(a.choices for a in parser._actions if a.choices))
            raise Captured(choices)
        class Captured(Exception): pass
        calls = {'kit': k.main, 'python': lambda: k.python_main([]),
                 'projects': lambda: k._sibling('projects').main([]),
                 'vendors': lambda: k._sibling('vendors').parse([]),
                 'connect-capture': lambda: k._sibling('connect-capture').main([]),
                 'worker_repair': lambda: k._sibling('worker_repair').main([])}
        with patch('sys.argv', ['kit.py']), patch.object(argparse.ArgumentParser, 'parse_args', parser_args):
            for name, call in calls.items():
                with self.subTest(name=name), self.assertRaises(Captured) as captured:
                    call()
                expected = set(k.INTERPRETER_EFFECTS[name])
                if name == 'kit': expected -= {'python', 'project', 'vendor'}
                self.assertEqual(expected, captured.exception.args[0])

    def test_skills_explicit_interpreter_ignores_path_decoy(self):
        tools = Path(k.__file__).parent
        target = self.base / 'discovery'; target.mkdir()
        decoy = self.base / 'bin'; decoy.mkdir()
        fake = decoy / 'python3'; fake.write_text('#!/bin/sh\nexit 97\n'); fake.chmod(0o755)
        env = {**os.environ, 'HOME': str(self.base), 'PATH': str(decoy) + ':/usr/bin:/bin'}
        result = subprocess.run(['/bin/sh', str(tools / 'connect-skills.sh'), '--dry-run', '--python',
                                 sys.executable, str(target)], env=env, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(list(target.iterdir()))
        # A real (non-dry) run with a home binding takes the owner and link branches.
        marker = self.base / 'decoy-ran'
        fake.write_text(f'#!/bin/sh\ntouch {marker}\nexit 97\n')
        owner = self.base / '.agents/.ai-factory-instructions/owner.json'; owner.parent.mkdir(parents=True)
        owner.write_text(json.dumps({'schema': 1, 'root': str(tools.parent.resolve())}))
        result = subprocess.run(['/bin/sh', str(tools / 'connect-skills.sh'), '--python', sys.executable, str(target)],
                                env=env, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(list(target.iterdir()))
        self.assertFalse(marker.exists())

    def test_root_worktree_gitfile_is_excluded_without_following_target(self):
        (self.src/'.git').write_text('gitdir: /nonexistent/private/git/worktrees/example\n')
        _, files, _ = k.payload(self.src, [])
        self.assertNotIn('.git', files)
        self.assertIn('docs/a.md', files)

    def test_gitfile_does_not_hide_other_or_nested_files(self):
        (self.src/'.git').write_text('gitdir: ../metadata\n')
        for name in ['extra.txt', '.git-other', 'docs/.git', 'docs/nested/.git/config']:
            with self.subTest(name=name):
                p = self.src/name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text('unlisted')
                with self.assertRaises(ValueError): k.payload(self.src, [])
                p.unlink()

    def test_invalid_root_gitfile_blocks(self):
        p = self.src/'.git'
        for value in ['unrelated file', 'gitdir: \n', 'gitdir: ../meta\nextra', 'gitdir: ../meta\x00']:
            p.write_text(value)
            with self.assertRaises(ValueError): k.payload(self.src, [])
        p.unlink(); p.symlink_to(self.src/'docs/a.md')
        with self.assertRaises(ValueError): k.payload(self.src, [])
        p.unlink(); p.symlink_to(self.src/'docs', target_is_directory=True)
        with self.assertRaises(ValueError): k.payload(self.src, [])
        p.unlink(); os.link(self.src/'docs/a.md', p)
        with self.assertRaises(ValueError): k.payload(self.src, [])

    def test_plan_no_writes_and_optional_selection(self):
        p=k.plan(self.src,self.root)
        self.assertFalse(self.root.exists());self.assertNotIn('optional/x.md',p['files'])
        self.assertIn('optional/x.md',k.plan(self.src,self.root,['optional'])['files'])

    def test_install_repeat_noop(self):
        result=self.apply();self.assertEqual('APPLIED',result['status'])
        self.assertEqual('one',(self.root/'docs/a.md').read_text())
        self.assertEqual('NOOP',self.apply()['status'])

    def test_update_then_rollback_restores_managed_preserves_foreign(self):
        self.apply();(self.root/'personal.txt').write_text('owner')
        self.release({'docs/a.md':'two','docs/b.md':'new'},'2')
        tx=self.apply()['transaction'];self.assertEqual('two',(self.root/'docs/a.md').read_text())
        self.restore(tx);self.assertEqual('one',(self.root/'docs/a.md').read_text())
        self.assertFalse((self.root/'docs/b.md').exists());self.assertEqual('owner',(self.root/'personal.txt').read_text())
        self.assertEqual('NOOP',self.restore(tx)['status'])

    def test_consecutive_rollbacks_after_kit_restored_file(self):
        for variant in ('changed', 'removed', 'interrupted', 'foreign', 'staged-replacement'):
            with self.subTest(variant=variant):
                self.root = self.base/variant; target = self.root/'docs/a.md'
                self.release({'docs/a.md': 'one', 'optional/x.md': 'optional'})
                first = self.apply()['transaction']
                self.release({'docs/b.md': 'new'} if variant == 'removed' else {'docs/a.md': 'two'}, '2')
                second = self.apply()['transaction']
                if variant == 'removed':
                    self.assertFalse(target.exists())
                if variant == 'interrupted':  # stop after the restoring rename, before the v1 record update
                    with patch.object(k, 'adopt_restoration', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                        self.restore(second)
                    self.assertEqual('one', target.read_text())
                if variant == 'staged-replacement':
                    resume = k.resume_restoration
                    def stop(path, record):
                        if path == target:
                            raise KeyboardInterrupt()
                        resume(path, record)
                    with patch.object(k, 'resume_restoration', side_effect=stop), self.assertRaises(KeyboardInterrupt):
                        self.restore(second)
                    self.assertEqual('two', target.read_text())
                    record = k.read_tx(self.root/k.STATE/'receipts'/(second+'.json'))['restorations'][str(target)]
                    stage = target.parent/record['stage']
                    self.assertTrue(stage.exists())
                self.assertEqual('ROLLED_BACK', self.restore(second)['status'])
                if variant == 'staged-replacement':
                    self.assertEqual(record['identity']['ino'], target.stat().st_ino)
                    self.assertFalse(stage.exists())
                self.assertEqual('one', target.read_text())
                if variant == 'foreign':  # equal bytes on an inode no record names
                    replacement = target.with_name('replacement'); replacement.write_text('one'); replacement.chmod(0o644)
                    os.replace(replacement, target)
                    with self.assertRaises(ValueError): self.restore(first)
                    self.assertEqual('one', target.read_text())
                else:
                    self.assertEqual('ROLLED_BACK', self.restore(first)['status'])
                    self.assertFalse(target.exists())

    def test_deep_root_receipt_stays_readable_and_oversize_is_refused_early(self):
        # A lowered reader limit keeps the fixture small; per-file parent chains would exceed it.
        self.release({f'docs/f{n:02d}.md': str(n) for n in range(40)})
        self.root = self.base.joinpath(*['d'] * 50, 'toolkit')
        with patch.object(k, 'MAX', 30_000):
            with self.assertRaisesRegex(ValueError, 'reader limit'): self.apply()
        self.assertFalse(self.root.exists()); self.assertFalse((self.root/k.STATE/'lock').exists())
        self.assertFalse((self.root/'docs').exists()); self.assertIsNone(k.pending(self.root))
        self.assertFalse((self.root/k.STATE/'receipts').exists())
        with patch.object(k, 'MAX', 80_000):
            tx = self.apply()['transaction']
            self.assertEqual('ROLLED_BACK', self.restore(tx)['status'])
        self.assertFalse((self.root/'docs/f00.md').exists())

    def test_previous_format_rollback_growth_is_refused_before_writes(self):
        # A receipt without creation evidence, as the previous format wrote, was issued without a growth bound.
        self.release({f'docs/f{n:02d}.md': 'one' for n in range(20)}); self.apply()
        self.release({f'docs/f{n:02d}.md': 'two' for n in range(20)}, '2'); tx = self.apply()['transaction']
        txn = self.root/k.STATE/'receipts'/(tx+'.json')
        legacy = k.read_tx(txn); del legacy['creations']; k.write_tx(txn, legacy)
        snapshot = lambda: {p: (p.read_bytes(), p.stat().st_ino) for p in sorted(self.root.rglob('*')) if p.is_file()}
        before = snapshot()
        with patch.object(k, 'MAX', txn.stat().st_size + 200):
            with self.assertRaisesRegex(ValueError, 'reader limit'): k.rollback_plan(self.root, tx)
            with self.assertRaisesRegex(ValueError, 'reader limit'): k.rollback(self.root, tx, '0'*64)
        self.assertEqual(before, snapshot()); self.assertIsNone(k.pending(self.root))
        self.release({f'docs/f{n:02d}.md': 'three' for n in range(20)}, '3')
        later = self.apply()['transaction']; self.assertEqual('three', (self.root/'docs/f00.md').read_text())
        self.assertEqual('ROLLED_BACK', self.restore(later)['status'])
        self.assertEqual('ROLLED_BACK', self.restore(tx)['status'])
        self.assertEqual('one', (self.root/'docs/f19.md').read_text())

    def test_terminal_receipt_is_bounded_when_no_changes_remain(self):
        # The previous format stopped after installed.json and before its final receipt write: every file is at its
        # preimage, but the receipt still says APPLIED and pending is set. ROLLED_BACK adds four bytes.
        for spare, completes in ((0, False), (3, False), (4, True)):
            with self.subTest(spare=spare):
                self.tmp.cleanup(); self.setUp()
                self.release({f'docs/f{n}.md': 'one' for n in range(3)}); first = self.apply()['transaction']
                self.release({f'docs/f{n}.md': 'two' for n in range(3)}, '2'); tx = self.apply()['transaction']
                state = self.root/k.STATE; txn = state/'receipts'/(tx+'.json')
                for name in (first, tx):  # both receipts in the previous format
                    path = state/'receipts'/(name+'.json'); old = k.read_tx(path); del old['creations']; k.write_tx(path, old)
                legacy = k.read_tx(txn)
                self.assertLess((state/'receipts'/(first+'.json')).stat().st_size, txn.stat().st_size)
                for e in legacy['plan']['changes']:
                    target = self.root/e['path']; target.write_bytes((state/'objects'/e['before']['sha256']).read_bytes())
                    os.chmod(target, e['before']['mode'])
                k.atomic(state/'installed.json', k.encode(legacy['before']))
                k.atomic(state/'pending.json', k.encode({'id': tx}))
                snapshot = lambda: {p: (p.read_bytes(), p.stat().st_ino) for p in sorted(self.root.rglob('*')) if p.is_file()}
                before = snapshot()
                with patch.object(k, 'MAX', txn.stat().st_size + spare):
                    if completes:
                        self.assertEqual('ROLLED_BACK', self.restore(tx)['status'])
                        self.assertEqual('ROLLED_BACK', k.read_tx(txn)['status']); self.assertIsNone(k.pending(self.root))
                        self.assertEqual('NOOP', self.restore(tx)['status'])
                    else:
                        with self.assertRaisesRegex(ValueError, 'reader limit'): k.rollback_plan(self.root, tx)
                        with self.assertRaisesRegex(ValueError, 'reader limit'): k.rollback(self.root, tx, '0'*64)
                        self.assertEqual(before, snapshot()); self.assertEqual(tx, k.pending(self.root))
                        self.assertEqual('APPLIED', k.read_tx(txn)['status'])

    def test_oversize_install_allows_smaller_retry(self):
        self.release({'docs/a.md': 'one', **{f'optional/f{n}.md': str(n) for n in range(40)}})
        with patch.object(k, 'MAX', 20_000):
            with self.assertRaisesRegex(ValueError, 'reader limit'):
                self.apply(('core', 'optional'))
            self.assertFalse(self.root.exists())
            self.assertFalse((self.root/k.STATE/'lock').exists())
            self.assertEqual('APPLIED', self.apply(('core',))['status'])

    def test_resumed_rollback_validates_restored_objects(self):
        rename = k.rename_exclusive
        for variant in ('valid', 'edited-stage', 'equal-stage-inode', 'foreign-destination',
                        'equal-target-inode', 'replaced-parent'):
            with self.subTest(variant=variant):
                self.root = self.base/variant
                self.release({'docs/a.md': 'one'})
                first = self.apply()['transaction']
                self.release({'other/b.md': 'new'}, '2')
                second = self.apply()['transaction']
                target = self.root/'docs/a.md'
                def stop(stage, destination):
                    if destination != target:
                        return rename(stage, destination)
                    if variant == 'equal-target-inode':
                        rename(stage, destination)
                    raise KeyboardInterrupt()
                with patch.object(k, 'rename_exclusive', side_effect=stop), self.assertRaises(KeyboardInterrupt):
                    self.restore(second)
                record = k.read_tx(self.root/k.STATE/'receipts'/(second+'.json'))['restorations'][str(target)]
                stage = target.parent/record['stage']
                if variant == 'valid':
                    self.assertEqual('ROLLED_BACK', self.restore(second)['status'])
                    self.assertEqual(record['identity']['ino'], target.stat().st_ino)
                    self.assertFalse(stage.exists())
                    self.assertEqual('ROLLED_BACK', self.restore(first)['status'])
                    continue
                selected = target if target.exists() else stage
                if variant == 'edited-stage':
                    stage.write_bytes(b'edited')
                elif variant.startswith('equal'):
                    replacement = selected.with_name('replacement')
                    replacement.write_bytes(selected.read_bytes()); replacement.chmod(0o644)
                    os.replace(replacement, selected)
                elif variant == 'foreign-destination':
                    target.write_bytes(stage.read_bytes()); target.chmod(0o644)
                else:
                    moved = target.parent.with_name('old-parent')
                    target.parent.rename(moved); target.parent.mkdir()
                    (moved/stage.name).rename(stage)
                before = {p: k.object_identity(p) for p in (stage, target) if p.exists()}
                with self.assertRaises(ValueError):
                    self.restore(second)
                self.assertEqual(before, {p: k.object_identity(p) for p in (stage, target) if p.exists()})

    def die_at_restoring_rename(self, tx, target, after):
        """Roll back tx in a child process that exits at target's restoring rename, without Python cleanup."""
        rename = k.rename_exclusive
        def stop(stage, destination):
            if destination != target: return rename(stage, destination)
            if after: rename(stage, destination)
            os._exit(0)
        pid = os.fork()
        if pid == 0:
            try:
                with patch.object(k, 'rename_exclusive', side_effect=stop): self.restore(tx)
            finally:
                os._exit(1)
        self.assertEqual(0, os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))

    def test_restoration_without_creating_receipt_is_recorded(self):
        # v1 creates docs/a.md, v2 replaces it, v3 removes it: undoing v3 restores v2 bytes,
        # which no earlier receipt created, so only the restoration record can name the stage.
        for after in (False, True):
            with self.subTest(after=after):
                self.root = self.base/('after' if after else 'before'); target = self.root/'docs/a.md'
                self.release({'docs/a.md': 'one'}); first = self.apply()['transaction']
                self.release({'docs/a.md': 'two'}, '2'); second = self.apply()['transaction']
                self.release({'other/b.md': 'new'}, '3'); third = self.apply()['transaction']
                self.die_at_restoring_rename(third, target, after)
                if not after:
                    self.assertEqual('ROLLED_BACK', self.restore(third)['status'])
                    self.assertEqual('two', target.read_text())
                    self.assertFalse(list(self.root.rglob('.kit-*')))
                    self.assertEqual('ROLLED_BACK', self.restore(second)['status'])
                    self.assertEqual('ROLLED_BACK', self.restore(first)['status'])
                    self.assertFalse(target.exists())
                    continue
                replacement = target.with_name('replacement'); replacement.write_text('two'); replacement.chmod(0o644)
                os.replace(replacement, target); before = k.object_identity(target)
                with self.assertRaises(ValueError): self.restore(third)
                self.assertEqual(before, k.object_identity(target))

    def test_staged_replacement_refuses_substituted_destination(self):
        self.release({'docs/a.md': 'one'}); self.apply()
        self.release({'docs/a.md': 'two'}, '2'); second = self.apply()['transaction']
        target = self.root/'docs/a.md'; resume = k.resume_restoration
        def stop(path, record):
            if path == target: raise KeyboardInterrupt()
            resume(path, record)
        with patch.object(k, 'resume_restoration', side_effect=stop), self.assertRaises(KeyboardInterrupt):
            self.restore(second)
        record = k.read_tx(self.root/k.STATE/'receipts'/(second+'.json'))['restorations'][str(target)]
        stage = target.parent/record['stage']
        replacement = target.with_name('replacement'); replacement.write_text('two'); replacement.chmod(0o644)
        os.replace(replacement, target)
        before = {p: k.object_identity(p) for p in (stage, target)}
        with patch.object(k.os, 'replace', side_effect=AssertionError('replaced')):
            with self.assertRaises(ValueError): self.restore(second)
        self.assertEqual(before, {p: k.object_identity(p) for p in (stage, target)})

    def test_creation_stage_is_exclusive_and_synced_before_record_and_rename(self):
        target = self.root/'docs/a.md'; data = b'one'; events = []
        real_open, real_fsync, rename = os.open, os.fsync, k.rename_exclusive
        def opened(path, flags, *args):
            fd = real_open(path, flags, *args); events.append(('open', Path(path), flags)); return fd
        def synced(fd):
            info = os.fstat(fd); events.append(('fsync', (info.st_dev, info.st_ino))); return real_fsync(fd)
        def renamed(stage, destination):
            events.append(('rename', Path(stage))); return rename(stage, destination)
        def remember(name, record):
            events.append(('record', record['stage']))
        with patch.object(k.os, 'open', side_effect=opened), patch.object(k.os, 'fsync', side_effect=synced), \
                patch.object(k, 'rename_exclusive', side_effect=renamed):
            k.create_new(target, {'sha256': k.digest(data), 'mode': 0o644}, data, remember)
        info = target.stat(); identity = (info.st_dev, info.st_ino)
        record = next(n for n, e in enumerate(events) if e[0] == 'record')
        stage = events[record][1]
        opens = [n for n, e in enumerate(events) if e[0] == 'open' and e[1].name == stage]
        self.assertEqual(1, len(opens))
        self.assertEqual(target.parent, events[opens[0]][1].parent)
        self.assertEqual(os.O_CREAT | os.O_EXCL, events[opens[0]][2] & (os.O_CREAT | os.O_EXCL))
        synced_stage = [n for n, e in enumerate(events) if e == ('fsync', identity)]
        self.assertTrue(synced_stage and opens[0] < synced_stage[0] < record)
        renames = [n for n, e in enumerate(events) if e[0] == 'rename']
        self.assertEqual(1, len(renames)); self.assertEqual(stage, events[renames[0]][1].name)
        self.assertLess(record, renames[0])
        self.assertEqual('one', target.read_text())

    def test_publication_is_one_native_exclusive_rename(self):
        real = ctypes.CDLL(None, use_errno=True); calls = []
        class Libc:
            def __getattr__(self, name):
                function = getattr(real, name)
                def observed(*args):
                    calls.append((name, args)); return function(*args)
                return observed
        with patch.object(k.ctypes, 'CDLL', return_value=Libc()), \
                patch.object(k.os, 'link', side_effect=AssertionError('two-name publication')):
            self.assertEqual('APPLIED', self.apply()['status'])
        target = self.root/'docs/a.md'
        flags = {'renamex_np': (2, 0x4), 'renameat2': (4, 1)}  # RENAME_EXCL, RENAME_NOREPLACE
        published = [(name, args) for name, args in calls if os.fsencode(str(target)) in args]
        self.assertEqual(1, len(published))
        name, args = published[0]
        self.assertEqual(flags[name][1], args[flags[name][0]])
        self.assertEqual(1, target.stat().st_nlink); self.assertEqual('one', target.read_text())
        self.assertFalse(list(self.root.rglob('.kit-*')))

    def test_removal_and_optional_component_rollback(self):
        self.apply(['optional']);self.release({'docs/b.md':'new'},'2')
        tx=self.apply()['transaction'];self.assertFalse((self.root/'docs/a.md').exists())
        self.assertFalse((self.root/'optional/x.md').exists())
        self.restore(tx);self.assertEqual('one',(self.root/'docs/a.md').read_text())
        self.assertTrue((self.root/'optional/x.md').exists())

    def test_local_edit_blocks_update(self):
        self.apply();(self.root/'docs/a.md').write_text('owner edit')
        self.release({'docs/a.md':'two'},'2')
        with self.assertRaises(ValueError):k.plan(self.src,self.root)
        self.assertEqual('owner edit',(self.root/'docs/a.md').read_text())

    def test_unmanaged_collision_even_identical(self):
        p=self.root/'docs/a.md';p.parent.mkdir(parents=True);p.write_text('one')
        with self.assertRaises(ValueError):k.plan(self.src,self.root)
        self.assertFalse((self.root/k.STATE).exists())

    def test_stale_plan_and_race_before_write_preserved(self):
        self.apply();self.release({'docs/a.md':'two'},'2');p=k.plan(self.src,self.root)
        (self.root/'docs/a.md').write_text('owner')
        with self.assertRaises(ValueError):k.apply(self.src,self.root,[],p['plan_id'])
        (self.root/'docs/a.md').write_text('one');p=k.plan(self.src,self.root)
        orig=k.guarded_write
        def raced(path,*args):
            if path.name=='a.md':path.write_text('concurrent')
            return orig(path,*args)
        with patch.object(k,'guarded_write',side_effect=raced):
            with self.assertRaises(ValueError):k.apply(self.src,self.root,[],p['plan_id'])
        self.assertEqual('concurrent',(self.root/'docs/a.md').read_text())
        with self.assertRaises(ValueError):k.rollback_plan(self.root,k.pending(self.root))

    def test_partial_apply_can_rollback(self):
        self.apply();self.release({'docs/a.md':'two','docs/b.md':'new'},'2')
        orig=k.guarded_write;calls=[]
        def fail(path,*args):
            calls.append(path)
            if len(calls)==2:raise OSError('fixture injected IO failure')
            return orig(path,*args)
        with patch.object(k,'guarded_write',side_effect=fail):
            with self.assertRaises(OSError):self.apply()
        tx=k.pending(self.root);self.assertIsNotNone(tx)
        with self.assertRaises(ValueError):k.plan(self.src,self.root)
        self.restore(tx);self.assertEqual('one',(self.root/'docs/a.md').read_text())
        self.assertIsNone(k.pending(self.root))

    def test_crash_after_publication_before_receipt_progress(self):
        self.apply();self.release({'docs/a.md':'two'},'2');orig=k.guarded_write
        def fail(path,*args):orig(path,*args);raise OSError('after write')
        with patch.object(k,'guarded_write',side_effect=fail):
            with self.assertRaises(OSError):self.apply()
        self.restore(k.pending(self.root));self.assertEqual('one',(self.root/'docs/a.md').read_text())

    def test_apply_receipt_bytes_at_every_write(self):
        atomic, write_tx = k.atomic, k.write_tx

        def capture(path, tx):
            nonlocal live
            if live is None:
                live = tx
            write_tx(path, tx)

        def check(path, data, *args, **kwargs):
            nonlocal writes
            if path.parent == self.root/k.STATE/'receipts':
                expected = k.encode({**live, 'integrity': k.digest(k.encode(live))})
                self.assertEqual(expected, data)
                writes += 1
            return atomic(path, data, *args, **kwargs)

        added = {'docs/é".md': 'quoted', 'docs/b.md': 'new'}
        for files in ({'docs/a.md': 'one', 'docs/old.md': 'old'},
                      {'docs/a.md': 'two', **added}, added):
            with self.subTest(files=files):
                self.release(files)
                changes = k.plan(self.src, self.root)['changes']
                creations = sum(e['before'] is None for e in changes)
                live, writes = None, 0
                with patch.object(k, 'write_tx', capture), patch.object(k, 'atomic', check):
                    self.apply()
                self.assertEqual(writes, 2 + len(changes) + creations)

    def test_later_creation_stop_rollback_retry(self):
        rename = k.rename_exclusive
        for published in (False, True):
            with self.subTest(published=published):
                self.root = self.base/str(published)
                self.release({'a': 'old'})
                self.apply()
                self.release({'a': 'changed', 'b': 'first', 'c': 'second'}, '2')

                def stop(stage, target):
                    if target.name != 'c' or published:
                        rename(stage, target)
                    if target.name == 'c':
                        raise KeyboardInterrupt()

                with patch.object(k, 'rename_exclusive', stop), self.assertRaises(KeyboardInterrupt):
                    self.apply()
                ident = k.pending(self.root)
                tx = k.read_tx(self.root/k.STATE/'receipts'/(ident+'.json'))
                self.assertIn('a', tx['applied'])
                self.assertIn('b', tx['applied'])
                self.assertNotIn('c', tx['applied'])
                target = self.root/'c'
                stage = self.root/tx['creations'][str(target)]['stage']
                self.assertEqual(target.exists(), published)
                self.assertEqual(stage.exists(), not published)
                self.assertEqual(self.restore(ident)['status'], 'ROLLED_BACK')
                self.assertEqual((self.root/'a').read_text(), 'old')
                for path in (self.root/'b', target, stage):
                    self.assertFalse(path.exists())
                self.assertEqual(self.apply()['status'], 'APPLIED')
                self.assertEqual(k.plan(self.src, self.root)['status'], 'NOOP')

    def test_new_payload_publication_stop_rollback_retry(self):
        rename = k.rename_exclusive
        for published in (False, True):
            with self.subTest(published=published):
                def stop(stage, target):
                    if published:
                        rename(stage, target)
                    raise KeyboardInterrupt()
                with patch.object(k, 'rename_exclusive', side_effect=stop), self.assertRaises(KeyboardInterrupt):
                    self.apply()
                ident = k.pending(self.root)
                tx = k.read_tx(self.root/k.STATE/'receipts'/(ident+'.json'))
                name, record = next(iter(tx['creations'].items()))
                target = Path(name); stage = target.parent/record['stage']
                self.assertEqual(published, target.exists())
                self.assertEqual(not published, stage.exists())
                self.assertEqual('ROLLED_BACK', self.restore(ident)['status'])
                self.assertFalse(stage.exists()); self.assertFalse(target.exists())
                result = self.apply()
                self.assertEqual('APPLIED', result['status'])
                self.assertFalse(list(self.root.rglob('.kit-*')))
                self.restore(result['transaction'])

    def test_new_payload_rollback_preserves_foreign_or_edited_objects(self):
        rename = k.rename_exclusive
        for mutation in ('edited-stage', 'equal-stage-inode', 'foreign-destination',
                         'edited-target', 'equal-target-inode', 'replaced-parent'):
            with self.subTest(mutation=mutation):
                self.root = self.base / mutation
                def stop(stage, target):
                    if target.name != 'a.md':
                        return rename(stage, target)
                    if mutation in ('edited-target', 'equal-target-inode'):
                        rename(stage, target)
                    raise KeyboardInterrupt()
                with patch.object(k, 'rename_exclusive', side_effect=stop), self.assertRaises(KeyboardInterrupt):
                    self.apply()
                ident = k.pending(self.root)
                target = self.root/'docs/a.md'
                record = k.read_tx(self.root/k.STATE/'receipts'/(ident+'.json'))['creations'][str(target)]
                stage = target.parent/record['stage']
                selected = target if target.exists() else stage
                if mutation.startswith('edited'):
                    selected.write_bytes(b'edited')
                elif mutation.startswith('equal'):
                    replacement = selected.with_name('replacement')
                    replacement.write_bytes(selected.read_bytes()); replacement.chmod(0o644)
                    os.replace(replacement, selected)
                elif mutation == 'foreign-destination':
                    target.write_bytes(stage.read_bytes()); target.chmod(0o644)
                else:
                    moved = target.parent.with_name('old-parent')
                    target.parent.rename(moved); target.parent.mkdir()
                    selected = moved/stage.name
                before = selected.read_bytes()
                with self.assertRaises(ValueError):
                    self.restore(ident)
                self.assertEqual(before, selected.read_bytes())
                if mutation == 'foreign-destination':
                    self.assertTrue(stage.exists()); self.assertTrue(target.exists())

    def test_bootstrap_ownership_ledger_and_stage_replay(self):
        target = self.base/'owned'; evidence = {}
        desired = {'sha256': k.digest(b'owned'), 'mode': 0o600}
        def remember(name, record):
            evidence[name] = record
            k.save_bootstrap_owned(self.root, target, record)
        with patch.object(k, 'rename_exclusive', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            k.create_new(target, desired, b'owned', remember)
        ledger = self.root/k.STATE/'bootstrap-owned.json'
        self.assertEqual(0o600, ledger.stat().st_mode & 0o777)
        record = k.read_json(ledger)['objects'][str(target)]
        self.assertEqual(evidence[str(target)], record)
        stage = target.parent/record['stage']; self.assertTrue(stage.exists())
        k.create_new(target, desired, b'owned', remember, record)
        self.assertEqual(record['identity']['ino'], target.stat().st_ino)
        self.assertFalse(stage.exists())
        k.create_new(target, desired, b'owned', remember, record)
        target.write_bytes(b'edited')
        with self.assertRaises(ValueError): k.create_new(target, desired, b'owned', remember, record)

    def test_forward_replay_refuses_changed_stage_or_parent(self):
        desired = {'sha256': k.digest(b'owned'), 'mode': 0o600}
        for variant in ('edited-stage', 'equal-stage-inode', 'replaced-parent'):
            with self.subTest(variant=variant):
                parent = self.base/variant; parent.mkdir()
                target = parent/'target'; evidence = {}
                with patch.object(k, 'rename_exclusive', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    k.create_new(target, desired, b'owned', evidence.__setitem__)
                record = evidence[str(target)]; stage = parent/record['stage']
                if variant == 'edited-stage':
                    stage.write_bytes(b'edited')
                elif variant == 'equal-stage-inode':
                    replacement = parent/'replacement'
                    replacement.write_bytes(stage.read_bytes()); replacement.chmod(0o600)
                    os.replace(replacement, stage)
                else:
                    moved = parent.with_name('old-parent')
                    parent.rename(moved); parent.mkdir()
                    (moved/stage.name).rename(stage)
                before = k.object_identity(stage)
                with patch.object(k, 'rename_exclusive', wraps=k.rename_exclusive) as rename:
                    with self.assertRaises(ValueError):
                        k.create_new(target, desired, b'owned', record=record)
                    rename.assert_not_called()
                self.assertFalse(target.exists())
                self.assertEqual(before, k.object_identity(stage))

    def test_exclusive_rename_refuses_preexisting_identical_target(self):
        source = self.base/'stage'; target = self.base/'target'
        source.write_bytes(b'identical'); target.write_bytes(b'identical')
        inode = target.stat().st_ino
        with self.assertRaises(OSError):
            k.rename_exclusive(source, target)
        self.assertEqual(inode, target.stat().st_ino)
        self.assertTrue(source.exists())

    def test_rollback_concurrent_change_and_corrupt_backup_block(self):
        self.apply();self.release({'docs/a.md':'two'},'2');tx=self.apply()['transaction']
        (self.root/'docs/a.md').write_text('later')
        with self.assertRaises(ValueError):k.rollback_plan(self.root,tx)
        (self.root/'docs/a.md').write_text('two')
        (self.root/k.STATE/'objects'/k.digest(b'one')).write_text('broken')
        with self.assertRaises(ValueError):k.rollback_plan(self.root,tx)
        self.assertEqual('two',(self.root/'docs/a.md').read_text())

    def test_rollback_only_latest_and_receipt_integrity(self):
        first=self.apply()['transaction'];self.release({'docs/a.md':'two'},'2');second=self.apply()['transaction']
        with self.assertRaises(ValueError):k.rollback_plan(self.root,first)
        p=self.root/k.STATE/'receipts'/(second+'.json');obj=json.loads(p.read_text());obj['before']['version']='tamper';p.write_text(json.dumps(obj))
        with self.assertRaises(ValueError):k.rollback_plan(self.root,second)

    def test_symlink_escape_hardlink_and_parent_file_block(self):
        for name in ['../escape','/absolute','.env','.ssh/id','a/../b',k.STATE+'/installed.json']:
            with self.assertRaises(ValueError):k.relative(name)
        self.root.parent.mkdir();self.root.symlink_to(self.src)
        with self.assertRaises(ValueError):k.plan(self.src,self.root)
        self.root.unlink();self.root.mkdir();(self.root/'docs').write_text('parent file')
        with self.assertRaises((ValueError,OSError)):k.plan(self.src,self.root)
        (self.root/'docs').unlink();(self.root/'docs').mkdir();os.link(self.src/'docs/a.md',self.root/'docs/a.md')
        with self.assertRaises(ValueError):k.plan(self.src,self.root)

    def test_release_tamper_extra_and_symlink_block(self):
        (self.src/'docs/a.md').write_text('changed')
        with self.assertRaises(ValueError):k.plan(self.src,self.root)
        self.release({'a':'a'});(self.src/'extra').write_text('unlisted')
        with self.assertRaises(ValueError):k.plan(self.src,self.root)
        (self.src/'extra').unlink();(self.src/'extra').symlink_to(self.src/'a')
        with self.assertRaises(ValueError):k.plan(self.src,self.root)

    def test_lock_contention(self):
        with k.lock(self.root):
            with self.assertRaises(BlockingIOError):self.apply()
        self.assertFalse((self.root/'docs/a.md').exists())

    def test_install_rollback_exact_files_only(self):
        tx=self.apply()['transaction'];(self.root/'docs/foreign.md').write_text('keep')
        self.restore(tx);self.assertFalse((self.root/'docs/a.md').exists())
        self.assertTrue((self.root/'docs/foreign.md').exists())

    def test_cli_default_and_mutations_without_execute_are_readonly(self):
        for action in [[],['install'],['update']]:
            result=subprocess.run([sys.executable,'-B',str(Path(k.__file__)),*action,'--package',str(self.src),'--root',str(self.root)],capture_output=True,text=True)
            self.assertEqual(0,result.returncode,result.stdout);self.assertFalse(self.root.exists())
        result=subprocess.run([sys.executable,'-B',str(Path(k.__file__)),'install','--execute','--package',str(self.src),'--root',str(self.root)],capture_output=True,text=True)
        self.assertEqual(1,result.returncode);self.assertFalse(self.root.exists())

    def test_cli_install_update_rollback(self):
        def cli(*args):
            r=subprocess.run([sys.executable,'-B',str(Path(k.__file__)),*args,'--root',str(self.root)],capture_output=True,text=True)
            self.assertEqual(0,r.returncode,r.stdout);return json.loads(r.stdout)
        p=cli('plan','--package',str(self.src))
        a=cli('install','--package',str(self.src),'--execute','--exclusive-window','--plan-id',p['plan_id'])
        p=cli('rollback','--transaction',a['transaction'])
        cli('rollback','--transaction',a['transaction'],'--execute','--exclusive-window','--plan-id',p['plan_id'])
        self.assertFalse((self.root/'docs/a.md').exists())

    def test_interrupted_rollback_resume(self):
        self.apply();self.release({'docs/a.md':'two','docs/b.md':'new'},'2');tx=self.apply()['transaction']
        original=k.atomic
        def fail(path,*args,**kwargs):
            original(path,*args,**kwargs)
            if path.name=='installed.json':raise OSError('crash after restored state')
        with patch.object(k,'atomic',side_effect=fail):
            with self.assertRaises(OSError):self.restore(tx)
        self.assertEqual(tx,k.pending(self.root))
        self.restore(tx);self.assertEqual('one',(self.root/'docs/a.md').read_text())
        self.assertIsNone(k.pending(self.root))

    def test_git_metadata_excluded_from_source_payload(self):
        (self.src/'.git').mkdir();(self.src/'.git'/'config').write_text('fixture metadata')
        self.apply();self.assertFalse((self.root/'.git').exists())

    def test_actual_release_install_repeat_rollback(self):
        # In a checkout, install from a package view: local residue such as dashboard node_modules symlinks is
        # not package content (T39). The installer still refuses symlinks in a real package.
        view=importlib.util.spec_from_file_location('package_view',Path(__file__).resolve().parents[2]/'tools/package_view.py')
        package_view=importlib.util.module_from_spec(view);view.loader.exec_module(package_view)
        release=package_view.package_root(Path(__file__).resolve().parents[2])
        components=['planning','review','graphify']
        p=k.plan(release,self.root,components)
        a=k.apply(release,self.root,components,p['plan_id'])
        self.assertEqual('NOOP',k.plan(release,self.root,components)['status'])
        for name,signature in p['files'].items():
            self.assertEqual(signature,k.signature(self.root/name))
        self.assertTrue((self.root/'runtime/review/review_package.py').is_file())
        self.restore(a['transaction'])
        for name in p['files']:self.assertFalse((self.root/name).exists())

if __name__=='__main__':unittest.main(verbosity=2)
