"""Run the production helper bootstrap under sh with offline Docker inspect."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_shell_io import FINISH, INTENTS, SETUP, section
from test_security_scan import RUNTIME, TOKEN
from test_docker_migration_regressions import CONTAINER_FIELDS, OPTIONAL_FIELDS, IMAGE_FIELDS, field_cases


# Only the inspect fields read by bootstrap are carried into this synthetic fixture.
# Host paths, identity, image identity, label, and command arguments are fixture data.
DOCKER = r'''
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
work = Path(os.environ['WORK'])
with (work / 'docker-calls').open('a') as stream:
    print(args[0], file=stream)
state = work / 'inspect.json'
encode = lambda obj: json.dumps(obj, separators=(',', ':'))
def changed(obj, key):
    file = work / key
    if file.exists():
        path, action, value = json.loads(file.read_text())
        parts = path.replace('ai-factory.run', 'ai-factory/run').split('.')
        dest = obj
        for part in parts[:-1]:
            dest = dest[int(part) if part.isdecimal() else part]
        last = parts[-1].replace('ai-factory/run', 'ai-factory.run')
        last = int(last) if last.isdecimal() else last
        if action == 'delete':
            del dest[last]
        else:
            dest[last] = value
    return obj

if args[:2] == ['image', 'inspect']:
    image = {'Id': 'fixture-image-id', 'Os': 'linux', 'Architecture': 'amd64',
             'Size': 1, 'RepoDigests': ['fixture-image']}
    print(encode([changed(image, 'image-change')]))
elif args[0] == 'create':
    entry = args.index('--entrypoint')
    assert args[entry + 1] == 'python3'
    obj = json.loads((work / 'fixture.json').read_text())
    obj['Name'] = '/' + args[args.index('--name') + 1]
    obj['Config']['Cmd'] = args[args.index('fixture-image', entry + 2) + 1:]
    obj['Config']['Labels'] = {'ai-factory.run': os.environ['TOKEN']}
    state.write_text(encode(obj))
    print('a' * 64)
elif args[0] == 'inspect':
    obj = json.loads(state.read_text())
    if args[1] != '--format':
        key = 'created-change' if obj['State']['Status'] == 'created' else 'terminal-change'
        raw = encode([changed(obj, key)]).encode()
        replacement = work / 'raw-inspect-member'
        if replacement.exists() and obj['State']['Status'] == 'created':
            assert raw.count(b'"CapAdd":[]') == 1
            raw = raw.replace(b'"CapAdd":[]', replacement.read_bytes(), 1)
        sys.stdout.buffer.write(raw + b'\n')
    else:
        template = args[2]
        obj = changed(obj, 'formatted-change')
        if template == '{{index .Config.Labels "ai-factory.run"}}':
            print(obj['Config']['Labels']['ai-factory.run'])
        elif template == '{{.Id}}|{{.Name}}|{{index .Config.Labels "ai-factory.run"}}':
            print(obj['Id'], obj['Name'], obj['Config']['Labels']['ai-factory.run'], sep='|')
        elif template == '{{range .Config.Env}}{{println .}}{{end}}':
            if (work / 'paired-mount-change').exists():
                path = work / 'helper-1.mounts'
                path.write_text(path.read_text().replace('/config|false', '/config|true'))
            if (work / 'paired-env-change').exists():
                path = work / 'expected.env'
                path.write_text(path.read_text().replace('HOME=/tmp', 'HOME=/elsewhere'))
            print(*obj['Config']['Env'], sep='\n')
        else:
            fields = []
            for expression in template.split('|'):
                assert expression.startswith('{{') and expression.endswith('}}')
                expression = expression[2:-2]
                as_json = expression.startswith('json ')
                path = expression[5:] if as_json else expression
                assert path.startswith('.')
                value = obj
                for key in path[1:].split('.'):
                    value = value[key]
                fields.append(encode(value) if as_json or not isinstance(value, str) else value)
            print('|'.join(fields))
elif args[0] == 'start':
    obj = json.loads(state.read_text())
    obj['State'] = {'Status': 'exited', 'Paused': False, 'Restarting': False, 'Running': False, 'ExitCode': 0, 'OOMKilled': False,
                    'Dead': False, 'Error': ''}
    state.write_text(encode(obj))
elif args[0] == 'wait':
    print(0)
elif args[0] == 'rm':
    state.unlink()
elif args[0] == 'ps':
    if state.exists():
        print('a' * 64)
elif args[0] not in ('stop', 'logs'):
    sys.exit(99)
'''


def fixture(work, classic):
    mount = {'Type': 'tmpfs', 'Destination': '/tmp', 'Source': '', 'Mode': '',
             'RW': True, 'Propagation': ''}
    obj = {
        'Id': 'a' * 64, 'Image': 'fixture-image-id', 'Platform': 'linux',
        'State': {'Status': 'created', 'Running': False, 'Paused': False, 'Restarting': False,
                  'OOMKilled': False, 'Dead': False, 'Error': '', 'ExitCode': 0},
        'Config': {
            'Image': 'fixture-image', 'User': '501:20', 'Entrypoint': ['python3'],
            'WorkingDir': '/src',
            'Env': [
                'PATH=/usr/local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                'GPG_KEY=7169605F62C751356D054A26A821E680E5FA6305',
                'PYTHON_VERSION=3.13.17',
                'PYTHON_SHA256=6020bd10aff3bf4821be16f088ebb1591beb7b811dcd8fab1da8f7c22a7b27e7',
                'HOME=/tmp', 'PYTHONDONTWRITEBYTECODE=1',
            ],
        },
        'HostConfig': {
            'NetworkMode': 'none', 'ReadonlyRootfs': True, 'Privileged': False,
            'CapDrop': ['ALL'], 'CapAdd': None if classic else [],
            'SecurityOpt': ['no-new-privileges'], 'NanoCpus': 2000000000,
            'Memory': 2147483648, 'MemorySwap': 2147483648, 'PidsLimit': 128,
            'Devices': [], 'VolumesFrom': None, 'PortBindings': {},
            'PidMode': '', 'IpcMode': 'private',
            'Tmpfs': {'/tmp': 'rw,noexec,nosuid,size=256m'},
            'LogConfig': {'Type': 'local', 'Config': {'compress': 'false', 'max-file': '1', 'max-size': '1m'}},
        },
        'Mounts': [
            {'Type': 'bind', 'Source': str(source), 'Destination': dest, 'RW': rw,
             'Mode': '', 'Propagation': 'rprivate'}
            for source, dest, rw in ((RUNTIME, '/factory', False), (work, '/work', True))
        ],
    }
    if classic:
        obj['HostConfig']['DeviceRequests'] = None
    else:
        obj['Mounts'].append(mount)
    return obj


class BootstrapNullTests(unittest.TestCase):
    def run_bootstrap(self, *, classic=False, modify=None, raw_inspect_member=None, mode='scan',
                      fixture_factory=fixture, changes=None, verify=False, cleanup='CONFIRMED'):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            docker = work / 'docker'
            docker.write_text(f'#!{sys.executable}\n' + DOCKER)
            docker.chmod(0o700)
            obj = fixture_factory(work, classic)
            if verify:
                obj['Mounts'].append({'Type': 'bind', 'Source': str(work), 'Destination': '/config', 'RW': False})
            if modify:
                modify(obj)
            (work / 'fixture.json').write_text(json.dumps(obj))
            for key, change in (changes or {}).items():
                (work / key).write_text(json.dumps(change))
            if raw_inspect_member is not None:
                (work / 'raw-inspect-member').write_bytes(raw_inspect_member)
            setup = '''
FACTORY=$5; MODE=$6; CONFIG=$WORK; DB_SOURCE=fixture-db
HSEQ=0; USER_SPEC=501:20; HELPER=fixture-image; HELPER_ID=fixture-image-id
COMPOSE_SHA=fixture
control_init "$WORK" || exit 98
'''
            body = section('image_check() {', '# All parameters embedded')
            phase = 'hrun verify "$WORK" /config ro' if verify else 'hrun plan'
            result = subprocess.run(
                ['sh', '-c', SETUP + INTENTS + FINISH + setup + body + '\n' + phase + '\nfinish "$HRC"\n',
                 'sh', str(RUNTIME / 'container_control.sh'), str(work), TOKEN, 'none', str(RUNTIME), mode],
                env=dict(os.environ, PATH=str(work) + os.pathsep + os.environ['PATH'],
                         HOME=str(work), SCANNER_HOME=str(work / 'scanner')),
                capture_output=True, text=True, timeout=20,
            )
            receipt = json.loads((work / 'result.json').read_text())
            self.assertEqual(receipt['cleanup'], cleanup, result.stderr)
            self.assertEqual(receipt['exit_code'], result.returncode)
            calls = (work / 'docker-calls').read_text().splitlines()
            self.assertIn('image', calls)
            if not (changes and 'image-change' in changes):
                self.assertIn('inspect', calls)
            return result.returncode, calls.count('start')

    def test_verify_config_bind_refuses_one_sided_and_paired_drift(self):
        self.assertEqual(self.run_bootstrap(verify=True), (0, 1))
        for paired in (False, True):
            with self.subTest(paired=paired):
                changes = {'paired-mount-change': True} if paired else None
                self.assertEqual(self.run_bootstrap(
                    verify=True, modify=lambda obj: obj['Mounts'][-1].update(RW=True),
                    changes=changes, cleanup='UNKNOWN'), (3, 0))

    def test_helper_environment_refuses_paired_drift(self):
        def modify(obj):
            env = obj['Config']['Env']
            env[env.index('HOME=/tmp')] = 'HOME=/elsewhere'
        self.assertEqual(self.run_bootstrap(verify=True, modify=modify,
                                           changes={'paired-env-change': True},
                                           cleanup='UNKNOWN'), (3, 0))

    def test_formatted_guard_rejects_contradictory_scalar(self):
        self.assertEqual(self.run_bootstrap(
            changes={'formatted-change': ('HostConfig.PidMode', 'replace', 'host')}), (3, 0))

    def test_helper_requires_exact_declared_tmpfs(self):
        self.assertEqual(self.run_bootstrap(
            changes={'created-change': ('HostConfig.Tmpfs./tmp', 'replace', 'rw,noexec,nosuid,size=128m')}),
            (3, 0))

    def test_raw_helper_created_and_terminal_guard_samples(self):
        for mode in ('scan', 'update-db'):
            with self.subTest(mode=mode):
                self.assertEqual(self.run_bootstrap(
                    mode=mode, changes={'created-change': ('State.Running', 'replace', True)}), (3, 0))
                for case in (('State.Running', 'replace', True), ('State.ExitCode', 'replace', '0')):
                    self.assertEqual(self.run_bootstrap(
                        mode=mode, changes={'terminal-change': case}), (3, 1))

    def test_raw_helper_inspect_schema_matrix(self):
        fields = dict(CONTAINER_FIELDS, **OPTIONAL_FIELDS)
        fields.update({'Config.WorkingDir': ('/tmp', []), 'Platform': ('windows', [])})
        for case in field_cases(fields, optional=OPTIONAL_FIELDS):
            with self.subTest(case=case):
                self.assertEqual(self.run_bootstrap(changes={'created-change': case}), (3, 0))

    def test_helper_image_schema_matrix(self):
        for case in field_cases(IMAGE_FIELDS):
            with self.subTest(case=case):
                self.assertEqual(self.run_bootstrap(changes={'image-change': case}), (3, 0))

    def test_raw_helper_terminal_schema_matrix(self):
        terminal = {key: values for key, values in CONTAINER_FIELDS.items() if key.startswith('State.')}
        terminal.update({'State.Status': ('created', []), 'State.ExitCode': ('0', False, 0.0)})
        for case in field_cases(terminal):
            with self.subTest(case=case):
                self.assertEqual(self.run_bootstrap(changes={'terminal-change': case}), (3, 1))

    def test_both_security_option_spellings_are_admitted(self):
        for option in ('no-new-privileges', 'no-new-privileges:true'):
            with self.subTest(option=option):
                self.assertEqual(self.run_bootstrap(
                    modify=lambda obj: obj['HostConfig'].update(SecurityOpt=[option])), (0, 1))

    def test_absent_device_requests_empty_cap_add_and_reported_tmpfs(self):
        self.assertEqual(self.run_bootstrap(), (0, 1))
        self.assertEqual(self.run_bootstrap(mode='update-db'), (0, 1))

    def test_null_collections_and_unreported_tmpfs(self):
        self.assertEqual(self.run_bootstrap(classic=True), (0, 1))

    def test_empty_and_omitted_optional_collections(self):
        def omit(obj):
            host = obj['HostConfig']
            host['DeviceRequests'] = []
            for key in ('Devices', 'VolumesFrom', 'PortBindings'):
                del host[key]

        self.assertEqual(self.run_bootstrap(modify=omit), (0, 1))

    def test_nonempty_optional_collections_block_before_start(self):
        for key, value in (
            ('DeviceRequests', [{'Count': 1}]), ('Devices', [{'PathOnHost': '/dev/example'}]),
            ('CapAdd', ['NET_RAW']), ('VolumesFrom', ['example']), ('PortBindings', {'80/tcp': []}),
            ('CapAdd', {}), ('DeviceRequests', {}),
        ):
            with self.subTest(key=key, value=value):
                self.assertEqual(self.run_bootstrap(modify=lambda o: o['HostConfig'].update({key: value})), (3, 0))

    def test_missing_cap_add_blocks_before_start(self):
        self.assertEqual(self.run_bootstrap(modify=lambda o: o['HostConfig'].pop('CapAdd')), (3, 0))

    def test_duplicate_raw_cap_add_blocks_before_start(self):
        raw_member = b'"CapAdd": ["NET_RAW"], "CapAdd": []'
        self.assertEqual(self.run_bootstrap(raw_inspect_member=raw_member), (3, 0))

    def test_nonstandard_raw_json_constant_blocks_before_start(self):
        raw_member = b'"CapAdd": [], "Unused": NaN'
        self.assertEqual(self.run_bootstrap(raw_inspect_member=raw_member), (3, 0))

    def test_unexpected_scalar_fields_block_before_start(self):
        for section, key, value in (
            ('HostConfig', 'Privileged', True),
            ('State', 'Status', 'running'),
            ('HostConfig', 'IpcMode', 'host'),
            ('HostConfig', 'PidMode', 'host'),
        ):
            with self.subTest(key=key):
                self.assertEqual(self.run_bootstrap(modify=lambda o: o[section].update({key: value})), (3, 0))

    def test_raw_isolation_types_block_before_start(self):
        # The formatted inspection returns the expected text for each string.
        for key, value in (
            ('ReadonlyRootfs', 'true'), ('Privileged', 'false'), ('NanoCpus', '2000000000'),
            ('Memory', '2147483648'), ('MemorySwap', '2147483648'), ('PidsLimit', '128'),
        ):
            with self.subTest(key=key):
                self.assertEqual(self.run_bootstrap(modify=lambda o: o['HostConfig'].update({key: value})),
                                 (3, 0))

    def test_unapproved_mounts_block_before_start(self):
        for name, mutate in (
            ('extra bind', lambda m: m.append(dict(m[0], Destination='/other'))),
            ('volume', lambda m: m.append({'Type': 'volume', 'Destination': '/tmp'})),
            ('other tmpfs', lambda m: m[-1].update(Destination='/other')),
            ('duplicate tmpfs', lambda m: m.append(m[-1].copy())),
            ('writable factory', lambda m: m[0].update(RW=True)),
            ('nonboolean access', lambda m: m[1].update(RW=1)),
            ('mount type swap', lambda m: m[0].update(Type='volume')),
        ):
            with self.subTest(name=name):
                self.assertEqual(self.run_bootstrap(modify=lambda o: mutate(o['Mounts'])), (3, 0))

    def test_bootstrap_guard_precedes_start(self):
        text = (RUNTIME / 'scan.sh').read_text()
        self.assertIn('read_required "$CONTROL_OUT"; [ "$FILE_VALUE" = "$expected_fields" ] || finish 3',text)
        start = text.index('checked docker start "$cid"')
        self.assertLess(text.index('expected_fields='), start)
        self.assertLess(text.index('"$expected_fields" ] || finish 3'), start)
        self.assertLess(text.index('control_helper_isolation "$FACTORY"'), start)
