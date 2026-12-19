from contextlib import contextmanager, redirect_stdout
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
                 'connect-handoff': lambda: k._sibling('connect-handoff').main([]),
                 'worker_repair': lambda: k._sibling('worker_repair').main([])}
        with patch('sys.argv', ['kit.py']), patch.object(argparse.ArgumentParser, 'parse_args', parser_args):
            for name, call in calls.items():
                with self.subTest(name=name), self.assertRaises(Captured) as captured:
                    call()
                expected = set(k.INTERPRETER_EFFECTS[name])
                if name == 'kit': expected -= {'move', 'python', 'project', 'vendor'}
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
        components=['planning','review','session-guard','graphify']
        p=k.plan(release,self.root,components)
        a=k.apply(release,self.root,components,p['plan_id'])
        self.assertEqual('NOOP',k.plan(release,self.root,components)['status'])
        for name,signature in p['files'].items():
            self.assertEqual(signature,k.signature(self.root/name))
        self.assertTrue((self.root/'runtime/session-size/session_guard.py').is_file())
        self.restore(a['transaction'])
        for name in p['files']:self.assertFalse((self.root/name).exists())

if __name__=='__main__':unittest.main(verbosity=2)
