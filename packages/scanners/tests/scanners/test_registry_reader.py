"""Offline coverage of OCI agreement and the actual crane coordinator route."""
from contextlib import ExitStack, redirect_stderr
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

from test_docker_migration_regressions import change_field, inspect
from test_security_scan import (CHANGED_DIGEST, DIGEST, Fixture, RUNTIME,
                                r, registry_bytes, registry_object, s)


# Config blob sha256:3cdc970956a1f8b18834cc1a792469b50a0d7eb4b3ba1ff7b19aff2b8b6ce658
# for the pinned linux/arm64 crane image, observed 2026-12-16.
CRANE_CONFIG = {
    'User': '65532', 'Entrypoint': ['/ko-app/crane'], 'Cmd': None, 'WorkingDir': None,
    'Env': [
        'PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin:/ko-app',
        'SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt',
        'KO_DATA_PATH=/var/run/ko',
    ],
}
FAILED_READ = ('failed-read', 'failed-read-missing-removal', 'failed-read-owner-drift',
               'failed-read-lease-contents')


DOCKER = r'''
import json, os, sys
from pathlib import Path

settings = json.loads(Path(os.environ['CRANE_FIXTURE']).read_bytes())
root = Path(os.environ['CRANE_FIXTURE']).parent
args = sys.argv[1:]
with (root / 'docker.log').open('a') as log:
    print(json.dumps(args), file=log)
assert os.environ['DOCKER_HOST'] == settings['socket']
assert Path(os.environ['DOCKER_CONFIG'], 'config.json').read_bytes() == b'{}\n'
assert not (Path.home() / '.docker/config.json').exists()
fault = settings['fault']
failed_read = fault in settings['failed_read_faults']
state = root / 'state.json'
image = settings['image']
obj = settings['inspect']
cid = obj['Id']
if args[:2] == ['image', 'inspect']:
    assert args[2] == obj['Config']['Image']
    print(json.dumps([image]))
elif args[0] == 'create':
    name = args[args.index('--name') + 1]
    token = args[args.index('--label') + 1].split('=', 1)[1]
    reference = args[-1]
    assert args[args.index('--user') + 1] == obj['Config']['User'] != image['Config']['User']
    assert args[args.index('--entrypoint') + 1:] == ['/ko-app/crane', obj['Config']['Image'], 'manifest', reference]
    store = Path(os.environ['SCANNER_HOME']) / 'store'
    assert json.loads((store / '.update-lease/owner.json').read_bytes()) == {
        'token': token, 'intent': {'container_name': name}
    }
    state.write_text(json.dumps([name, token, reference, False]))
    print(cid if fault != 'short-create' else cid[:12])
elif args[0] == 'ps':
    if state.exists():
        print(cid)
elif args[:2] == ['inspect', '--format']:
    name, token, _, _ = json.loads(state.read_bytes())
    print(f'{cid}|/{name}|{token}')
elif args[0] == 'inspect':
    assert args[1] == cid
    name, token, reference, started = json.loads(state.read_bytes())
    obj.update(Name='/' + name)
    obj['Config'].update(Cmd=['manifest', reference], Labels={'ai-factory.run': token})
    if not started and settings['created_drift']:
        field, value = settings['created_drift']
        if field == 'Name':
            obj['Name'] = value
        elif field in ('Id', 'Image', 'Mounts'):
            obj[field] = value
        else:
            section, key = field.split('.', 1)
            obj[section][key] = value
    if started:
        obj['State'].update(Status='exited', ExitCode=17 if failed_read or fault == 'terminal-exit' else 0)
        if fault == 'terminal-name':
            obj['Name'] = '/wrong-terminal-name'
        if fault == 'terminal-owner':
            obj['Config']['Labels']['ai-factory.run'] = 'e' * 64
        if fault == 'terminal-cid':
            obj['Id'] = 'e' * 64
    print(json.dumps([obj]))
elif args[:2] == ['start', '--attach']:
    assert args[2] == cid
    data = json.loads(state.read_bytes())
    data[-1] = True
    state.write_text(json.dumps(data))
    if failed_read:
        (Path(os.environ['DOCKER_CONFIG']).parent / 'registry-manifest.json').unlink()
    else:
        sys.stdout.buffer.write((root / settings['references'][data[2]]).read_bytes())
    sys.exit(17 if failed_read or fault == 'attach-exit' else 0)
elif args[0] == 'stop':
    assert args[-1] == cid
elif args[0] == 'rm':
    assert args[-1] == cid
    if fault not in ('missing-removal', 'failed-read-missing-removal'):
        name, token, _, _ = json.loads(state.read_bytes())
        state.unlink()
        lease = Path(os.environ['SCANNER_HOME']) / 'store/.update-lease'
        if fault == 'failed-read-owner-drift':
            (lease / 'owner.json').write_text(json.dumps({
                'token': token, 'intent': {'container_name': 'factory-db-' + 'e' * 32}
            }))
        if fault == 'failed-read-lease-contents':
            (lease / 'unexpected').touch()
else:
    sys.exit('unexpected docker command')
'''


class RegistryContentTests(Fixture):
    def test_matching_content_with_different_created_pins_exact_ghcr_bytes(self):
        ghcr = registry_bytes(created='ghcr') + b' \t'
        mirror = registry_bytes(created='mirror')
        candidate = self.snapshot()
        path = self.store / candidate['snapshot'] / 'snapshot.json'
        digest = 'sha256:' + hashlib.sha256(ghcr).hexdigest()
        path.chmod(0o600)
        self.put(path, dict(s.read_json(path), db_source=s.DB_DOWNLOAD_REPOSITORY + '@' + digest))
        path.chmod(0o444)
        expected = dict(candidate, manifest_digest=digest)
        runner = self.update_engine(expected)
        self.assertEqual(self.refresh(expected, registry=Mock(side_effect=[mirror, ghcr]), runner=runner), expected)
        self.assertEqual(runner.call_args.args[-1], 'ghcr.io/aquasecurity/trivy-db@' + digest)
        self.assertNotEqual(digest, 'sha256:' + hashlib.sha256(mirror).hexdigest())

    def assert_refusal(self, ghcr):
        self.snapshot(activate=True)
        path = self.private_home / 'db-pin.json'
        before = path.read_bytes()
        runner = Mock()
        update = r.update_db
        with patch.object(r, 'update_db', side_effect=lambda private, manifest: update(
                private, manifest, registry=Mock(side_effect=[registry_bytes(), ghcr]), runner=runner,
                runtime=self.runtime, now=self.now)), redirect_stderr(io.StringIO()):
            self.assertEqual(r.main(['update-db']), 3)
        runner.assert_not_called()
        self.assertEqual(path.read_bytes(), before)

    def test_refuses_unsupported_envelopes_and_bytes(self):
        for label, raw in (
            ('two layers', r.encode(dict(registry_object(), layers=registry_object()['layers'] * 2))),
            ('index', r.encode(dict(registry_object(), mediaType='application/vnd.oci.image.index.v1+json'))),
            ('list', r.encode(dict(registry_object(), mediaType='application/vnd.docker.distribution.manifest.list.v2+json'))),
            ('wrong type', r.encode(dict(registry_object(), mediaType='application/vnd.docker.distribution.manifest.v2+json'))),
            ('schema version', r.encode(dict(registry_object(), schemaVersion=1))),
            ('manifests member', r.encode(dict(registry_object(), manifests=[]))),
            ('malformed', b'{'),
            ('duplicate key', registry_bytes().replace(b'"schemaVersion":2', b'"schemaVersion":2,"schemaVersion":2')),
            ('oversize', registry_bytes() + b' ' * s.MANIFEST_BYTES),
            ('invalid utf-8', registry_bytes().replace(b'fixture-created', b'bad-\xff')),
        ):
            with self.subTest(label=label):
                self.assert_refusal(raw)

    def test_refuses_each_content_disagreement(self):
        for path, value in (
            ('layers.0.digest', CHANGED_DIGEST), ('layers.0.size', 11), ('layers.0.size', True),
            ('layers.0.mediaType', 'application/x-other'), ('config.digest', CHANGED_DIGEST),
            ('layers.0.annotations', {'org.opencontainers.image.title': 'other.tar.gz'}),
            ('layers.0.annotations', {}),
        ):
            with self.subTest(path=path, value=value):
                obj = registry_object()
                change_field(obj, path, 'replace', value)
                self.assert_refusal(r.encode(obj))

    def test_fresh_skip_uses_config_and_layer_not_manifest_digest(self):
        old = self.snapshot(activate=True)
        path = self.private_home / 'db-pin.json'
        before = path.read_bytes()
        runner = Mock()
        self.assertEqual(self.refresh(old, registry=Mock(side_effect=[
            registry_bytes(created='mirror'), registry_bytes(created='ghcr')]), runner=runner), old)
        runner.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        for fields in ({'config': CHANGED_DIGEST}, {'digest': CHANGED_DIGEST}):
            with self.subTest(fields=fields):
                runner = Mock(return_value=3)
                with self.assertRaisesRegex(s.Blocked, 'updater terminal cleanup receipt missing'):
                    self.refresh(old, registry=Mock(return_value=registry_bytes(**fields)), runner=runner)
                runner.assert_called_once()
                self.assertEqual(path.read_bytes(), before)

    def test_legacy_pin_refreshes_before_it_can_be_used(self):
        old = self.snapshot(age=2, activate=True, legacy=True)
        new = self.snapshot(age=1, fill=b'y')
        scan = self.scan_engine()
        update = self.update_engine(new)
        registry = Mock(return_value=registry_bytes())
        self.assertEqual(self.scan(lambda mode, *args: (scan if mode == 'scan' else update)(mode, *args),
                                   registry=registry), 0)
        update.assert_called_once()
        scan.assert_called_once()
        self.assertEqual(registry.call_count, 2)
        self.assertEqual(s.read_json(self.private_home / 'db-pin.json'), new)
        self.assertEqual(s.read_json(self.store / old['snapshot'] / 'snapshot.json')['db_source'],
                         s.DB_REPOSITORIES[0] + '@' + DIGEST)


class RegistryContainerTests(Fixture):
    def setUp(self):
        super().setUp()
        executable = self.root / 'docker'
        executable.write_text(f'#!{sys.executable}\n' + DOCKER)
        executable.chmod(0o700)
        self.compose = self.root / 'compose'
        self.compose.write_text('#!/bin/sh\nexit 97\n')
        self.compose.chmod(0o700)
        self.sock_path = self.root / 'kiri.sock'
        self.runtime = (str(self.sock_path), str(self.compose), s.sha(self.compose))
        # Use a socket-settings seam for the CLI and shell guard. The sandbox
        # can run local subprocesses but refuses even a fixture AF_UNIX bind.
        self.driver = self.root / 'driver.py'
        self.driver.write_text(
            'import sys\n'
            f'sys.path.insert(0, {str(RUNTIME)!r})\n'
            'import security_scan as scanner\n'
            f'scanner.socket_settings = lambda _: {self.runtime!r}\n'
            'raise SystemExit(scanner.main())\n')
        shim = self.root / 'python3'
        shim.write_text(
            '#!/bin/sh\n'
            'if [ "${4-}" = _guard ]; then\n'
            '    shift 3\n'
            f'    exec "{sys.executable}" -I -B "{self.driver}" "$@"\n'
            'fi\n'
            f'exec "{sys.executable}" "$@"\n')
        shim.chmod(0o700)
        self.put(self.private_home / 'settings.json', {})
        self.settings = self.root / 'docker.json'
        self.path = self.private_home / 'db-pin.json'
        self.ghcr = registry_bytes()
        self.now = dt.datetime.now(dt.timezone.utc)
        self.snapshot(activate=True)
        self.old = self.path.read_bytes()

    def configure(self, *, classic=False, fault='', created_drift=None, image_drift=None, raw=None):
        pin = self.manifest['tools']['registry_reader']['image']
        user = f'{os.getuid()}:{os.getgid()}'
        obj = inspect(dict(image=pin, user=user, entrypoint=CRANE_CONFIG['Entrypoint'],
                           command=None, volumes=[]))
        obj['HostConfig'].update(NetworkMode='bridge', AutoRemove=False, Binds=None,
                                 LogConfig={'Type': 'local', 'Config': dict(s.LOG_OPTIONS)})
        obj['Config'].update(Tty=False, Volumes=None, WorkingDir='', Env=[*CRANE_CONFIG['Env'], 'HOME=/tmp'])
        if classic:
            obj['HostConfig'].update(CapAdd=None, DeviceRequests=None,
                                     Tmpfs={'/tmp': 'rw,noexec,nosuid,size=16m'})
        else:
            obj['HostConfig'].update(CapAdd=[], DeviceRequests=[],
                                     Tmpfs={'/tmp': 'size=16777216,rw,nosuid,noexec'})
            obj['Mounts'].append(dict(Type='tmpfs', Source='', Destination='/tmp', RW=True))
        image = dict(Id=obj['Image'], RepoDigests=[pin], Os='linux', Architecture='arm64',
                     Size=1234567, Config=CRANE_CONFIG)
        image.update(image_drift or {})
        (self.root / 'mirror').write_bytes(registry_bytes(created='mirror') if raw is None else raw)
        (self.root / 'ghcr').write_bytes(self.ghcr)
        self.put(self.settings, dict(socket='unix://' + str(self.sock_path), fault=fault, failed_read_faults=FAILED_READ,
                                    inspect=obj, image=image, created_drift=created_drift,
                                    references=dict(zip((repo + ':2' for repo in s.DB_REPOSITORIES), ('mirror', 'ghcr')))))
        return dict(PATH=str(self.root) + os.pathsep + os.environ['PATH'], CRANE_FIXTURE=str(self.settings))

    def invoke(self, **changes):
        env = dict(os.environ, **self.configure(**changes))
        result = subprocess.run([sys.executable, '-I', '-B', str(self.driver), 'update-db'],
                                env=env, capture_output=True, timeout=50)
        calls = [json.loads(line) for line in (self.root / 'docker.log').read_text().splitlines()]
        self.assertEqual(self.path.read_bytes(), self.old)
        return result, calls

    def assert_blocked(self, *, started, retain=True, **changes):
        result, calls = self.invoke(**changes)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(result.stdout, b'')
        self.assertEqual(any(call[0] == 'start' for call in calls), started)
        self.assertEqual((self.store / '.update-lease').is_dir(), retain)
        if retain:
            work, = (self.private_home / 'work').glob('*/registry')
            self.assertEqual((work / 'cleanup-state').read_bytes(), b'UNKNOWN\n')
        else:
            self.assertEqual(list((self.private_home / 'work').iterdir()), [])

    def reset_recovery_fixture(self):
        for path in (self.root / 'docker.log', self.root / 'state.json'):
            if path.exists():
                path.unlink()
        lease = self.store / '.update-lease'
        if lease.exists():
            (lease / 'owner.json').unlink()
            lease.rmdir()
        for work in (self.private_home / 'work').iterdir():
            work.rename(self.root / work.name)

    def test_classic_and_kiri_create_start_and_confirm_removal(self):
        for classic in (False, True):
            with self.subTest(classic=classic):
                result, calls = self.invoke(classic=classic)
                self.assertEqual(result.returncode, 0, result.stderr)
                creates = [call for call in calls if call[0] == 'create']
                self.assertEqual([call[-2:] for call in creates],
                                 [['manifest', repo + ':2'] for repo in s.DB_REPOSITORIES])
                for call in creates:
                    self.assertEqual(call[1:3], ['--pull', 'never'])
                    self.assertEqual(call[call.index('--network')+1], 'bridge')
                    self.assertNotIn('--mount', call)
                    self.assertEqual(call.count('--env'), 1)
                    self.assertIn('HOME=/tmp', call)
                self.assertEqual(sum(call[:2] == ['start', '--attach'] for call in calls), 2)
                self.assertEqual(sum(call[0] == 'rm' for call in calls), 2)
                self.assertFalse((self.store / '.update-lease').exists())
                self.assertEqual(list((self.private_home / 'work').iterdir()), [])
                self.reset_recovery_fixture()

    def test_rejects_foreign_image_network_and_mount_before_start(self):
        for changes in (
            {'image_drift': {'Id': 'sha256:invalid'}},
            {'image_drift': {'RepoDigests': ['registry.invalid/wrong@sha256:' + 'a' * 64]}},
            {'image_drift': {'RepoDigests': [s.CRANE_IMAGE, 'registry.invalid/extra@sha256:' + 'a' * 64]}},
            {'created_drift': ('Image', 'sha256:' + 'e' * 64)},
            {'created_drift': ('HostConfig.NetworkMode', 'host')},
            {'created_drift': ('Mounts', [{'Type': 'bind', 'Source': str(self.root), 'Destination': '/extra', 'RW': False}])},
            {'created_drift': ('HostConfig.Binds', ['/host:/extra'])},
            {'created_drift': ('HostConfig.Mounts', [{'Type': 'bind'}])},
            {'created_drift': ('HostConfig.AutoRemove', True)},
            {'created_drift': ('Config.Volumes', {'/extra': {}})},
            {'created_drift': ('Config.Tty', True)},
            {'created_drift': ('Config.Cmd', ['manifest', 'registry.invalid/wrong:2'])},
            {'created_drift': ('Id', 'e' * 64)},
            {'created_drift': ('Name', '/foreign')},
            {'created_drift': ('Config.Labels', {'ai-factory.run': 'e' * 64})},
            {'created_drift': ('HostConfig.Tmpfs', {'/tmp': 'rw,noexec,nosuid,size=17m'})},
        ):
            with self.subTest(changes=changes):
                self.assert_blocked(started=False, **changes)
                self.reset_recovery_fixture()

    def test_rejects_unverified_execution_or_removal_and_keeps_lease(self):
        for fault in ('attach-exit', 'terminal-exit', 'terminal-name', 'terminal-owner',
                      'terminal-cid', 'missing-removal', 'short-create', 'failed-read-missing-removal'):
            with self.subTest(fault=fault):
                self.assert_blocked(started=fault != 'short-create', fault=fault)
                self.reset_recovery_fixture()

    def test_confirmed_reader_failure_allows_healthy_retry_in_same_home(self):
        result, failed_calls = self.invoke(fault='failed-read')
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(result.stdout, b'')
        removed, = (index for index, call in enumerate(failed_calls) if call[0] == 'rm')
        create, = (call for call in failed_calls if call[0] == 'create')
        name = create[create.index('--name') + 1]
        label = create[create.index('--label') + 1]
        filters = [call[-1] for call in failed_calls[removed+1:] if call[0] == 'ps']
        self.assertIn(f'name=^/{name}$', filters)
        self.assertIn(f'label={label}', filters)
        self.assertFalse((self.root / 'state.json').exists())
        self.assertFalse((self.store / '.update-lease').exists())
        self.assertEqual(list((self.private_home / 'work').iterdir()), [])

        result, calls = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        retry_calls = calls[len(failed_calls):]
        self.assertEqual([call[-2:] for call in retry_calls if call[0] == 'create'],
                         [['manifest', repo + ':2'] for repo in s.DB_REPOSITORIES])
        self.assertEqual(sum(call[:2] == ['start', '--attach'] for call in retry_calls), 2)
        self.assertFalse((self.store / '.update-lease').exists())
        self.assertEqual(list((self.private_home / 'work').iterdir()), [])

    def test_confirmed_reader_failure_keeps_drifted_lease(self):
        for fault in ('failed-read-owner-drift', 'failed-read-lease-contents'):
            with self.subTest(fault=fault):
                result, _ = self.invoke(fault=fault)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertTrue((self.store / '.update-lease/owner.json').exists())
                work, = (self.private_home / 'work').glob('*/registry')
                self.assertEqual((work / 'cleanup-state').read_bytes(), b'CONFIRMED\n')
                (self.store / '.update-lease/unexpected').unlink(missing_ok=True)
                self.reset_recovery_fixture()

    def test_registry_reader_raises_on_failed_capture(self):
        with ExitStack() as stack, patch.dict(os.environ, self.configure(fault='failed-read')), \
                patch.object(r, 'socket_settings', return_value=self.runtime):
            private = r.Private(stack, self.private_home)
            with r.db_lock(private), self.assertRaisesRegex(s.Blocked, 'registry reader exited unsuccessfully'):
                r.read_registry_manifest(private, self.manifest, self.runtime, s.DB_REPOSITORIES[0] + ':2')
        self.assertFalse((self.store / '.update-lease').exists())
        self.assertEqual(list((self.private_home / 'work').iterdir()), [])
        self.assertEqual(self.path.read_bytes(), self.old)

    def test_reader_failure_requires_cleanup_witness_and_blocked_receipt(self):
        runner = r.run_container
        for tamper in ('witness', 'receipt', 'error', 'timeout'):
            with self.subTest(tamper=tamper):
                def corrupt(*args):
                    result = runner(*args)
                    self.assertEqual(result, (3, None, True))
                    if tamper == 'witness':
                        return 3, None, False
                    if tamper == 'timeout':
                        return 2, None, False
                    if tamper == 'error':
                        (args[2] / 'result.json').write_bytes(
                            b'{"status":"ERROR","exit_code":2,"cleanup":"CONFIRMED"}')
                        return 2, None, True
                    (args[2] / 'result.json').write_bytes(b'{}')
                    return result

                with patch.dict(os.environ, self.configure(fault='failed-read')), \
                        patch.object(r, 'socket_settings', return_value=self.runtime), \
                        patch.object(r, 'run_container', side_effect=corrupt), redirect_stderr(io.StringIO()):
                    self.assertEqual(r.main(['update-db']), 3)
                self.assertEqual(self.path.read_bytes(), self.old)
                self.assertTrue((self.store / '.update-lease/owner.json').exists())
                work, = (self.private_home / 'work').glob('*/registry')
                self.assertEqual((work / 'cleanup-state').read_bytes(), b'CONFIRMED\n')
                self.reset_recovery_fixture()

    def test_created_reader_requires_exact_image_config(self):
        env = [*CRANE_CONFIG['Env'], 'HOME=/tmp']
        drifts = [
            ('Config.Env', env + ['LANG=C']),
            ('Config.Env', env + [env[0]]),
            ('Config.WorkingDir', '/extra'),
            ('Config.User', CRANE_CONFIG['User']),
        ]
        for index, assignment in enumerate(env):
            drifts.append(('Config.Env', env[:index] + env[index+1:]))
            drifts.append(('Config.Env', [*env[:index], assignment.split('=', 1)[0] + '=/extra', *env[index+1:]]))
        for drift in drifts:
            with self.subTest(drift=drift):
                self.assert_blocked(started=False, created_drift=drift)
                self.reset_recovery_fixture()

    def test_oversize_capture_and_malformed_manifest_preserve_pin(self):
        self.assert_blocked(started=True, raw=registry_bytes() + b' ' * s.MANIFEST_BYTES)
        capture, = (self.private_home / 'work').glob('*/registry/registry-manifest.json')
        self.assertLessEqual(capture.stat().st_size, s.MANIFEST_BYTES)
        self.reset_recovery_fixture()
        self.assert_blocked(started=True, raw=b'{', retain=False)

    def test_wrapper_refuses_post_capture_byte_change(self):
        result, _ = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.reset_recovery_fixture()
        runner = r.run_container

        def corrupt(*args):
            result = runner(*args)
            (args[2] / 'registry-manifest.json').write_bytes(registry_bytes(created='other'))
            return result

        env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ['PATH'],
                   CRANE_FIXTURE=str(self.settings))
        with patch.dict(os.environ, env), patch.object(r, 'socket_settings', return_value=self.runtime), \
                patch.object(r, 'run_container', side_effect=corrupt), redirect_stderr(io.StringIO()):
            self.assertEqual(r.main(['update-db']), 3)
        self.assertEqual(self.path.read_bytes(), self.old)
        self.assertTrue((self.store / '.update-lease').is_dir())
