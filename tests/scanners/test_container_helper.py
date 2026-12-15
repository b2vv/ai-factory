from contextlib import contextmanager
import datetime as dt
import errno
import importlib.util
import json
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[2] / 'runtime/scanners'
spec = importlib.util.spec_from_file_location('container_helper', HERE / 'container_helper.py')
h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name).resolve()
        self.config = {'schema_version': 1, 'root': '/explicit/project', 'sanitized_inputs_reviewed': True,
                       'files': {'a.py': hashlib.sha256(b'x=1\n').hexdigest()}}
        self.config['map_digest'] = h.s.map_digest(self.config['files'])
        self.store = self.root / 'store'; self.store.mkdir()
        (self.store / 'owner.json').write_text(json.dumps({'owner': 'AI Factory', 'schema_version': 1}))
        self.token = 'a' * 64
        self.intent = {'container_name': 'factory-db-' + 'b' * 32}

    def tearDown(self):
        for p in self.root.rglob('*'):
            if p.is_dir(): p.chmod(0o700)
        self.tmp.cleanup()

    def test_plan_holds_only_map_digest(self):
        p = h.plan(self.config, 501, 20)
        self.assertEqual(p['map_digest'], self.config['map_digest'])
        self.assertNotIn('inputs', p)
        self.assertEqual(p['user'], '501:20')

    def test_path_rejections(self):
        for p in ['/a/../b', '/a//b', '/a/', '/a\nb', '/a,b', '/a/$b', '/', 'relative']:
            with self.subTest(p=p), self.assertRaises(h.s.Blocked): h.host_path(p)

    def test_input_name_rejections(self):
        for name in ['../a.py', '/a.py', '.secret.py', 'x//a.py', 'x\ta.py']:
            files = {name: 'a' * 64}
            with self.subTest(name=name), self.assertRaisesRegex(h.s.Blocked, 'unsafe selected name'):
                h.plan(dict(self.config, files=files, map_digest=h.s.map_digest(files)), 501, 20)

    def test_valid_input_name_with_wrong_map_digest(self):
        with self.assertRaisesRegex(h.s.Blocked, 'input map digest mismatch'):
            h.plan(dict(self.config, map_digest='0' * 64), 501, 20)

    def test_uid_rejections(self):
        for uid,gid in [(0,0),(-1,0),(True,0),(501,-1)]:
            with self.assertRaises(h.s.Blocked): h.identity(uid,gid)

    def test_attestation_required(self):
        with self.assertRaises(h.s.Blocked): h.plan(dict(self.config, sanitized_inputs_reviewed=False),501,20)

    def test_stage_real_allowlist_and_coverage(self):
        inputs = self.root/'inputs'; inputs.mkdir()
        data={'a.py':b'x=1\n','package.json':b'{"devDependencies":{"x":"1.0.0"}}','yarn.lock':b'# yarn lockfile v1\n'}
        c=dict(self.config, files={n:hashlib.sha256(b).hexdigest() for n,b in data.items()}); c['map_digest']=h.s.map_digest(c['files']); m=h.plan(c,501,20)
        for name, raw in data.items(): (inputs/name).write_bytes(raw)
        out=self.root/'stage';self.assertTrue(h.stage(c,m,out,inputs)['staged'])
        self.assertEqual({p.name for p in out.iterdir()},set(data))
        self.assertEqual((out/'a.py').stat().st_mode & 0o222,0)

    def test_stage_changed_hash(self):
        inputs=self.root/'inputs';inputs.mkdir();(inputs/'a.py').write_bytes(b'changed')
        with self.assertRaises(h.s.Blocked):h.stage(self.config,h.plan(self.config,501,20),self.root/'stage',inputs)

    def test_stage_symlink(self):
        inputs=self.root/'inputs';inputs.mkdir(); target=self.root/'x';target.write_bytes(b'x=1\n');(inputs/'a.py').symlink_to(target)
        with self.assertRaises(h.s.Blocked):h.stage(self.config,h.plan(self.config,501,20),self.root/'stage',inputs)

    def test_lease_collision_and_wrong_owner(self):
        h.acquire_lease(self.store,self.token,self.intent)
        with self.assertRaises(FileExistsError):h.acquire_lease(self.store,self.token,self.intent)
        with self.assertRaises(h.s.Blocked):h.check_lease(self.store,'c'*64)

    def test_owner_write_failure_retains_lease(self):
        with patch.object(h.u,'exclusive_json',side_effect=OSError('disk')):
            with self.assertRaises(OSError):h.acquire_lease(self.store,self.token,self.intent)
        self.assertTrue((self.store/'.update-lease').is_dir())
        with self.assertRaises(FileExistsError):h.acquire_lease(self.store,self.token,self.intent)

    def test_release_requires_cleanup_and_durable_result(self):
        lease = h.acquire_lease(self.store, self.token, self.intent)
        with self.assertRaises(h.s.Blocked):
            h.release_lease(self.store, self.token, self.root, None, None)
        minimal = {'owner_token': self.token, 'terminal': True}
        h.dump(self.root / 'update-result.json', minimal)
        h.dump(lease / 'publication.json', minimal)
        with self.assertRaises((h.s.Blocked, OSError)):
            h.release_lease(self.store, self.token, self.root, None, None)
        self.assertTrue(lease.exists())

    def test_terminal_failclosed(self):
        state={'Status':'exited','Paused':False,'Restarting':False,'Running':False,'OOMKilled':False,'Dead':False,'Error':'','ExitCode':0}
        self.assertEqual(h.terminal(state),0)
        for k,v in [('Running',True),('OOMKilled',True),('Dead',True),('Error','bad'),('ExitCode',False),('Status','created')]:
            with self.subTest(k=k), self.assertRaises(h.s.Blocked):h.terminal(dict(state,**{k:v}))
        with self.assertRaises(h.s.Blocked):h.terminal({})

    def test_publish_never_on_unknown_terminal(self):
        h.acquire_lease(self.store,self.token,self.intent)
        with patch.object(h.u,'validate_download') as validate:
            with self.assertRaises(h.s.Blocked):h.publish(self.store,self.token,self.root/'cache',{}, {},False)
            validate.assert_not_called()

    def test_actual_mount_rejected_by_shared_delegate(self):
        from test_docker_migration_regressions import inspect, service

        spec = service()
        obj = inspect(spec)
        obj['Mounts'] = []
        with self.assertRaisesRegex(h.s.Blocked, 'inspect.Mounts'):
            h.verify_host_inspect(obj, spec, obj['Image'])

    def test_inspect_does_not_canonicalize_host_namespace(self):
        obj={'Mounts':[{'Type':'bind','Source':'/host/path','Destination':'/src','RW':False}]};service={'volumes':[{'source':'/host/path','target':'/src','read_only':True}]}
        with patch.object(h.s,'verify_container') as verify:
            h.verify_host_inspect(obj,service,'id');self.assertEqual(verify.call_args.args[0]['Mounts'][0]['Source'],'/host/path');self.assertIs(verify.call_args.kwargs['path_identity'],h.host_path)
        self.assertEqual(obj['Mounts'][0]['Source'],'/host/path')

if __name__ == '__main__': unittest.main()

class PublicationTests(unittest.TestCase):
    setUp=HelperTests.setUp
    tearDown=HelperTests.tearDown
    def make_download(self):
        import datetime as dt
        h.acquire_lease(self.store,self.token,self.intent)
        cache=self.store/('download-'+self.token)/'cache';(cache/'db').mkdir(parents=True)
        (cache/'db/trivy.db').write_bytes(b'FAKE DATABASE FOR CONTRACT TEST ONLY')
        now=dt.datetime.now(dt.timezone.utc)
        (cache/'db/metadata.json').write_text(json.dumps({'Version':2,'UpdatedAt':(now-dt.timedelta(hours=1)).isoformat(),'NextUpdate':(now+dt.timedelta(hours=1)).isoformat()}))
        m={'engines':{'trivy':{'image':'test.invalid/trivy@sha256:'+'a'*64}},'db':{'repository':'test.invalid/db@sha256:'+'b'*64,'schema':2,'max_age_hours':24}}
        state={'Status':'exited','Paused':False,'Restarting':False,'Running':False,'OOMKilled':False,'Dead':False,'Error':'','ExitCode':0}
        return cache,m,state

    def test_sealed_publication(self):
        cache,m,state=self.make_download();result=h.publish(self.store,self.token,cache,m,state,True)
        self.assertEqual(result['status'],'SNAPSHOT_CREATED');snap=self.store/result['snapshot']
        self.assertEqual(snap.stat().st_mode&0o222,0);h.s.validate_snapshot(self.store,result['snapshot'],m)
        self.assertTrue((self.store/'.update-lease').exists())

    def test_stale_never_published(self):
        cache,m,state=self.make_download();meta=cache/'db/metadata.json';obj=json.loads(meta.read_text());obj['UpdatedAt']=(dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=25)).isoformat();meta.write_text(json.dumps(obj))
        with self.assertRaises(h.s.Blocked):h.publish(self.store,self.token,cache,m,state,True)
        self.assertFalse(any(p.name.isalnum() and len(p.name)==64 for p in self.store.iterdir()))

    def test_metadata_failure_retains_lease(self):
        cache,m,state=self.make_download()
        with patch.object(h.u,'exclusive_json',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):h.publish(self.store,self.token,cache,m,state,True)
        self.assertTrue((self.store/'.update-lease').exists())

class RejectedDownloadTests(unittest.TestCase):
    setUp = HelperTests.setUp
    tearDown = HelperTests.tearDown
    make_download = PublicationTests.make_download

    def terminal_update(self):
        cache, manifest, state = self.make_download()
        work = self.root / 'work'
        work.mkdir()
        cid = 'c' * 64
        (work / 'updater.cid').write_text(cid + '\n')
        h.dump(work / 'updater-verified.json', {'cid': cid})
        h.dump(work / 'updater-terminal.json', [
            {'Id': cid, 'State': state, 'Config': {'Labels': {'ai-factory.run': self.token}}}])
        (work / 'updater-removed').write_bytes(b'CONFIRMED\n')
        return cache, manifest, work

    def test_invalid_downloads_get_synced_rejection_receipts(self):
        for data, reason in (
                (b'{}', 'DB schema incompatible'),
                (b'{"Version":2}', 'invalid DB timestamp'),
                (b'{"Version":2,"UpdatedAt":"bad"}', 'invalid DB timestamp'),
                (b'{', 'Expecting property name'),
                (b'{"Version":' + b'9' * 5000 + b'}', ''),
                (None, 'unexpected DB download closure'),
                ('oversized', '2GiB per work/store threshold exceeded')):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                store = Path(tmp).resolve()
                h.dump(store / 'owner.json', {'owner': 'AI Factory', 'schema_version': 1})
                with patch.object(self, 'store', store), patch.object(self, 'root', store):
                    cache, manifest, work = self.terminal_update()
                    metadata = cache / 'db/metadata.json'
                    if data is None:
                        metadata.unlink()
                    elif data == 'oversized':
                        with (cache / 'db/trivy.db').open('wb') as stream:
                            stream.truncate(2 * 1024**3 + 1)
                    else:
                        metadata.write_bytes(data)
                    synced = []

                    def sync(fd):
                        synced.append(os.fstat(fd))

                    with patch.object(h.os, 'fsync', side_effect=sync):
                        h.complete_update(store, work, self.token, manifest, None, proof='c' * 64 + ':0')
                    receipt = work / 'update-result.json'
                    result = h.s.read_json(receipt)
                    self.assertEqual(result['status'], 'DOWNLOAD_REJECTED')
                    self.assertTrue(result['reason'])
                    self.assertIn(reason, result['reason'])
                    self.assertEqual(result['owner_token'], self.token)
                    self.assertTrue(result['terminal'])
                    self.assertEqual(len(synced), 4)
                    self.assertTrue(os.path.samestat(synced[2], receipt.stat()))
                    self.assertTrue(os.path.samestat(synced[3], work.stat()))
                    self.assertFalse(any(h.s.SHA.fullmatch(p.name) for p in store.iterdir()))
                    h.release_lease(store, self.token, work, manifest['db']['repository'], 'c' * 64 + ':0')
                    h.u.remove_private_tree(store / ('download-' + self.token))

    def test_uncertain_validation_failure_keeps_lease(self):
        _, manifest, work = self.terminal_update()
        with patch.object(h.s, 'validate_snapshot', side_effect=OSError('read failed')):
            with self.assertRaisesRegex(OSError, 'read failed'):
                h.complete_update(self.store, work, self.token, manifest, None, proof='c' * 64 + ':0')
        self.assertFalse((work / 'update-result.json').exists())
        self.assertEqual(h.check_lease(self.store, self.token), self.store / '.update-lease')

    def test_walk_enumeration_errors_keep_lease(self):
        scandir = os.scandir
        validate_download = h.u.validate_download
        for oversized in (False, True):
            for phase in ('size', 'seal', 'validate'):
                with self.subTest(oversized=oversized, phase=phase), tempfile.TemporaryDirectory(dir=self.root) as tmp:
                    store = Path(tmp)
                    h.dump(store / 'owner.json', {'owner': 'AI Factory', 'schema_version': 1})
                    with patch.object(self, 'store', store), patch.object(self, 'root', store):
                        cache, manifest, work = self.terminal_update()
                    db = cache / 'db'
                    if oversized:
                        with (db / 'trivy.db').open('wb') as stream:
                            stream.truncate(h.MAX_RESOURCE_BYTES + 1)
                    db_stat = db.stat()
                    staging = cache.parent / 'staging'
                    validated = injected = False

                    def validate_cache(path):
                        nonlocal validated
                        validate_download(path)
                        validated = True

                    def fail_db_scan(directory):
                        nonlocal injected
                        if not validated or injected:
                            return scandir(directory)
                        if isinstance(directory, int):
                            same_db = os.path.samestat(os.fstat(directory), db_stat)
                        else:
                            path = Path(directory)
                            same_db = path.name == 'db' and os.path.samestat(path.stat(), db_stat)
                        if not same_db:
                            return scandir(directory)
                        if cache.exists():
                            current = 'size'
                        else:
                            snapshot = next((name for name in os.listdir(staging) if h.s.SHA.fullmatch(name)), None)
                            if snapshot is None:  # Already moved out of staging.
                                return scandir(directory)
                            current = 'seal' if (staging / snapshot).stat().st_mode & 0o222 else 'validate'
                        if current == phase:
                            injected = True
                            raise OSError(errno.EIO, f'injected {phase} scandir failure')
                        return scandir(directory)

                    # Keep the sparse bytes intact, but admit them to the later passes.
                    limit = h.MAX_RESOURCE_BYTES * (2 if oversized and phase != 'size' else 1)
                    with patch.object(h, 'MAX_RESOURCE_BYTES', limit), \
                            patch.object(h.u, 'validate_download', side_effect=validate_cache), \
                            patch.object(os, 'scandir', side_effect=fail_db_scan):
                        with self.assertRaisesRegex(OSError, f'injected {phase} scandir failure') as caught:
                            h.complete_update(store, work, self.token, manifest, None, proof='c' * 64 + ':0')
                    self.assertEqual(caught.exception.errno, errno.EIO)
                    self.assertFalse((work / 'update-result.json').exists())
                    self.assertFalse(any(h.s.SHA.fullmatch(path.name) for path in store.iterdir()))
                    self.assertEqual(h.check_lease(store, self.token), store / '.update-lease')
                    # The snapshot, if staged, has sealed directories.
                    h.u.remove_private_tree(cache.parent)

    def test_walk_stat_error_keeps_lease(self):
        cache, manifest, work = self.terminal_update()
        with (cache / 'db/trivy.db').open('wb') as stream:
            stream.truncate(h.MAX_RESOURCE_BYTES + 1)
        scandir = os.scandir
        stat_entry = os.stat

        @contextmanager
        def ordered_scan(directory):
            with scandir(directory) as entries:
                yield iter(sorted(entries, key=lambda entry: entry.name, reverse=True))

        def fail_db_stat(path, **kwargs):
            # The walk already counted the oversized trivy.db.
            if path == 'metadata.json' and kwargs.get('dir_fd') is not None:
                raise OSError(errno.EIO, 'injected DB stat failure')
            return stat_entry(path, **kwargs)

        with patch.object(os, 'scandir', side_effect=ordered_scan), patch.object(os, 'stat', side_effect=fail_db_stat):
            with self.assertRaisesRegex(OSError, 'injected DB stat failure') as caught:
                h.complete_update(self.store, work, self.token, manifest, None, proof='c' * 64 + ':0')
        self.assertEqual(caught.exception.errno, errno.EIO)
        self.assertFalse((work / 'update-result.json').exists())
        self.assertFalse(any(h.s.SHA.fullmatch(path.name) for path in self.store.iterdir()))
        self.assertEqual(h.check_lease(self.store, self.token), self.store / '.update-lease')

    def test_walk_refuses_directory_link_without_enumerating_target(self):
        parent = self.root / 'parent'
        parent.mkdir()
        (parent / 'link').symlink_to(self.store, target_is_directory=True)
        with patch.object(os, 'scandir', wraps=os.scandir) as scandir:
            with self.assertRaisesRegex(h.s.Blocked, 'symlink path refused'):
                list(h.s.strict_walk(parent))
        scandir.assert_called_once()

    def test_walk_refuses_directory_replaced_by_link_before_open(self):
        parent = self.root / 'parent'
        parent.mkdir()
        child = parent / 'child'
        child.mkdir()
        open_directory = os.open

        def swap_child(path, flags, **kwargs):
            if path == child.name and kwargs.get('dir_fd') is not None:
                child.rmdir()
                child.symlink_to(self.store, target_is_directory=True)
            return open_directory(path, flags, **kwargs)

        with patch.object(os, 'open', side_effect=swap_child):
            with self.assertRaises(OSError) as caught:
                list(h.s.strict_walk(parent))
        self.assertIn(caught.exception.errno, (errno.ELOOP, errno.ENOTDIR))
        child.unlink()

    def test_healthy_oversized_download_releases_with_three(self):
        cache, manifest, work = self.terminal_update()
        with (cache / 'db/trivy.db').open('wb') as stream:
            stream.truncate(h.MAX_RESOURCE_BYTES + 1)
        h.complete_update(self.store, work, self.token, manifest, None, proof='c' * 64 + ':0')
        result = h.s.read_json(work / 'update-result.json')
        self.assertEqual(result['status'], 'DOWNLOAD_REJECTED')
        self.assertIn('2GiB per work/store threshold exceeded', result['reason'])
        self.assertFalse(any(h.s.SHA.fullmatch(path.name) for path in self.store.iterdir()))
        mounts = {'/work': work, '/store': self.store}
        with patch.object(h, 'Path', side_effect=lambda value: mounts.get(value, Path(value))), \
                patch.object(h.s, 'load_manifest', return_value=manifest):
            from contextlib import redirect_stdout
            from io import StringIO
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(h.cli(['release', '--host-work', str(work), '--token', self.token,
                                        '--proof', 'c' * 64 + ':0', '--db-source', manifest['db']['repository']]), 0)
            self.assertTrue(output.getvalue().startswith('failed|'))
        self.assertFalse((self.store / '.update-lease').exists())

    def test_post_move_validation_failure_keeps_lease(self):
        _, manifest, work = self.terminal_update()
        validate = h.s.validate_snapshot
        def reject_after_move(store, *args, **kwargs):
            if Path(store) == self.store:
                raise h.s.Blocked('post-move failure')
            return validate(store, *args, **kwargs)

        with patch.object(h.s, 'validate_snapshot', side_effect=reject_after_move):
            with self.assertRaisesRegex(h.s.Blocked, 'post-move failure'):
                h.complete_update(self.store, work, self.token, manifest, None, proof='c' * 64 + ':0')
        self.assertFalse((work / 'update-result.json').exists())
        self.assertEqual(h.check_lease(self.store, self.token), self.store / '.update-lease')

    def test_rejection_receipt_sync_failure_keeps_lease(self):
        cache, manifest, work = self.terminal_update()
        (cache / 'db/metadata.json').write_text('{}')
        with patch.object(h.os, 'fsync', side_effect=[None, OSError('sync failed')]):
            with self.assertRaisesRegex(OSError, 'sync failed'):
                h.complete_update(self.store, work, self.token, manifest, None, proof='c' * 64 + ':0')
        self.assertEqual(h.check_lease(self.store, self.token, published=True), self.store / '.update-lease')


class StoreReserveTests(unittest.TestCase):
    def test_lease_checks_store_filesystem_before_acquisition(self):
        import shutil
        from types import SimpleNamespace
        with patch.object(h,'budget'), patch.object(h.s,'load_manifest',return_value={}), patch.object(shutil,'disk_usage',return_value=SimpleNamespace(free=10*1024**3-1)), patch.object(h,'acquire_lease') as acquire:
            with self.assertRaisesRegex(h.s.Blocked,'store reserve'):
                h.cli(['lease','--host-work','/task/run','--host-store','/factory-store','--token','a'*64])
            acquire.assert_not_called()

    def test_unknown_store_space_never_acquires(self):
        import shutil
        with patch.object(h,'budget'), patch.object(h.s,'load_manifest',return_value={}), patch.object(shutil,'disk_usage',side_effect=OSError('unavailable')), patch.object(h,'acquire_lease') as acquire:
            with self.assertRaises(OSError):h.cli(['lease','--host-work','/task/run','--host-store','/factory-store','--token','a'*64])
            acquire.assert_not_called()
