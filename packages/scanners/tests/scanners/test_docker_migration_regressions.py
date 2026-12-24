import copy
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

BASE=Path(os.environ.get('AF_TEST_BASE',str(Path(__file__).resolve().parents[2])))
RUNTIME=BASE/'runtime/scanners'
spec=importlib.util.spec_from_file_location('migration_helper',RUNTIME/'container_helper.py');h=importlib.util.module_from_spec(spec);spec.loader.exec_module(h)


def service():
    return {'image':'test.invalid/engine@sha256:'+'a'*64,'user':str(os.getuid())+':'+str(os.getgid()),'entrypoint':['trivy'],'command':['fs'],
            'environment':{'HOME':'/tmp'},'volumes':[{'source':'/host-namespace/not-mounted-in-helper','target':'/src','read_only':True}]}


def inspect(service):
    return {'Id':'a'*64,'Image':('sha256:'+'f'*64),
            'State':{'Status':'created','Running':False,'Paused':False,'Restarting':False,
                     'OOMKilled':False,'Dead':False,'Error':'','ExitCode':0},
            'HostConfig':{'NetworkMode':'none','ReadonlyRootfs':True,'Privileged':False,'PidMode':'','IpcMode':'private',
                          'CapAdd':None,'CapDrop':['ALL'],'SecurityOpt':['no-new-privileges'],
                          'Tmpfs':{'/tmp':'rw,noexec,nosuid,size=256m'},'NanoCpus':2000000000,'Memory':2*1024**3,'MemorySwap':2*1024**3,'PidsLimit':128},
            'Config':{'Image':service['image'],'User':service['user'],'Entrypoint':service['entrypoint'],'Cmd':service['command'],'WorkingDir':'/src','Env':['HOME=/tmp'],'Labels':{'ai-factory.run':'a'*64}},
            'Mounts':[{'Type':'bind','Source':x['source'],'Destination':x['target'],'RW':not x['read_only']} for x in service['volumes']]}


# Values intentionally use distinct JSON types or contradict the expected field.
# The same cases exercise helper, Semgrep, Trivy, and updater raw evidence.
CONTAINER_FIELDS = {
    'Id': ('d' * 64, 0), 'Name': ('/wrong', []), 'Image': ('wrong', []),
    'HostConfig': ([],), 'Config': ([],), 'State': ([],), 'Mounts': ({}, []),
    'HostConfig.NetworkMode': ('host', []), 'HostConfig.ReadonlyRootfs': (False, 'true', 1),
    'HostConfig.Privileged': (True, 'false', 0), 'HostConfig.PidMode': ('host', False),
    'HostConfig.IpcMode': ('host', False), 'HostConfig.CapAdd': ({}, ['NET_RAW']),
    'HostConfig.CapDrop': ({'ALL': False}, 'ALL', ['ALL', 'ALL'], ['all']),
    'HostConfig.SecurityOpt': (
        'no-new-privileges:false', {'no-new-privileges': False},
        ['no-new-privileges', 'no-new-privileges:false'], ['no-new-privileges'] * 2,
    ),
    'HostConfig.NanoCpus': (0, 2000000000.0), 'HostConfig.Memory': (0, float(2 * 1024**3)),
    'HostConfig.MemorySwap': (0, float(2 * 1024**3)), 'HostConfig.PidsLimit': (0, 128.0),
    'HostConfig.Tmpfs': ([], {'/tmp': 'rw,size=1m'}), 'HostConfig.Tmpfs./tmp': (0, ''),
    'HostConfig.LogConfig': ([],), 'HostConfig.LogConfig.Type': ('json-file', []),
    'HostConfig.LogConfig.Config': ([], {}),
    'HostConfig.LogConfig.Config.max-size': ('2m', 1),
    'HostConfig.LogConfig.Config.max-file': ('2', 1),
    'HostConfig.LogConfig.Config.compress': ('true', False),
    'Config.Image': ('wrong', {}), 'Config.User': ('0:0', 0), 'Config.Entrypoint': ('trivy', ['wrong']),
    'Config.Cmd': ('wrong', ['wrong']), 'Config.Labels': ([],),
    'Config.Labels.ai-factory.run': ('e' * 64, 0),
    'Config.Env': ({'HOME=/tmp': False}, ['HOME=/other', 'HOME=/tmp'], [True], ['HOME']),
    'State.Status': ('exited', []), 'State.Running': (True, 0, 'false'),
    'State.Paused': (True, 0), 'State.Restarting': (True, 0), 'State.OOMKilled': (True, 'false'),
    'State.Dead': (True, 'false'), 'State.ExitCode': (3, '0', False, 0.0), 'State.Error': ('error', None),
    'Mounts.0': ([],), 'Mounts.0.Type': ('volume', 1), 'Mounts.0.Source': ('/other', 0),
    'Mounts.0.Destination': ('/other', 0), 'Mounts.0.RW': ('false', 0),
}
OPTIONAL_FIELDS = {
    'HostConfig.Devices': ({}, [True]), 'HostConfig.DeviceRequests': ({}, [True]),
    'HostConfig.VolumesFrom': ({}, ['other']), 'HostConfig.PortBindings': ([], {'80/tcp': []}),
}
IMAGE_FIELDS = {
    'Id': ('sha256:bad', False), 'Os': ('windows', False), 'Architecture': ('arm64', False),
    'Size': (False, True, 0, -1, 1.0, 2 * 1024**3 + 1),
    'RepoDigests': ({}, [False], ['registry.invalid/unrelated']),
}


def change_field(obj, path, action, value=None):
    # The label name contains a dot, unlike the other schema field names.
    parts = path.replace('ai-factory.run', 'ai-factory/run').split('.')
    for key in parts[:-1]:
        obj = obj[int(key) if key.isdecimal() else key]
    key = parts[-1].replace('ai-factory/run', 'ai-factory.run')
    key = int(key) if key.isdecimal() else key
    if action == 'delete':
        del obj[key]
    else:
        obj[key] = value


def field_cases(fields, *, optional=()):
    for path, invalid in fields.items():
        if path not in optional:
            yield path, 'delete', None
        for value in invalid:
            yield path, 'replace', value


class ActualVerifierTests(unittest.TestCase):
    def test_mount_inspect_requires_a_list(self):
        with self.assertRaises(h.s.Blocked):
            h.s.inspect_binds({})

    def test_engine_and_updater_inspect_collection_shapes(self):
        for updater in (False, True):
            spec = service()
            if updater:
                spec['volumes'][0].update(source='/host/cache', target='/cache', read_only=False)
            obj = inspect(spec)
            if updater:
                obj['HostConfig']['NetworkMode'] = 'bridge'
                obj['HostConfig']['Tmpfs']['/tmp'] = 'rw,noexec,nosuid,size=1g'
                obj['Config']['Env'].append('TRIVY_DISABLE_TELEMETRY=true')

            def verify(candidate):
                if updater:
                    h.u.verify_updater(candidate, ('sha256:'+'f'*64), spec['image'], '/host/cache',
                                       spec['command'], path_identity=h.host_path)
                else:
                    h.verify_host_inspect(candidate, spec, ('sha256:'+'f'*64))

            with self.subTest(updater=updater):
                missing = copy.deepcopy(obj)
                del missing['HostConfig']['CapAdd']
                with self.assertRaises(h.s.Blocked):
                    verify(missing)
                classic = copy.deepcopy(obj)
                classic['HostConfig'].update(DeviceRequests=None, CapAdd=None)
                verify(classic)
                obj['HostConfig']['CapAdd'] = []
                tmpfs = {'Type': 'tmpfs', 'Destination': '/tmp', 'Source': '', 'RW': True}
                obj['Mounts'].append(tmpfs)
                verify(obj)
                for key, value in (
                    ('DeviceRequests', [{'Count': 1}]), ('Devices', [{'PathOnHost': '/dev/example'}]),
                    ('CapAdd', ['NET_RAW']), ('VolumesFrom', ['example']),
                    ('PortBindings', {'80/tcp': []}), ('CapAdd', {}), ('DeviceRequests', {}),
                ):
                    altered = copy.deepcopy(obj)
                    altered['HostConfig'][key] = value
                    with self.subTest(key=key, value=value), self.assertRaises(h.s.Blocked):
                        verify(altered)
                for extra in (tmpfs, dict(tmpfs, Destination='/other'), dict(tmpfs, Type='volume')):
                    altered = copy.deepcopy(obj)
                    altered['Mounts'].append(extra)
                    with self.subTest(extra=extra), self.assertRaises(h.s.Blocked):
                        verify(altered)

    def verify_before_start(self, target, mutate, *, change=None, image_change=None,
                            envelope=None, style='classic', drop_receipt=False,
                            alter_receipt=False, change_expected=None, same_cid=False,
                            change_services=None, paired_receipt=False, change_stage=None, paired_image=False):
        updater = target == 'updater'
        phase = 'update-verify' if updater else 'verify'
        token = 'a' * 64
        source = 'test.invalid/db@sha256:' + 'b' * 64
        manifest = h.s.load_manifest()
        config = {'db_store': '/host/store', 'db_snapshot': 'e' * 64}
        cache = '/host/store/download-' + token + '/cache'
        log = {'Type': 'local', 'Config': {'max-size': '1m', 'max-file': '1', 'compress': 'false'}}
        objects = {}
        saved = {}
        services = {}
        names = ('updater',) if updater else ('semgrep', 'trivy')
        image_ids = {name: 'sha256:' + ('e' if name == 'semgrep' else 'f') * 64 for name in names}
        for name in names:
            if updater:
                spec = service()
                spec['image'] = manifest['engines']['trivy']['image']
                spec['command'] = ['fs', '--download-db-only', '--db-repository', source,
                                   '--cache-dir', '/cache', '--disable-telemetry']
                spec['volumes'][0].update(source=cache, target='/cache', read_only=False)
                spec['environment']['TRIVY_DISABLE_TELEMETRY'] = 'true'
            else:
                spec = h.s.render(manifest, '/host/run/source', '/host/run/rules',
                                  '/host/store/' + config['db_snapshot'], '/host/run/reports')['services'][name]
            obj = inspect(spec)
            obj['Config']['Env'] = [k + '=' + v for k, v in spec['environment'].items()]
            if updater:
                obj['HostConfig'].update(NetworkMode='bridge', Tmpfs={'/tmp': 'rw,noexec,nosuid,size=1g'})
            if style == 'kiri':
                obj['HostConfig']['CapAdd'] = []
                obj['Mounts'].append({'Type': 'tmpfs', 'Destination': '/tmp', 'Source': '', 'RW': True})
            else:
                obj['HostConfig']['DeviceRequests'] = None
            obj['Id'] = ('a' if same_cid else {'semgrep': 'a', 'trivy': 'b', 'updater': 'c'}[name]) * 64
            obj['Image'] = 'sha256:' + 'd' * 64 if paired_image and name == target else image_ids[name]
            saved[name] = obj['Id']
            obj['Name'] = ('/factory-db-' if updater else '/factory-scan-') + token[:32] + ('' if updater else '-' + name)
            obj['HostConfig']['LogConfig'] = log
            objects[name] = obj
            services[name] = spec
        if mutate is not None:
            mutate(objects[target])
        if change is not None:
            change_field(objects[target], *change)
        if change_expected is not None:
            change_expected(services[target])

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            for name, spec in services.items():
                image = {'Id': image_ids[name], 'Os': 'linux', 'Architecture': 'amd64',
                         'Size': 1, 'RepoDigests': [spec['image']]}
                if paired_image and name == target:
                    image['Id'] = objects[name]['Image']
                image_name = 'trivy' if updater else name
                if name == target and image_change is not None:
                    image = image_change(image)
                raw = [objects[name]]
                if name == target and envelope is not None:
                    raw = envelope(raw)
                h.dump(work / (image_name + '-image.json'), image if type(image) is list else [image])
                h.dump(work / (name + '-inspect.json'), raw)
                (work / (name + '.cid')).write_text(saved[name] + '\n')
            if updater:
                spec = services['updater']
                h.dump(work / 'updater.json', {'image': spec['image'], 'command': spec['command'],
                                              'cache': spec['volumes'][0]['source']})
            else:
                if change_services is not None:
                    change_services(services)
                h.dump(work / 'compose.json', {'services': services})
                (work / 'source').mkdir()
                config['files'] = {'a.py': h.receipt_digest(b'fixture')}
                (work / 'source/a.py').write_bytes(b'fixture')
                h.dump(work / 'config.json', config)
                if change_stage:
                    change_stage(work / 'source')

            def mounted_path(value, *args):
                if value == '/config':
                    return work / 'config.json'
                return work if value == '/work' else Path(value, *args)

            witness = '/'.join(f'{cid}@{image_ids[name]}' for name, cid in saved.items())
            with patch.object(h, 'Path', side_effect=mounted_path), patch.object(h, 'budget'):
                try:
                    code = h.cli([phase, '--host-work', '/host/run', '--token', token,
                                  '--host-store', '/host/store', '--db-source', source, '--proof', witness])
                except (h.s.Blocked, OSError, ValueError, KeyError, TypeError):
                    code = 3

            receipt = 'updater-verified.json' if updater else 'verified.json'
            if drop_receipt:
                (work / receipt).unlink()
            if alter_receipt:
                verified = h.s.read_json(work / receipt)
                verified['cid' if updater else target] = 'd' * 64
                if paired_receipt:
                    (work / (target + '.cid')).write_text('d' * 64 + '\n')
                (work / receipt).write_text(json.dumps(verified))

            # Feed the phase exit to the production helper status gate and target start commands.
            shell = (RUNTIME / 'scan.sh').read_text()
            start = shell.index('    case "$state" in')
            helper_status = shell[start:shell.index('\n    esac', start) + len('\n    esac')]
            start = shell.index('    hrun ' + phase + ('\n' if updater else ' "$CONFIG" /config ro\n'))
            end = '    updater_code=$(control_inspect' if updater else '    hrun finalize '
            dispatch = shell[start:shell.index(end, start)]
            harness = '''
set -u
WORK=$1; RC=$2; FACTORY=$3; CONTROL_OUT=$WORK/inspect-output; CONFIG=$WORK/config.json
. "$FACTORY/container_control.sh"
finish() { exit "$1"; }
blocked_evidence() { exit 3; }
updater_id=$4; semgrep_id=$5; trivy_id=$6
read_required() { IFS= read -r FILE_VALUE < "$1" || finish 3; }
checked() {
    case "$2" in
        start) printf '%s\n' "$3";;
        inspect) printf '[]\n' > "$CONTROL_OUT";;
    esac
}
hrun() {
    phase=$1
    state="exited|$RC|false|false|"
''' + helper_status + '''
}
''' + dispatch
            run = subprocess.run(['sh', '-c', harness, 'sh', str(work), str(code), str(RUNTIME),
                                  saved.get('updater', ''), saved.get('semgrep', ''), saved.get('trivy', '')],
                                 capture_output=True, text=True, timeout=10)
            if not (drop_receipt or alter_receipt):
                self.assertEqual(run.stderr, '')
            receipt = 'updater-verified.json' if updater else 'verified.json'
            return run.returncode, run.stdout.splitlines(), (work / receipt).is_file()

    def test_target_created_guard_samples(self):
        cases = (
            ('Id', 'replace', 'd' * 64),
            ('HostConfig.SecurityOpt', 'replace', ['no-new-privileges', 'no-new-privileges:false']),
            ('HostConfig.CapDrop', 'replace', {'ALL': False}),
            ('State.Paused', 'replace', True),
            ('State.Restarting', 'replace', True),
            ('State.Dead', 'replace', True),
            ('State.Error', 'replace', None),
        )
        for target in ('semgrep', 'trivy', 'updater'):
            for case in cases:
                with self.subTest(target=target, case=case):
                    self.assertEqual(self.verify_before_start(target, None, change=case), (3, [], False))
            for env in (lambda values: ['HOME=/other', *values], lambda values: dict.fromkeys(values, False)):
                self.assertEqual(self.verify_before_start(
                    target, lambda obj: obj['Config'].update(Env=env(obj['Config']['Env']))),
                    (3, [], False))
            self.assertEqual(self.verify_before_start(target, None, envelope=lambda raw: raw * 2), (3, [], False))

    def test_target_inspect_schema_matrix(self):
        for target in ('semgrep', 'trivy', 'updater'):
            fields = dict(CONTAINER_FIELDS, **OPTIONAL_FIELDS)
            if target != 'updater':
                fields['Config.WorkingDir'] = ('/tmp', [])
            for case in field_cases(fields, optional=OPTIONAL_FIELDS):
                with self.subTest(target=target, case=case):
                    self.assertEqual(self.verify_before_start(target, None, change=case), (3, [], False))
            for invalid in (lambda raw: raw * 2, lambda raw: raw[0], lambda raw: []):
                self.assertEqual(self.verify_before_start(target, None, envelope=invalid), (3, [], False))

    def test_target_image_schema_matrix(self):
        for target in ('semgrep', 'trivy', 'updater'):
            for case in field_cases(IMAGE_FIELDS):
                def mutate(image):
                    change_field(image, *case)
                    return image
                with self.subTest(target=target, case=case):
                    self.assertEqual(self.verify_before_start(target, None, image_change=mutate), (3, [], False))
            for mutate in (lambda image: [image, image], lambda image: [],
                           lambda image: dict(image, RepoDigests=image['RepoDigests'] * 2),
                           lambda image: dict(image, RepoDigests=[*image['RepoDigests'], False]),
                           lambda image: dict(image, RepoDigests='other.invalid/' + image['RepoDigests'][0])):
                self.assertEqual(self.verify_before_start(target, None, image_change=mutate), (3, [], False))

    def test_reported_tmpfs_schema(self):
        for target in ('semgrep', 'trivy', 'updater'):
            for key, bad in (('Type', 'volume'), ('Destination', '/other'),
                             ('Source', '/other'), ('RW', 1), ('RW', False)):
                with self.subTest(target=target, field=key, value=bad):
                    self.assertEqual(self.verify_before_start(
                        target, lambda obj: obj['Mounts'][-1].update({key: bad}), style='kiri'),
                        (3, [], False))

    def test_targets_accept_classic_and_kiri_inspect(self):
        for target in ('semgrep', 'trivy', 'updater'):
            ids = ['c' * 64] if target == 'updater' else ['a' * 64, 'b' * 64]
            for style in ('classic', 'kiri'):
                with self.subTest(target=target, style=style):
                    self.assertEqual(self.verify_before_start(target, None, style=style), (0, ids, True))

    def test_target_start_requires_matching_verification_receipt(self):
        for target in ('semgrep', 'trivy', 'updater'):
            with self.subTest(target=target):
                self.assertEqual(self.verify_before_start(target, None, drop_receipt=True), (3, [], False))
                self.assertEqual(self.verify_before_start(target, None, alter_receipt=True), (3, [], True))

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            (work / 'semgrep.cid').write_text('a' * 64 + '\n')
            (work / 'trivy.cid').write_text('b' * 64 + '\n')
            h.dump(work / 'verified.json', {'semgrep': 'd' * 64, 'trivy': 'b' * 64})
            with self.assertRaisesRegex(h.s.Blocked, 'verification receipt does not match'):
                h.s.verify_start_receipt(work)

    def test_paired_inspect_image_drift_cannot_authorize_a_receipt(self):
        for target in ('semgrep', 'trivy', 'updater'):
            with self.subTest(target=target):
                self.assertEqual(self.verify_before_start(target, None, paired_image=True), (3, [], False))

    def test_paired_receipt_and_saved_id_cannot_replace_any_original_create_id(self):
        for target in ('semgrep', 'trivy', 'updater'):
            with self.subTest(target=target):
                self.assertEqual(self.verify_before_start(target, None, alter_receipt=True,
                                                         paired_receipt=True), (3, [], True))

    def test_staged_source_tree_must_match_guarded_config_before_start(self):
        for label, change in (
            ('replaced', lambda source: (source / 'a.py').write_bytes(b'replacement')),
            ('omitted', lambda source: (source / 'a.py').unlink()),
            ('extra', lambda source: (source / 'extra.py').write_bytes(b'fixture')),
        ):
            with self.subTest(label=label):
                self.assertEqual(self.verify_before_start('semgrep', None, change_stage=change),
                                 (3, [], False))

    def test_matching_duplicate_saved_ids_cannot_authorize_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            cid = 'a' * 64
            for name in ('semgrep', 'trivy'):
                (work / (name + '.cid')).write_text(cid + '\n')
            h.dump(work / 'verified.json', {'semgrep': cid, 'trivy': cid})
            with self.assertRaisesRegex(h.s.Blocked, 'distinct engine container IDs'):
                h.s.verify_start_receipt(work)

    def test_expected_bind_mode_is_typed_and_pinned(self):
        for target in ('semgrep', 'trivy'):
            for access, writable in ((0, True), (False, True), (1, False)):
                with self.subTest(target=target, access=access):
                    self.assertEqual(self.verify_before_start(
                        target, lambda obj: obj['Mounts'][0].update(RW=writable),
                        change_expected=lambda service: service['volumes'][0].update(read_only=access)),
                        (3, [], False))

    def test_duplicate_engine_cids_block_before_receipt(self):
        self.assertEqual(self.verify_before_start('semgrep', None, same_cid=True), (3, [], False))

    def test_wrong_service_keys_block_before_receipt(self):
        for mutate in (lambda services: services.pop('trivy'),
                       lambda services: services.update(other=services['trivy'])):
            self.assertEqual(self.verify_before_start('semgrep', None, change_services=mutate), (3, [], False))

    def test_paired_engine_expectation_drift_blocks_before_start(self):
        pin = h.s.load_manifest()['engines']['trivy']['image']
        other = '/host/other/reports'
        cases = (
            ('user', lambda spec: spec.update(user='0:0'), lambda obj: obj['Config'].update(User='0:0')),
            ('image', lambda spec: spec.update(image=pin), lambda obj: obj['Config'].update(Image=pin)),
            ('command', lambda spec: spec.update(command=['--version']),
             lambda obj: obj['Config'].update(Cmd=['--version'])),
            ('entrypoint', lambda spec: spec.update(entrypoint=['python3']),
             lambda obj: obj['Config'].update(Entrypoint=['python3'])),
            ('volumes', lambda spec: spec['volumes'][1].update(source=other),
             lambda obj: obj['Mounts'][1].update(Source=other)),
            ('environment', lambda spec: spec['environment'].update(HOME='/other'),
             lambda obj: obj['Config'].update(Env=[
                 'HOME=/other' if value.startswith('HOME=') else value for value in obj['Config']['Env']])),
            ('null HOME', lambda spec: spec['environment'].update(HOME=None),
             lambda obj: obj['Config'].update(Env=[
                 value for value in obj['Config']['Env'] if not value.startswith('HOME=')])),
        )
        for field, change_spec, change_obj in cases:
            with self.subTest(field=field):
                self.assertEqual(self.verify_before_start(
                    'semgrep', change_obj, change_expected=change_spec), (3, [], False))

    def test_required_environment_values_must_be_present_strings(self):
        self.assertFalse(h.s.inspect_environment([], {'HOME': None}, set()))
        self.assertFalse(h.s.inspect_environment(['HOME='], {'HOME': None}, set()))
        self.assertFalse(h.s.inspect_environment([], {'HOME': ''}, set()))
        self.assertTrue(h.s.inspect_environment(['HOME='], {'HOME': ''}, set()))

    def test_paired_updater_expectation_drift_blocks_before_start(self):
        pin = h.s.load_manifest()['engines']['semgrep']['image']
        for field, change_spec, change_obj in (
                ('image', lambda spec: spec.update(image=pin), lambda obj: obj['Config'].update(Image=pin)),
                ('cache', lambda spec: spec['volumes'][0].update(source='/host/other/cache'),
                 lambda obj: obj['Mounts'][0].update(Source='/host/other/cache'))):
            with self.subTest(field=field):
                self.assertEqual(self.verify_before_start(
                    'updater', change_obj, change_expected=change_spec), (3, [], False))

    def test_missing_cap_add_blocks_targets_before_start(self):
        for target in ('semgrep', 'trivy', 'updater'):
            with self.subTest(target=target):
                expected = ['c' * 64] if target == 'updater' else ['a' * 64, 'b' * 64]
                self.assertEqual(self.verify_before_start(target, None), (0, expected, True))
                self.assertEqual(self.verify_before_start(target, lambda o: o['HostConfig'].pop('CapAdd')),
                                 (3, [], False))

    def test_nonboolean_bind_modes_block_targets_before_start(self):
        for target in ('semgrep', 'trivy', 'updater'):
            for value in (0, 1, 'false'):
                with self.subTest(target=target, value=value):
                    self.assertEqual(self.verify_before_start(target, lambda o: o['Mounts'][0].update(RW=value)),
                                     (3, [], False))

    def assert_inspect_fields_block_targets(self, section, fields):
        for target in ('semgrep', 'trivy', 'updater'):
            for key, value in fields:
                with self.subTest(target=target, field=key, value=value):
                    self.assertEqual(self.verify_before_start(target, lambda o: o[section].update({key: value})),
                                     (3, [], False))

    def test_nonboolean_isolation_blocks_targets_before_start(self):
        self.assert_inspect_fields_block_targets('HostConfig', (
            ('ReadonlyRootfs', 'false'), ('Privileged', 0),
        ))

    def test_unapproved_namespaces_block_targets_before_start(self):
        shared = 'container:' + 'd' * 64
        self.assert_inspect_fields_block_targets('HostConfig', (
            ('PidMode', shared), ('PidMode', False), ('PidMode', 'host'),
            ('IpcMode', shared), ('IpcMode', 'host'), ('IpcMode', 'shareable'), ('IpcMode', None),
        ))

    def test_float_resource_limits_block_targets_before_start(self):
        self.assert_inspect_fields_block_targets('HostConfig', (
            ('NanoCpus', 2000000000.0), ('Memory', float(2 * 1024**3)),
            ('MemorySwap', float(2 * 1024**3)), ('PidsLimit', 128.0),
        ))

    def test_nonboolean_running_blocks_targets_before_start(self):
        self.assert_inspect_fields_block_targets('State', (('Running', 0), ('Running', True)))

    def test_valid_scan_inspect_real_delegate(self):
        s=service();h.verify_host_inspect(inspect(s),s,('sha256:'+'f'*64))

    def test_bad_scan_mounts_rejected_real_delegate(self):
        s=service()
        mutations=[lambda o:o['Mounts'][0].update(Source='/other'),lambda o:o['Mounts'][0].update(Type='volume'),lambda o:o['Mounts'][0].update(RW=True),lambda o:o['Mounts'].append(copy.deepcopy(o['Mounts'][0]))]
        for mutate in mutations:
            o=inspect(s);mutate(o)
            with self.assertRaises(h.s.Blocked):h.verify_host_inspect(o,s,('sha256:'+'f'*64))

    def test_legacy_local_path_check_not_weakened(self):
        s=service()
        with self.assertRaises(h.s.Blocked):h.s.verify_container(inspect(s),s,('sha256:'+'f'*64))

    def test_valid_updater_phase_real_delegate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();s=service();db_source='test.invalid/db@sha256:'+'b'*64;s['image']=h.s.load_manifest()['engines']['trivy']['image'];s['command']=['fs','--download-db-only','--db-repository',db_source,'--cache-dir','/cache','--disable-telemetry'];s['volumes'][0].update(source='/host-namespace/download-'+'a'*64+'/cache',target='/cache',read_only=False)
            o=inspect(s);o['HostConfig']['NetworkMode']='bridge';o['HostConfig']['Tmpfs']['/tmp']='rw,noexec,nosuid,size=1g';o['Config']['Env'].append('TRIVY_DISABLE_TELEMETRY=true')
            o['Name'] = '/factory-db-' + 'a'*32
            o['HostConfig']['LogConfig']={'Type':'local','Config':{'max-size':'1m','max-file':'1','compress':'false'}}
            (root/'updater.cid').write_text(o['Id']+'\n')
            for n,v in {'updater.json':{'image':s['image'],'command':s['command'],'cache':s['volumes'][0]['source']},'updater-inspect.json':[o],'trivy-image.json':[{'Id':('sha256:'+'f'*64),'Os':'linux','Architecture':'amd64','Size':1,'RepoDigests':[s['image']]}]}.items():(root/n).write_text(json.dumps(v))
            actual_path=Path
            def mapped(value,*args):return root if str(value)=='/work' else actual_path(value,*args)
            with patch.object(h,'Path',side_effect=mapped),patch.object(h,'budget'):
                self.assertEqual(h.cli(['update-verify','--host-work','/host/run','--host-store','/host-namespace','--token','a'*64,'--db-source',db_source,'--proof','a'*64+'@sha256:'+'f'*64]),0)
            self.assertEqual(json.loads((root/'updater-verified.json').read_text())['cid'],'a'*64)


class FinalizeTests(unittest.TestCase):
    def probe(self,kind,change_stage=None):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();(root/'reports').mkdir();(root/'source').mkdir();(root/'source/package.json').write_text('{"devDependencies":{"a":"1"}}')
            state={'Status':'exited','Paused':False,'Restarting':False,'Running':False,'OOMKilled':False,'Dead':False,'Error':'','ExitCode':0}
            sem={'results':[],'errors':[],'paths':{'scanned':['a.py']}}
            tri={'SchemaVersion':2,'Results':[{'Target':'yarn.lock','Type':'yarn','Packages':[{'Name':'a','Version':'1'}],'Vulnerabilities':[]}]}
            data={'plan.json':{'config':{'files':{'a.py':'a'*64,'yarn.lock':'b'*64},'db_snapshot':'c'*64,'db_source':'test.invalid/db@sha256:'+'d'*64},'mapping':{'inputs':[]}},'snapshot-before.json':{}}
            config = data['plan.json']['config']
            fixture_files = {
                'a.py': b'fixture',
                'yarn.lock': b'fixture lock',
                'package.json': (root/'source/package.json').read_bytes(),
            }
            (root / 'projection').mkdir()
            for name, raw in fixture_files.items():
                (root / 'source' / name).write_bytes(raw)
                (root / 'projection' / name).write_bytes(raw)
            config['files'] = {name: h.receipt_digest(raw) for name, raw in fixture_files.items()}
            if change_stage:
                change_stage(root / 'source')
            config.update(schema_version=1, sanitized_inputs_reviewed=True, root='/host/projection')
            config['map_digest'] = h.s.map_digest(config['files'])
            data['plan.json'] = {'config': config, 'mapping': h.plan(config, os.getuid(), os.getgid()),
                                 'host_work': '/host/run', 'user': h.identity(os.getuid(), os.getgid())}
            data['config.json'] = config
            if kind == 'plan-drift':
                data['plan.json']['host_work'] = '/host/different-run'
            ids = {'semgrep': 'b' * 64, 'trivy': 'c' * 64}
            data['verified.json'] = ids.copy()
            for engine, cid in ids.items():
                (root / (engine + '.cid')).write_text(cid + '\n')
                data[engine + '-terminal.json'] = [
                    {'Id': cid, 'State': dict(state), 'Config': {'Labels': {'ai-factory.run': 'a'*64}}}]
            if kind=='exit1':data['trivy-terminal.json'][0]['State']['ExitCode']=1
            if kind=='oom':data['trivy-terminal.json'][0]['State'].update(ExitCode=137,OOMKilled=True)
            if kind=='finding':sem['results']=[{'check_id':'fixture'}]
            if kind == 'foreign-owner':
                data['semgrep-terminal.json'][0]['Config']['Labels']['ai-factory.run'] = 'd' * 64
            if kind == 'short-ids':
                data['verified.json'].update(semgrep='sem', trivy='tri')
                data['semgrep-terminal.json'][0]['Id'] = 'sem'
                data['trivy-terminal.json'][0]['Id'] = 'tri'
            for n,v in data.items():(root/n).write_text(json.dumps(v))
            (root/'reports/semgrep.json').write_text(json.dumps(sem))
            if kind!='exit1':(root/'reports/trivy.json').write_text('invalid-json' if kind=='invalid' else json.dumps(tri))
            engine_proof = '/'.join(f"{cid}:{h.s.sha(root / (name + '-terminal.json'))}"
                                    for name, cid in ids.items())
            if kind == 'terminal-drift':
                terminal = root / 'semgrep-terminal.json'
                terminal.write_bytes(terminal.read_bytes() + b' ')
            actual_path=Path
            def mapped(value,*args):return {'/work': root, '/config': root/'config.json', '/input/projection': root/'projection'}.get(str(value), actual_path(value,*args))
            (root / 'rules').mkdir()
            with patch.object(h,'Path',side_effect=mapped),patch.object(h,'budget'),patch.object(h.s,'load_manifest',return_value={}),patch.object(h.s,'rule_sources',return_value={}),patch.object(h.s,'validate_snapshot',return_value=(None,{})):
                if change_stage:
                    with self.assertRaisesRegex(h.s.Blocked, 'projection'):
                        h.cli(['finalize','--host-work','/host/run','--token','a'*64,'--proof',engine_proof])
                    self.assertFalse((root / 'result-pending-cleanup.json').exists())
                    return 3, None
                errors = {'short-ids': 'verification receipt', 'plan-drift': 'guarded plan drift',
                          'terminal-drift': 'coordinator witness'}
                if kind in errors:
                    with self.assertRaisesRegex(h.s.Blocked, errors[kind]):
                        h.cli(['finalize', '--host-work', '/host/run', '--token', 'a' * 64, '--proof', engine_proof])
                    self.assertFalse((root / 'result-pending-cleanup.json').exists())
                    return 3, None
                code=h.cli(['finalize','--host-work','/host/run','--token','a'*64,'--proof',engine_proof])
            return code,json.loads((root/'result-pending-cleanup.json').read_text())

    def test_staged_tree_rechecked_at_finalize(self):
        for name, change in (
            ('replaced', lambda source: (source / 'a.py').write_bytes(b'changed')),
            ('omitted', lambda source: (source / 'a.py').unlink()),
            ('extra', lambda source: (source / 'extra.py').write_bytes(b'extra')),
        ):
            with self.subTest(name=name):
                self.assertEqual(self.probe('clean', change_stage=change), (3, None))

    def test_finalize_refuses_plan_drift_from_the_guarded_config(self):
        self.assertEqual(self.probe('plan-drift'), (3, None))

    def test_finalize_refuses_terminal_bytes_changed_after_inspect(self):
        self.assertEqual(self.probe('terminal-drift'), (3, None))

    def test_exit1_missing_report_is_error(self):
        code,r=self.probe('exit1');self.assertEqual(code,2);self.assertEqual(r['engines']['trivy']['exit_code'],1)
    def test_invalid_json_is_error(self):self.assertEqual(self.probe('invalid')[0],2)
    def test_oom_is_error(self):self.assertEqual(self.probe('oom')[0],2)
    def test_short_terminal_and_receipt_ids_block(self):
        self.assertEqual(self.probe('short-ids'), (3, None))

    def test_foreign_terminal_owner_is_error(self):
        code, result = self.probe('foreign-owner')
        self.assertEqual(code, 2)
        self.assertEqual(result['engines']['semgrep']['status'], 'ERROR')
    def test_clean_and_findings_unchanged(self):
        self.assertEqual(self.probe('clean')[0],0);self.assertEqual(self.probe('finding')[0],1)


class CleanupScopeTests(unittest.TestCase):
    def test_resistant_monitor_wait_inside_cleanup_budget(self):
        self.probe_worker("CONTROL_DISK_TIMER")

    def test_resistant_operation_timer_wait_inside_cleanup_budget(self):
        self.probe_worker("CONTROL_TIMER")

    def probe_worker(self, worker_field):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);lib=root/'control.sh';lib.write_text((RUNTIME/'container_control.sh').read_text().replace('control_start_timer 15','control_start_timer 1'))
            script='. "$1"; cleanup_exact_intents() { :; }; control_init "$2"; sh -c \'trap "" TERM; echo ready > "$1"; sleep 4\' sh "$2/worker-ready" & CONTROL_DISK_TIMER=$!; while [ ! -f "$2/worker-ready" ]; do sleep .01; done; echo ready > "$2/ready"; control_shutdown; echo UNSAFE > "$2/continued"'
            script=script.replace('CONTROL_DISK_TIMER=$!',worker_field+'=$!')
            p=subprocess.Popen(['sh','-c',script,'sh',str(lib),tmp],stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
            try:
                deadline=time.monotonic()+5
                while not (root/'ready').exists() and time.monotonic()<deadline:time.sleep(.01)
                self.assertTrue((root/'ready').exists());start=time.monotonic()
                p.wait(timeout=8);elapsed=time.monotonic()-start
                self.assertLess(elapsed,3,'cleanup deadline excluded monitor wait')
                self.assertEqual(p.returncode,2);self.assertFalse((root/'continued').exists())
                self.assertEqual((root/'cleanup-state').read_text(),'UNKNOWN\n')
            finally:
                try:os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                p.communicate(timeout=2)

class NamespaceSiblingTests(unittest.TestCase):
    def test_updater_all_mount_rejections_keep_real_verifier(self):
        s=service();s['command']=['image','--download-db-only'];s['volumes'][0].update(source='/host/cache',target='/cache',read_only=False)
        valid=inspect(s);valid['HostConfig']['NetworkMode']='bridge';valid['HostConfig']['Tmpfs']['/tmp']='rw,noexec,nosuid,size=1g';valid['Config']['Env'].append('TRIVY_DISABLE_TELEMETRY=true')
        h.u.verify_updater(valid,('sha256:'+'f'*64),s['image'],'/host/cache',s['command'],path_identity=h.host_path)
        for field,value in [('Source','/wrong'),('Type','volume'),('RW',False),('Destination','/other')]:
            obj=copy.deepcopy(valid);obj['Mounts'][0][field]=value
            with self.subTest(field=field),self.assertRaises(h.s.Blocked):h.u.verify_updater(obj,('sha256:'+'f'*64),s['image'],'/host/cache',s['command'],path_identity=h.host_path)
        obj=copy.deepcopy(valid);obj['Mounts'].append(copy.deepcopy(obj['Mounts'][0]))
        with self.assertRaises(h.s.Blocked):h.u.verify_updater(obj,('sha256:'+'f'*64),s['image'],'/host/cache',s['command'],path_identity=h.host_path)
        with self.assertRaises(h.s.Blocked):h.u.verify_updater(valid,('sha256:'+'f'*64),s['image'],Path('/host/cache'),s['command'])

    def test_missing_container_bound_input_still_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();(root/'input').mkdir();config={'schema_version':1,'root':'/host/root','sanitized_inputs_reviewed':True,'files':{'a.py':'a'*64}}
            config['map_digest']=h.s.map_digest(config['files'])
            with self.assertRaises(h.s.Blocked):h.stage(config,h.plan(config,501,20),root/'stage',root/'input')

    def test_preflight_stale_db_stays_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            config = {'schema_version': 1, 'sanitized_inputs_reviewed': True, 'root': '/host/projection',
                      'files': {'a.py': 'a' * 64}, 'db_snapshot': 'c' * 64,
                      'db_source': 'test.invalid/db@sha256:' + 'd' * 64}
            config['map_digest'] = h.s.map_digest(config['files'])
            h.dump(root/'config.json', config)
            h.dump(root/'plan.json', {'config': config, 'host_work': '/host/run',
                                     'user': h.identity(os.getuid(), os.getgid()),
                                     'mapping': h.plan(config, os.getuid(), os.getgid())})
            def mapped(value,*args):return {'/work': root, '/config': root/'config.json'}.get(str(value), Path(value,*args))
            with patch.object(h,'Path',side_effect=mapped),patch.object(h,'budget'),patch.object(h.s,'load_manifest',return_value={}),patch.object(h,'check_projection'),patch.object(h.s,'rule_sources',return_value={}),patch.object(h.s,'tree_files',return_value=set()),patch.object(h.s,'validate_snapshot',side_effect=h.s.Blocked('DB stale')):
                with self.assertRaisesRegex(h.s.Blocked,'DB stale'):h.cli(['finalize','--host-work','/host/run'])
