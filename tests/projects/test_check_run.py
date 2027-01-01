"""Exercise the check runner with local Git projects, processes and fault injection."""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest

from test_trace_check import table


ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / 'tools/check_run.py'
SIBLINGS = ('check_run.py', 'checkout.py', 'trace_check.py', 'doc_checks.py',
            'task_archive.py', 'kit.py', 'connect-project.py')
CONTROL = '.ai-factory'
RUNS = f'{CONTROL}/runs'
LIST = f'{CONTROL}/checks.json'
REPORT = f'{CONTROL}/junit.xml'
MARKER = f'{RUNS}/.inflight'
XML = '<testsuite><testcase file="test_sample.py" name="check"/></testsuite>'
DECOY = 'raise AssertionError("cwd decoy imported")'
INJECT = """
import importlib.util, sys
from pathlib import Path
tool = sys.argv.pop(1)
spec = importlib.util.spec_from_file_location('fixture_runner', tool)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
"""
GOOD_MARKER = {'run_id': '20261214T010203123456Z-0123456789abcdef', 'check': 'one'}
ENV = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
ENV.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class CheckRunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name).resolve()
        self.root = self.cwd / 'project'
        self.root.mkdir()
        (self.cwd / 'trace_check.py').write_text(DECOY)
        self.outside = self.cwd / 'outside'
        self.outside.mkdir()
        self.sentinel = self.outside / 'junit.xml'
        self.sentinel.write_text('outside sentinel')
        self.commits = 0

        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'core.hooksPath', str(self.cwd / 'no-hooks'))
        self.exclude = self.root / '.git/info/exclude'
        self.exclude.write_text('/.ai-factory/\n')
        self.put('test_sample.py', '# tracked fixture\n')
        self.put('package.json', '{"scripts":{"test":"original"}}\n')
        self.put('worker.py', 'from pathlib import Path\nimport json, sys\nexec(json.loads(sys.argv[1]))\n')
        self.put('plan.md', table('unit `test_sample.py`'))
        self.put('.github/workflows/ci.yml', 'run: this-must-never-run\n')
        self.commit()
        (self.root / CONTROL).mkdir()

    def git(self, *args, root=None):
        result = subprocess.run(['git', *args], cwd=root or self.root, env=ENV,
                                capture_output=True, text=True, check=True, timeout=10)
        return result.stdout.strip()

    def commit(self):
        self.commits += 1
        self.git('add', '-A')
        self.git('commit', '-qm', f'fixture {self.commits}')

    def put(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return path

    def check(self, name='one', code='', report=None):
        script = f"Path({f'{CONTROL}/{name}.ran'!r}).write_text('ran')\n{code}"
        argv = [sys.executable, '-I', '-B', 'worker.py', json.dumps(script)]
        return dict(name=name, argv=argv, **({'junit': report} if report else {}))

    def junit(self, path=REPORT, base='.', mode='file'):
        return dict(path=path, base=base, mode=mode)

    def write_xml(self, path=REPORT, body=XML):
        return f'Path({path!r}).parent.mkdir(parents=True, exist_ok=True)\nPath({path!r}).write_text({body!r})'

    def checks(self, *checks):
        return self.put(LIST, json.dumps({'schema': 1, 'checks': checks}))

    def invocation(self, *args, tool=TOOL, inject=None, project=None, as_json=True):
        argv = [str(tool), '--project', str(project or self.root), *args]
        if as_json:
            argv.append('--json')
        if inject:
            argv = ['-c', INJECT + inject + '\nraise SystemExit(m.main())\n', *argv]
        return [sys.executable, '-I', '-B', *argv]

    def call(self, expected, *args, env=ENV, as_json=True, stderr='', **kwargs):
        run = subprocess.run(self.invocation(*args, as_json=as_json, **kwargs),
                             cwd=self.cwd, env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, expected, run.stdout)
        self.assertEqual(run.stderr, stderr)
        self.assertEqual(self.sentinel.read_text(), 'outside sentinel')
        if not as_json:
            return run.stdout
        data = json.loads(run.stdout)
        self.assertEqual(data['exit'], expected)
        return data

    def test_property_wrapper_checks_the_verdict_before_exiting_zero(self):
        self.put('probe.py', """import json, sys, time
mode = sys.argv[1]
if mode == 'hang':
    time.sleep(15)
print(json.dumps(dict(property='unique' if mode == 'wrong' else 'sorted',
                      verdict='UNKNOWN' if mode == 'unknown' else 'PASS',
                      evaluated=0 if mode == 'empty' else 3, bound=8, version='1', seed=42)))
""")
        self.put('wrapper.py', """import json, os, subprocess, sys
from pathlib import Path
output = subprocess.check_output([sys.executable, '-I', '-B', 'probe.py', sys.argv[1]])
result = json.loads(output)
(Path(os.environ['AI_FACTORY_CHECK_OUT']) / 'verdict.json').write_bytes(output)
if result['property'] != 'sorted' or result['verdict'] != 'PASS' or result['evaluated'] < 3:
    sys.exit(1)
""")
        self.commit()
        modes = ['cases', 'unknown', 'empty', 'wrong', 'hang']
        wrapped = [dict(name=mode, argv=[sys.executable, '-I', '-B', 'wrapper.py', mode])
                   for mode in modes]
        bare = dict(name='bare', argv=[sys.executable, '-I', '-B', 'probe.py', 'unknown'])
        self.checks(bare, *wrapped)
        record = self.call(1, '--timeout', '1')
        control, *checks = record['checks']
        self.assertEqual(control['status'], 'passed')
        self.assertEqual([(item['name'], item['status']) for item in checks],
                         [('cases', 'passed'), ('unknown', 'failed'), ('empty', 'failed'),
                          ('wrong', 'failed'), ('hang', 'failed')])
        self.assertTrue(checks[-1]['timeout'])
        directory = self.root / record['run_directory'] / 'checks'
        expected = {
            'unknown': ('sorted', 'UNKNOWN', 3),
            'empty': ('sorted', 'PASS', 0),
            'wrong': ('unique', 'PASS', 3),
        }
        for item in checks[1:-1]:
            self.assertEqual(item['exit_code'], 1)
            result = json.loads((directory / item['name'] / 'verdict.json').read_bytes())
            self.assertEqual((result['property'], result['verdict'], result['evaluated']),
                             expected[item['name']])
        self.assertEqual(json.loads((directory / 'cases/verdict.json').read_bytes()),
                         dict(property='sorted', verdict='PASS', evaluated=3, bound=8, version='1', seed=42))

    def start(self, *args, **kwargs):
        process = subprocess.Popen(self.invocation(*args, **kwargs), cwd=self.cwd, env=ENV,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def reap():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

        self.addCleanup(reap)
        return process

    def wait_path(self, path, process):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            if path.exists():
                return
            self.assertIsNone(process.poll(), process.communicate() if process.poll() is not None else '')
            time.sleep(0.01)
        self.fail(f'timed out waiting for {path}')

    def wait_pgid(self, marker, process, pgid):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.assertIsNone(process.poll(), process.communicate() if process.poll() is not None else '')
            try:
                data = json.loads(marker.read_bytes())
            except (FileNotFoundError, ValueError):
                pass
            else:
                if isinstance(data, dict) and data.get('pgid') == pgid:
                    return
            time.sleep(0.01)
        self.fail(f'timed out waiting for pgid {pgid} in {marker}')

    def read_result(self, process, expected):
        stdout, stderr = process.communicate(timeout=20)
        self.assertEqual(stderr, '')
        self.assertEqual(process.returncode, expected, stdout)
        return json.loads(stdout)

    def ran(self, name='one'):
        return (self.root / CONTROL / f'{name}.ran').exists()

    def assert_preflight(self):
        self.assertFalse(self.ran())
        self.assertFalse((self.root / RUNS).exists())

    def assert_stopped(self, data, *, ran_first=True):
        self.assertFalse(data['usable'])
        self.assertEqual(self.ran(), ran_first)
        self.assertFalse(self.ran('two'))
        if len(data.get('checks', [])) > 1:
            self.assertEqual(data['checks'][1]['status'], 'not run')

    def test_p1_a_exact_argv_cwd_and_order(self):
        first = dict(name='one', argv=['sh', '-c', 'echo hi'])
        stub = self.put(f'{CONTROL}/sh', '#!/bin/sh\nprintf "%s\\n" "$PWD" "$@" > .ai-factory/sh-argv\n')
        stub.chmod(0o700)
        second = self.check('two', f'assert Path("{CONTROL}/sh-argv").exists()')
        self.checks(first, second)
        data = self.call(0, '--check', 'two', '--check', 'one',
                         env=dict(ENV, PATH=f'{stub.parent}{os.pathsep}{ENV["PATH"]}'))
        self.assertEqual(data['selection'], [first, second])
        self.assertEqual([item['name'] for item in data['checks']], ['one', 'two'])
        self.assertEqual((self.root / CONTROL / 'sh-argv').read_text().splitlines(),
                         [str(self.root), '-c', 'echo hi'])

    def test_committed_run_record_survives_cleanup_and_diagnostic_failure(self):
        self.checks(self.check())
        record = self.call(0, inject=r'''
import os, stat
link, unlink, close = os.link, os.unlink, os.close
published = False
def publish(source, target, **kwargs):
    global published
    link(source, target, **kwargs)
    if target == 'run.json':
        published = True
def fail_unlink(name, **kwargs):
    if published and isinstance(name, str) and name.startswith('.run-'):
        raise OSError('fixture temp removal')
    return unlink(name, **kwargs)
def fail_close(fd):
    info = os.fstat(fd)
    control = published and (stat.S_ISDIR(info.st_mode) or info.st_ino ==
                             (Path(sys.argv[2]) / '.ai-factory/runs/.lock').stat().st_ino)
    close(fd)
    if control:
        raise OSError('fixture control handle close')
write = os.write
def fail_diagnostic(fd, data):
    if fd == 2:
        raise OSError('fixture diagnostic stream')
    return write(fd, data)
os.link, os.unlink, os.close, os.write = publish, fail_unlink, fail_close, fail_diagnostic
''')
        run_dir = self.root / record['run_directory']
        self.assertEqual(json.loads((run_dir / 'run.json').read_text())['exit'], 0)
        self.assertEqual(len(list(run_dir.glob('.run-*.tmp'))), 1)

    def closed_output(self, command, stream, unbuffered):
        if unbuffered:
            command.insert(1, '-u')
        reader, writer = os.pipe()
        os.close(reader)
        streams = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        streams[stream] = writer
        try:
            return subprocess.run(command, cwd=self.cwd, env=ENV, timeout=20, **streams)
        finally:
            os.close(writer)

    def test_closed_stderr_does_not_change_run_publication_status(self):
        self.checks(self.check())
        inject = '''
import os
link, unlink = os.link, os.unlink
def maybe_fail_link(source, target, **kwargs):
    if fail_link and target == 'run.json':
        raise OSError('fixture publication failure')
    return link(source, target, **kwargs)
def fail_unlink(name, **kwargs):
    if isinstance(name, str) and name.startswith('.run-'):
        raise OSError('fixture temp removal')
    return unlink(name, **kwargs)
os.link, os.unlink = maybe_fail_link, fail_unlink
'''
        for fail_link in (False, True):
            for unbuffered in (False, True):
                with self.subTest(fail_link=fail_link, unbuffered=unbuffered):
                    command = self.invocation(inject=f'fail_link = {fail_link!r}\n' + inject)
                    result = self.closed_output(command, 'stderr', unbuffered)
                    self.assertEqual(result.returncode, int(fail_link), result.stdout)
                    record = json.loads(result.stdout)
                    self.assertEqual(record['exit'], int(fail_link))
                    self.assertEqual(record['usable'], not fail_link)
                    run = self.root / record['run_directory']
                    self.assertEqual(len(list(run.glob('.run-*.tmp'))), 1)
                    path = run / 'run.json'
                    if fail_link:
                        self.assertFalse(path.exists())
                    else:
                        self.assertEqual(json.loads(path.read_bytes()), record)

    def test_closed_stdout_delivery_keeps_published_record(self):
        for unbuffered in (False, True):
            for check_exit in (0, 1):
                with self.subTest(unbuffered=unbuffered, check_exit=check_exit):
                    self.checks(self.check(code=f'sys.exit({check_exit})'))
                    previous = set(self.root.glob(f'{RUNS}/*/run.json'))
                    result = self.closed_output(self.invocation(), 'stdout', unbuffered)
                    self.assertEqual(result.returncode, check_exit or 2, result.stderr)
                    self.assertEqual(result.stderr, b'')
                    new = set(self.root.glob(f'{RUNS}/*/run.json')) - previous
                    self.assertEqual(len(new), 1)
                    self.assertEqual(json.loads(new.pop().read_bytes())['exit'], check_exit)

    def test_closed_stdout_refusal_and_help_exit_two(self):
        for command in (self.invocation(as_json=False), [sys.executable, '-I', '-B', str(TOOL), '--help']):
            for unbuffered in (False, True):
                with self.subTest(command=command, unbuffered=unbuffered):
                    result = self.closed_output(command.copy(), 'stdout', unbuffered)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertEqual(result.stderr, b'')

    def run_with_stdout(self, command, unbuffered, mode=None):
        if unbuffered:
            command = [command[0], '-u', *command[1:]]
        options = dict(cwd=self.cwd, env=ENV, stderr=subprocess.PIPE, timeout=20)
        if mode == 'absent':
            command = ['/bin/sh', '-c', 'exec 1>&-; exec "$@"', 'fixture', *command]
        if mode in (None, 'absent'):
            return subprocess.run(command, stdout=subprocess.PIPE, **options)
        reader, writer = os.pipe()
        with os.fdopen(reader, 'rb') as incoming:
            filler = bytearray()
            try:
                os.set_blocking(writer, False)
                if mode == 'full':
                    for size in (4096, 1):
                        while True:
                            try:
                                count = os.write(writer, b'x' * size)
                            except BlockingIOError:
                                break
                            filler.extend(b'x' * count)
                    self.assertTrue(filler)
                result = subprocess.run(command, stdout=writer, **options)
            finally:
                os.close(writer)
            self.assertEqual(incoming.read(), filler)
        return result

    def test_stdout_delivery_keeps_successful_run_record(self):
        self.checks(self.check())
        for unbuffered in (False, True):
            for mode in ('full', 'empty-nonblocking', 'absent', None):
                with self.subTest(unbuffered=unbuffered, stdout_mode=mode):
                    previous = set(self.root.glob(f'{RUNS}/*/run.json'))
                    result = self.run_with_stdout(self.invocation(), unbuffered, mode)
                    self.assertEqual(result.returncode, 2 if mode else 0, result.stderr)
                    self.assertEqual(result.stderr, b'')
                    new = set(self.root.glob(f'{RUNS}/*/run.json')) - previous
                    self.assertEqual(len(new), 1)
                    published = new.pop().read_bytes()
                    record = json.loads(published)
                    self.assertEqual(record['exit'], 0)
                    self.assertTrue(record['usable'])
                    if mode == 'absent':
                        self.assertEqual(result.stdout, b'')
                    elif mode is None:
                        self.assertEqual(result.stdout, published)

    def test_refusal_and_help_with_stdout_absent_at_startup(self):
        command = [sys.executable, '-I', '-B', str(TOOL)]
        help_bytes = self.run_with_stdout([*command, '--help'], False).stdout
        self.assertTrue(help_bytes.startswith(b'usage: check_run.py '))
        for unbuffered in (False, True):
            with self.subTest(unbuffered=unbuffered):
                result = self.run_with_stdout([*command, '--json'], unbuffered, 'absent')
                self.assertEqual((result.returncode, result.stdout, result.stderr), (2, b'', b''))
                for mode in ('full', 'empty-nonblocking', 'absent'):
                    result = self.run_with_stdout([*command, '--help'], unbuffered, mode)
                    self.assertEqual((result.returncode, result.stderr), (2, b''))
                result = self.run_with_stdout([*command, '--help'], unbuffered)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, help_bytes, b''))

    def test_stdout_byte_writes_handle_short_zero_and_would_block(self):
        control = self.run_with_stdout(self.invocation('--help', inject='pass'), False)
        self.assertEqual(control.returncode, 0, control.stderr)
        help_bytes = control.stdout
        self.assertTrue(help_bytes.startswith(b'usage: '))
        inject = '''
import errno
import os
write = os.write
attempts = 0
def limited(fd, data):
    global attempts
    if fd != 1:
        return write(fd, data)
    attempts += 1
    if attempts == 2:
        if mode == 'zero':
            return 0
        if mode == 'would-block':
            raise BlockingIOError(errno.EAGAIN, 'fixture would block')
    return write(fd, data[:3])
os.write = limited
'''
        for mode, code, output in (('short', 0, help_bytes), ('zero', 2, help_bytes[:3]),
                                   ('would-block', 2, help_bytes[:3])):
            with self.subTest(mode=mode):
                command = self.invocation('--help', inject=f'mode = {mode!r}\n' + inject)
                result = self.run_with_stdout(command, False)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (code, output, b''))

    def test_p1_b_shell_metacharacters_are_literal(self):
        stub = self.put(f'{CONTROL}/npm', '#!/bin/sh\nprintf "%s\\n" "$@" > .ai-factory/args\n')
        stub.chmod(0o700)
        self.checks(dict(name='one', argv=['npm', 'test', '&&', 'rm', 'x']))
        self.call(0, env=dict(ENV, PATH=f'{stub.parent}{os.pathsep}{ENV["PATH"]}'))
        self.assertEqual((self.root / CONTROL / 'args').read_text().splitlines(),
                         ['test', '&&', 'rm', 'x'])

    def test_p1_c_ci_does_not_supply_commands(self):
        reads = self.root / CONTROL / 'ci-reads'
        audit = f"""
import os
def audit(event, args):
    if event == 'open' and isinstance(args[0], (str, bytes)):
        path = Path(os.fsdecode(args[0]))
        if path.parts[-3:] == ('.github', 'workflows', 'ci.yml'):
            with open({str(reads)!r}, 'a') as log:
                log.write('open\\n')
sys.addaudithook(audit)
"""
        self.call(2, inject=audit)
        self.assert_preflight()
        self.checks()
        self.call(2, inject=audit)
        self.assert_preflight()
        self.checks(dict(name='one', argv=['']))
        self.call(2, inject=audit)
        self.assert_preflight()
        self.assertFalse(reads.exists())

    def test_p1_d_strict_list_and_selection(self):
        self.checks(self.check())
        self.call(2, '--check', 'one', '--check', 'unitt')
        self.assert_preflight()
        for content in (
            '{"schema":1,"checks":[{"name":"one","argv":["sh"],"other":true}]}',
            '{"schema":1,"checks":[{"name":"one","argv":["sh"],"argv":["sh"]}]}',
            '{"schema":true,"checks":[{"name":"one","argv":["sh"]}]}',
            '{"schema":1,"checks":[{"name":"one","argv":["sh","\\u007f"]}]}',
            json.dumps({'schema': 1, 'checks': [self.check(), self.check()]}),
            b'\xff',
        ):
            with self.subTest(content=content):
                self.put(LIST, content)
                self.call(2)
                self.assert_preflight()
        self.checks(self.check()).chmod(0o660)
        self.call(2)
        self.assert_preflight()

    def test_p2_a_change_and_dirty_to_dirty_stop(self):
        self.checks(self.check(code="Path('package.json').write_text('rewritten')"), self.check('two'))
        data = self.call(1)
        self.assert_stopped(data)
        self.assertIn('snapshot changed', str(data['reasons']))
        (self.root / CONTROL / 'one.ran').unlink()
        self.put('package.json', '{"scripts":{"test":"dirty before start"}}')
        data = self.call(1)
        self.assert_stopped(data)
        self.assertEqual(data['baseline']['status_hex'], data['checks'][0]['snapshot']['status_hex'])
        self.assertIn('dirty start', data['checks'][1]['reason'])

    def test_p2_b_head_change_stops_even_with_empty_status(self):
        self.git('branch', 'other')
        self.put('test_sample.py', '# new head\n')
        self.commit()
        self.checks(self.check(code="import subprocess\nsubprocess.run(['git','switch','-q','other'], check=True)"),
                    self.check('two'))
        data = self.call(1)
        self.assert_stopped(data)
        self.assertEqual(data['checks'][0]['snapshot']['status_hex'], '')
        self.assertNotEqual(data['head'], data['checks'][0]['snapshot']['head'])

    def test_p2_c_timeout_reaps_leader_and_worker(self):
        self.checks(self.check(code="""
import os, signal, subprocess, time
worker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
def stop(*args):
    worker.wait(timeout=3)
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
Path('.ai-factory/pids').write_text(f'{os.getpid()} {worker.pid}')
print('a' * 100000, flush=True)
print('tail sentinel', flush=True)
time.sleep(15)
"""), self.check('two'))
        data = self.call(1, '--timeout', '0.8')
        self.assert_stopped(data)
        check = data['checks'][0]
        self.assertTrue(check['timeout'])
        self.assertEqual(check['group'], 'gone')
        self.assertEqual(check['exit_code'], 0)
        self.assertFalse((self.root / MARKER).exists())
        for pid in map(int, (self.root / CONTROL / 'pids').read_text().split()):
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        log = self.root / check['log']
        self.assertEqual(len(log.read_bytes()), 64 * 1024)
        self.assertTrue(log.read_bytes().endswith(b'tail sentinel\n'))
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_p2_d_missing_executable_and_exit_127_differ(self):
        self.checks(dict(name='one', argv=[str(self.cwd / 'missing-executable')]))
        data = self.call(1)
        self.assertFalse(data['usable'])
        self.assertIsNotNone(data['checks'][0]['spawn_error'])
        self.assertIsNone(data['checks'][0]['exit_code'])
        self.assertFalse((self.root / MARKER).exists())
        self.checks(self.check(code='sys.exit(127)'))
        data = self.call(1)
        self.assertTrue(data['usable'])
        self.assertIsNone(data['checks'][0]['spawn_error'])
        self.assertEqual(data['checks'][0]['exit_code'], 127)

    def test_p2_e_root_lost_git_unborn_and_worktree(self):
        self.checks(self.check())
        self.call(2, project=self.root / CONTROL)
        self.assert_preflight()
        git_dir = self.root / '.git'
        git_dir.rename(self.cwd / 'saved-git')
        self.call(2)
        self.assert_preflight()
        (self.cwd / 'saved-git').rename(git_dir)
        self.git('symbolic-ref', 'HEAD', 'refs/heads/unborn')
        data = self.call(1)
        self.assertFalse(data['usable'])
        self.assertFalse(self.ran())
        self.assertIsNone(data['head'])
        linked = self.cwd / 'linked'
        ref = self.git('for-each-ref', '--format=%(refname)', 'refs/heads')
        self.git('worktree', 'add', '-q', '--detach', str(linked), ref)
        (linked / CONTROL).mkdir()
        shutil.copyfile(self.root / LIST, linked / LIST)
        data = self.call(0, project=linked)
        self.assertEqual(data['project_root'], str(linked))
        self.assertTrue((linked / CONTROL / 'one.ran').exists())

    def test_p2_f_usable_foreground_and_published_metadata(self):
        path = self.checks(self.check(code="print('kept only on failure')"), self.check('two'))
        data = self.call(0)
        self.assertTrue(data['usable'])
        self.assertEqual(data['head'], self.git('rev-parse', 'HEAD'))
        self.assertEqual(data['list_sha256'], sha(path.read_bytes()))
        self.assertEqual(data['baseline'], data['checks'][1]['snapshot'])
        directory = self.root / data['run_directory']
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual((directory / 'run.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads((directory / 'run.json').read_bytes()), data)
        self.assertFalse(list(directory.glob('*.log')))
        for check in data['checks']:
            self.assertEqual(check['status'], 'passed')
            self.assertLessEqual(check['start'], check['end'])
            self.assertGreater(check['duration_seconds'], 0)

    def assert_git_observation_refused(self, data, command, snapshot, *, ran_first=True):
        self.assert_stopped(data, ran_first=ran_first)
        self.assertIn(f'git {command} emitted stderr', ' '.join(snapshot['reasons']))
        self.assertNotIn('unreadable', json.dumps(data['reasons']))
        self.assertIsNone(data['trace'])
        self.assertNotIn('kit_evidence', data)

    @unittest.skipIf(os.geteuid() == 0, 'root can read mode-000 directories')
    def test_p2_status_cannot_observe_unreadable_directory(self):
        hidden = self.root / 'unreadable'
        create = "Path('unreadable').mkdir()\nPath('unreadable/file').touch()\nPath('unreadable').chmod(0)"
        for phase in ('clean', 'baseline', 'after-first'):
            with self.subTest(phase=phase):
                for path in (REPORT, f'{CONTROL}/one.ran', f'{CONTROL}/two.ran'):
                    (self.root / path).unlink(missing_ok=True)
                self.checks(self.check(code=self.write_xml() + ('\n' + create if phase == 'after-first' else ''),
                                       report=self.junit()), self.check('two'))
                try:
                    if phase == 'baseline':
                        self.put('unreadable/file', '')
                        hidden.chmod(0)
                    data = self.call(0 if phase == 'clean' else 1, '--plan', 'plan.md')
                    if phase == 'clean':
                        self.assertTrue(data['usable'])
                        self.assertIn('kit_evidence', data)
                        self.assertTrue(self.ran('two'))
                    else:
                        snapshot = data['baseline'] if phase == 'baseline' else data['checks'][0]['snapshot']
                        self.assert_git_observation_refused(data, 'status', snapshot)
                finally:
                    if hidden.exists():
                        hidden.chmod(0o700)
                        self.assertIn('?? unreadable/file', self.git('status', '--porcelain', '-uall'))
                        shutil.rmtree(hidden)

    def test_p2_successful_git_probes_with_stderr_fail_closed(self):
        for command, phase in (('status', 'baseline'), ('status', 'after-first'),
                               ('ls-files', 'baseline'), ('rev-parse', 'baseline'),
                               ('check-ignore', 'baseline')):
            with self.subTest(command=command, phase=phase):
                for path in (REPORT, f'{CONTROL}/one.ran', f'{CONTROL}/two.ran'):
                    (self.root / path).unlink(missing_ok=True)
                self.checks(self.check(code=self.write_xml(), report=self.junit()), self.check('two'))
                data = self.call(1, '--plan', 'plan.md', inject=f"""
original = m.subprocess.run
snapshot = m.Checkout.snapshot
in_snapshot = False
def observe(self, *args):
    global in_snapshot
    in_snapshot = Path({str(self.root / CONTROL / 'one.ran')!r}).exists() == ({phase!r} == 'after-first')
    try:
        return snapshot(self, *args)
    finally:
        in_snapshot = False
def warn(argv, **kwargs):
    result = original(argv, **kwargs)
    if in_snapshot and argv[4] == {command!r} and result.returncode == 0:
        result.stderr = b'private path: /unreadable'
    return result
m.Checkout.snapshot = observe
m.subprocess.run = warn
""")
                snapshot = data['baseline'] if phase == 'baseline' else data['checks'][0]['snapshot']
                self.assert_git_observation_refused(data, command, snapshot, ran_first=command != 'rev-parse')

    def test_p2_g_red_check_is_usable_and_continues(self):
        self.checks(self.check(code="print('red')\nsys.exit(7)"), self.check('two'))
        data = self.call(1)
        self.assertTrue(data['usable'])
        self.assertTrue(self.ran('two'))
        self.assertEqual(data['checks'][0]['exit_code'], 7)
        self.assertEqual((self.root / data['checks'][0]['log']).read_text(), 'red\n')

    def test_r_d_publication_refuses_final_collision_and_link_failure(self):
        self.checks(self.check(code=f"""
run, = [path for path in Path({RUNS!r}).iterdir() if path.is_dir()]
(run / 'run.json').write_text('child bytes')
"""))
        data = self.call(1)
        self.assertFalse(data['usable'])
        self.assertIn('publication failed', str(data['reasons']))
        self.assertEqual((self.root / data['run_directory'] / 'run.json').read_text(), 'child bytes')
        self.checks(self.check())
        data = self.call(1, inject="""
def refuse_link(*args, **kwargs):
    raise OSError('link unsupported')
m.os.link = refuse_link
""")
        self.assertFalse(data['usable'])
        self.assertEqual(list((self.root / data['run_directory']).iterdir()),
                         [self.root / data['run_directory'] / 'junit'])

    def test_r_d_post_link_cleanup_does_not_change_published_outcome(self):
        self.checks(self.check(code=self.write_xml(), report=self.junit()))
        data = self.call(0, '--plan', 'plan.md', stderr='run record temp cleanup failed\n', inject="""
original = m.os.unlink
def refuse_cleanup(path, *, dir_fd=None):
    if path.startswith('.run-') and path.endswith('.tmp'):
        m.os.stat('run.json', dir_fd=dir_fd, follow_symlinks=False)
        raise PermissionError('temp unlink refused')
    return original(path, dir_fd=dir_fd)
m.os.unlink = refuse_cleanup
""")
        directory = self.root / data['run_directory']
        final = directory / 'run.json'
        self.assertEqual(json.loads(final.read_bytes()), data)
        self.assertTrue(data['usable'])
        self.assertIn('kit_evidence', data)
        temp, = directory.glob('.run-*.tmp')
        self.assertTrue(temp.samefile(final))

    def test_r_d_interrupt_after_temp_write_withholds_publication(self):
        self.checks(self.check(code=self.write_xml(), report=self.junit()))
        ready = self.cwd / 'publication-ready'
        run = self.start('--plan', 'plan.md', inject=f"""
import json, signal, time
original_batch = m.run_batch
original_write = m.write_new
def capture_signal_state(*args):
    global received
    received = args[-1]
    return original_batch(*args)
def pause_after_temp_write(directory, name, data):
    original_write(directory, name, data)
    if name.startswith('.run-') and name.endswith('.tmp'):
        record = json.loads(data)
        assert record['exit'] == 0 and record['usable'] and record['kit_evidence']
        Path({str(ready)!r}).touch()
        deadline = time.monotonic() + 8
        while not received['signal'] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert received['signal'] == signal.SIGINT
m.run_batch = capture_signal_state
m.write_new = pause_after_temp_write
""")
        self.wait_path(ready, run)
        temp, = (self.root / RUNS).glob('*/.run-*.tmp')
        final = temp.with_name('run.json')
        self.assertFalse(final.exists())
        run.send_signal(signal.SIGINT)
        data = self.read_result(run, 1)
        self.assertFalse(data['usable'])
        self.assertNotIn('kit_evidence', data)
        self.assertIn('interrupted', data['reasons'])
        self.assertIn('run record publication withheld', data['reasons'])
        self.assertFalse(final.exists())
        self.assertFalse(temp.exists())

    def test_p2_h_flock_before_allocation_and_sequential_runs(self):
        self.checks(self.check())
        ready, release = self.cwd / 'lock-ready', self.cwd / 'lock-release'
        first = self.start(inject=f"""
original = m.lock_runs
def pause(*args):
    lock = original(*args)
    Path({str(ready)!r}).touch()
    while not Path({str(release)!r}).exists():
        m.time.sleep(0.01)
    return lock
m.lock_runs = pause
""")
        self.wait_path(ready, first)
        try:
            self.assertEqual([path.name for path in (self.root / RUNS).iterdir()], ['.lock'])
            self.assertIn('holds the lock', str(self.call(2)['reasons']))
            self.assertEqual([path.name for path in (self.root / RUNS).iterdir()], ['.lock'])
            self.assertFalse(self.ran())
        finally:
            release.touch()
        a = self.read_result(first, 0)
        b = self.call(0)
        c = self.call(0)
        self.assertEqual(len({item['run_id'] for item in (a, b, c)}), 3)

    def test_p2_i_hidden_index_flags_and_gitlinks(self):
        self.checks(self.check(), self.check('two'))
        self.git('update-index', '--assume-unchanged', 'test_sample.py')
        data = self.call(1)
        self.assert_stopped(data)
        self.assertIn('hidden index flag', data['reasons'])
        self.git('update-index', '--no-assume-unchanged', 'test_sample.py')
        self.checks(self.check(code="""import subprocess
subprocess.run(['git','update-index','--skip-worktree','test_sample.py'], check=True)
"""), self.check('two'))
        data = self.call(1)
        self.assert_stopped(data)
        self.assertIn('hidden index flag', data['reasons'])
        self.git('update-index', '--no-skip-worktree', 'test_sample.py')
        self.git('update-index', '--add', '--cacheinfo', '160000', self.git('rev-parse', 'HEAD'), 'linked-sub')
        self.git('commit', '-qm', 'unsupported index layout')
        data = self.call(1)
        self.assert_stopped(data)
        self.assertIn('unsupported layout: gitlinks', data['reasons'])

    def test_p2_j_scrubs_git_environment_for_probes_and_children(self):
        other = self.cwd / 'other'
        self.git('clone', '-q', str(self.root), str(other), root=self.cwd)
        (other / 'test_sample.py').write_text('added trailing whitespace \n')
        self.checks(self.check(code="""
import os, subprocess
assert not any(key.startswith('GIT_') for key in os.environ)
subprocess.run(['git','diff','--check','HEAD'], check=True)
"""))
        data = self.call(0, env=dict(ENV, GIT_DIR=str(other / '.git'), GIT_WORK_TREE=str(other),
                                     GIT_TEST_DIFFERENT='fixture'))
        self.assertEqual(data['project_root'], str(self.root))

    def test_p2_k_background_writer_latches_refusal_before_pipe_eof(self):
        worker_code = f"""
import fcntl, os, time
from pathlib import Path
with open('.ai-factory/worker.lock', 'w') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    ready = Path('.ai-factory/worker.ready')
    ready.write_text(str(os.getpid()))
    ready.rename('.ai-factory/worker')
    time.sleep(60)
    Path({REPORT!r}).write_text({XML!r})
"""
        self.checks(self.check(code=f"""
import subprocess, time
subprocess.Popen([sys.executable, '-c', {worker_code!r}])
while not Path('.ai-factory/worker').exists():
    time.sleep(0.01)
""", report=self.junit()), self.check('two'))
        data = self.call(1, '--timeout', '0.8', '--plan', 'plan.md')
        pid = int((self.root / CONTROL / 'worker').read_text())
        deadline = time.monotonic() + 1
        with (self.root / CONTROL / 'worker.lock').open() as lock:
            while True:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                if time.monotonic() >= deadline:
                    # Even if init retains the PID as a zombie, exit releases the lock.
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        self.fail(f'background writer {pid} still holds its lock after the runner returned')
                    break
                time.sleep(0.02)
        group = data['checks'][0]['group']
        if group == 'gone':
            self.assertFalse((self.root / MARKER).exists())
        else:
            # The runner can still observe an orphan zombie's process group.
            self.assertEqual(group, 'present')
            self.assertTrue((self.root / MARKER).is_file())
        self.assert_stopped(data)
        self.assertFalse(data['checks'][0]['timeout'])
        self.assertIn('background process outlived the check', data['reasons'])
        self.assertEqual(data['junit'], [])
        self.assertIsNone(data['trace'])
        self.assertFalse((self.root / REPORT).exists())

    def test_p2_l_runner_death_and_failed_cleanup_preserve_retry_barrier(self):
        marker = self.root / MARKER
        for before_pgid in (True, False):
            with self.subTest(before_pgid=before_pgid):
                ready = self.cwd / 'spawned'
                code = 'import time\ntime.sleep(12)'
                injection = None
                if before_pgid:
                    injection = f"""
original = m.subprocess.Popen
def pause(argv, *args, **kwargs):
    process = original(argv, *args, **kwargs)
    if kwargs.get('start_new_session'):
        ready = Path({str(ready)!r})
        temp = ready.with_suffix('.tmp')
        temp.write_text(str(process.pid))
        temp.rename(ready)
        m.time.sleep(12)
    return process
m.subprocess.Popen = pause
"""
                else:
                    ready = self.root / CONTROL / 'active'
                    code = """
import os, signal, subprocess, time
worker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
def stop(*args):
    worker.wait(timeout=3)
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
temp = Path('.ai-factory/active.tmp')
temp.write_text(f'{os.getpid()} {worker.pid}')
temp.rename('.ai-factory/active')
time.sleep(12)
"""
                self.checks(self.check(code=code, report=self.junit()), self.check('two'))
                run = self.start(inject=injection)
                self.wait_path(ready, run)
                pid, *workers = map(int, ready.read_text().split())
                try:
                    if not before_pgid:
                        self.wait_pgid(marker, run, pid)
                    run.kill()
                    run.communicate(timeout=5)
                    for options in ((), ('--dry-run',)):
                        data = self.call(2, *options)
                        self.assertIn('unresolved check from run', str(data['reasons']))
                    self.assertIn('delete the marker by hand',
                                  self.call(2, '--resolve-inflight', as_json=False))
                    self.assertEqual(json.loads(marker.read_bytes()).get('pgid'),
                                     None if before_pgid else pid)
                    self.assertFalse(self.ran('two'))
                    self.assertFalse((self.root / REPORT).exists())
                    for alive in [pid, *workers]:
                        os.kill(alive, 0)
                finally:
                    try:
                        os.killpg(pid, signal.SIGKILL if before_pgid else signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                if before_pgid:
                    marker.unlink()
                else:
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        try:
                            os.killpg(pid, 0)
                        except ProcessLookupError:
                            break
                        time.sleep(0.02)
                    # A host init that retains orphan zombies may keep the group observable.
                    if time.monotonic() < deadline:
                        self.call(0, '--resolve-inflight', as_json=False)
                        self.assertFalse(marker.exists())
                    else:
                        self.call(2, '--resolve-inflight', as_json=False)
                        marker.unlink()

        self.checks(self.check(), self.check('two'))
        data = self.call(1, inject="""
m.probe_group = lambda pgid: 'uncertain'
m.TERM_GRACE = m.KILL_GRACE = 0
""")
        self.assert_stopped(data)
        self.assertTrue((self.root / data['run_directory'] / 'run.json').is_file())
        self.assertTrue(marker.exists())
        self.call(2)
        self.call(0, '--resolve-inflight', as_json=False, inject="""
original = m.os.killpg
def probe_only(pgid, sig):
    assert sig == 0
    return original(pgid, sig)
m.os.killpg = probe_only
""")
        self.assertFalse(marker.exists())

    def test_p2_l2_two_resolvers_and_a_new_run_share_lock(self):
        self.checks(self.check(code="""
import time
while not Path('.ai-factory/finish').exists():
    time.sleep(0.01)
"""))
        self.put(MARKER, json.dumps(dict(GOOD_MARKER, pgid=2**31-1)))
        ready, release = self.cwd / 'resolve-ready', self.cwd / 'resolve-release'
        resolver = self.start('--resolve-inflight', as_json=False, inject=f"""
original = m.probe_group
def pause(pgid):
    Path({str(ready)!r}).touch()
    while not Path({str(release)!r}).exists():
        m.time.sleep(0.01)
    return original(pgid)
m.probe_group = pause
""")
        self.wait_path(ready, resolver)
        try:
            self.assertIn('holds the lock', self.call(2, '--resolve-inflight', as_json=False))
            self.call(2)
            self.assertFalse(self.ran())
        finally:
            release.touch()
        stdout, stderr = resolver.communicate(timeout=10)
        self.assertEqual(resolver.returncode, 0, (stdout, stderr))
        run = self.start()
        self.wait_path(self.root / CONTROL / 'one.ran', run)
        try:
            marker = self.root / MARKER
            deadline = time.monotonic() + 5
            raw = marker.read_bytes()
            while b'"pgid"' not in raw and time.monotonic() < deadline:
                time.sleep(0.01)
                raw = marker.read_bytes()
            self.assertIn('pgid', json.loads(raw))
            self.assertIn('holds the lock', self.call(2, '--resolve-inflight', as_json=False))
            self.assertEqual(marker.read_bytes(), raw)
        finally:
            self.put(f'{CONTROL}/finish', '')
        self.read_result(run, 0)
        self.assertFalse((self.root / MARKER).exists())

    def test_p2_interrupt_cleans_group_and_stops(self):
        self.checks(self.check(code='import time\ntime.sleep(12)'), self.check('two'))
        run = self.start()
        self.wait_path(self.root / CONTROL / 'one.ran', run)
        run.send_signal(signal.SIGINT)
        data = self.read_result(run, 1)
        self.assert_stopped(data)
        self.assertIn('interrupted', data['reasons'])
        self.assertEqual(data['checks'][0]['group'], 'gone')
        self.assertFalse((self.root / MARKER).exists())

    def test_p2_l_replacement_marker_is_preserved_and_stops_batch(self):
        saved = MARKER + '.original'
        self.checks(self.check(code=f"""
Path({MARKER!r}).rename({saved!r})
Path({MARKER!r}).write_text('replacement marker')
"""), self.check('two'))
        data = self.call(1)
        self.assert_stopped(data)
        self.assertNotIn('kit_evidence', data)
        self.assertIn('in-flight marker changed during the check', str(data['reasons']))
        self.assertEqual((self.root / MARKER).read_text(), 'replacement marker')
        self.assertEqual(json.loads((self.root / saved).read_bytes())['run_id'], data['run_id'])

    def test_p2_interrupt_before_spawn_leaves_check_not_run(self):
        for phase in ('list', 'marker'):
            with self.subTest(phase=phase):
                (self.root / REPORT).unlink(missing_ok=True)
                (self.root / CONTROL / 'one.ran').unlink(missing_ok=True)
                first = self.check(code=self.write_xml(), report=self.junit())
                second = self.check('two')
                self.checks(first, second)
                spawned = self.root / CONTROL / 'spawned-two'
                data = self.call(1, '--plan', 'plan.md', inject=f"""
import os, signal
def audit(event, args):
    if event == 'subprocess.Popen' and args[1] == {second['argv']!r}:
        Path({str(spawned)!r}).touch()
sys.addaudithook(audit)
if {phase!r} == 'list':
    original = m.list_guard
    calls = 0
    def interrupt(*args):
        global calls
        calls += 1
        if calls == 3:
            os.kill(os.getpid(), signal.SIGINT)
        return original(*args)
    m.list_guard = interrupt
else:
    original = m.os.open
    markers = 0
    def interrupt(path, *args, **kwargs):
        global markers
        fd = original(path, *args, **kwargs)
        if path == m.MARKER:
            markers += 1
            if markers == 2:
                os.kill(os.getpid(), signal.SIGINT)
        return fd
    m.os.open = interrupt
""")
                self.assertFalse(spawned.exists())
                self.assert_stopped(data)
                self.assertEqual(data['checks'][0]['status'], 'passed')
                self.assertEqual(data['checks'][1]['reason'], 'interrupted')
                self.assertIn('interrupted', data['reasons'])
                self.assertNotIn('kit_evidence', data)
                self.assertFalse((self.root / MARKER).exists())

    def test_p3_a_preexisting_report_never_eligible(self):
        self.checks(self.check(code=self.write_xml(), report=self.junit()))
        path = self.put(REPORT, 'old report')
        os.utime(path, (2_000_000_000, 2_000_000_000))
        data = self.call(1, '--plan', 'plan.md')
        self.assertTrue(self.ran())
        self.assertIn('present before this check', data['checks'][0]['junit']['reason'])
        self.assertEqual(path.read_text(), XML)
        self.assertIsNone(data['trace'])
        path.unlink()
        self.checks(self.check(code=self.write_xml()),
                    self.check('two', self.write_xml(), self.junit()))
        data = self.call(1, '--plan', 'plan.md')
        self.assertTrue(self.ran('two'))
        self.assertIn('present before this check', data['checks'][1]['junit']['reason'])
        self.assertIsNone(data['trace'])

    def test_p3_b_fresh_report_and_unchanged_c4_result(self):
        path = self.checks(self.check(code=self.write_xml(), report=self.junit()))
        data = self.call(0, '--plan', 'plan.md')
        self.assertTrue(data['complete_reports'])
        self.assertTrue(data['trace_digests_match'])
        self.assertEqual(data['trace']['evidence_label'], 'author-supplied, freshness not proven')
        self.assertIn(data['head'], data['kit_evidence'])
        self.assertIn(sha(path.read_bytes()), data['kit_evidence'])
        self.assertEqual(data['junit'][0]['sha256'], sha(XML.encode()))
        self.assertEqual(data['trace']['counts']['evidence_passed'], 1)
        self.assertEqual((self.root / data['junit'][0]['path']).read_text(), XML)

    def test_p3_c_symlink_fifo_and_oversized_report_are_refused(self):
        for code in (f'Path({REPORT!r}).symlink_to({str(self.sentinel)!r})',
                     f'import os\nos.mkfifo({REPORT!r})',
                     f"Path({REPORT!r}).write_bytes(b'x' * (8 * 1024 * 1024 + 1))"):
            with self.subTest(code=code):
                self.checks(self.check(code=code, report=self.junit()))
                data = self.call(1, '--plan', 'plan.md')
                self.assertTrue(self.ran())
                self.assertEqual(data['junit'], [])
                self.assertIn('collection refused', data['checks'][0]['junit']['reason'])
                (self.root / REPORT).unlink()

    def test_p3_d_distinct_report_destinations_and_bases(self):
        self.put('a/test_sample.py', '')
        self.put('b/test_sample.py', '')
        self.put('plan.md', table('unit `a/test_sample.py`', 'unit `b/test_sample.py`'))
        self.commit()
        a, b = f'{CONTROL}/a/junit.xml', f'{CONTROL}/b/junit.xml'
        labels = '<testsuite><testcase name="search" classname="test_sample.py"/></testsuite>'
        self.checks(self.check(code=self.write_xml(a), report=self.junit(a, 'a')),
                    self.check('two', self.write_xml(b, labels), self.junit(b, 'b', 'labels')))
        data = self.call(0, '--plan', 'plan.md')
        self.assertEqual(data['trace']['counts']['evidence_passed'], 2)
        self.assertEqual([(Path(r['path']).name, r['base'], r['mode']) for r in data['trace']['reports']],
                         [('one.xml', 'a', 'file'), ('two.xml', 'b', 'labels')])

    def test_p3_e_shared_destination_rejected_even_with_different_bases(self):
        self.checks(self.check(report=self.junit()), self.check('two', report=self.junit(base='a')))
        self.assertIn('shared JUnit destination', str(self.call(2)['reasons']))
        self.assert_preflight()

    def test_p3_e_case_folded_absent_destination_rejected(self):
        alias = f'{CONTROL}/JUNIT.XML'
        self.assertFalse((self.root / REPORT).exists())
        self.assertFalse((self.root / alias).exists())
        self.checks(self.check(code=self.write_xml(), report=self.junit()),
                    self.check('two', self.write_xml(alias), self.junit(alias)))
        self.assertIn('shared JUnit destination', str(self.call(2)['reasons']))
        self.assert_preflight()
        self.assertFalse(self.ran('two'))

    def test_p3_e_canonically_equivalent_destinations_rejected(self):
        composed, decomposed = 'caf\u00e9', 'cafe\u0301'
        for first, second in ((f'{composed}.xml', f'{decomposed}.xml'),
                              (f'{composed}/junit.xml', f'{decomposed}/junit.xml')):
            with self.subTest(first=first, second=second):
                a, b = f'{CONTROL}/{first}', f'{CONTROL}/{second}'
                self.assertFalse((self.root / a).exists())
                self.assertFalse((self.root / b).exists())
                self.checks(self.check(code=self.write_xml(a), report=self.junit(a)),
                            self.check('two', self.write_xml(b, XML + ' '), self.junit(b)))
                self.assertIn('shared JUnit destination', str(self.call(2, '--plan', 'plan.md')['reasons']))
                self.assert_preflight()
                self.assertFalse(self.ran('two'))

    def test_p3_e_non_utf8_report_paths_and_bases_refused(self):
        composed, escaped = 'caf\u00e9', 'caf\udcc3\udca9'
        for first, second, base in (
            (f'{CONTROL}/{composed}.xml', f'{CONTROL}/{escaped}.xml', '.'),
            (f'{CONTROL}/{composed}/junit.xml', f'{CONTROL}/{escaped}/junit.xml', '.'),
            (f'{CONTROL}/{composed}.xml', f'{CONTROL}/cafe.xml', escaped),
        ):
            with self.subTest(second=second, base=base):
                self.checks(self.check(code=self.write_xml(first), report=self.junit(first)),
                            self.check('two', self.write_xml(second, XML + ' '), self.junit(second, base)))
                for args in (('--dry-run',), ()):
                    data = self.call(2, '--plan', 'plan.md', *args)
                    self.assertIn('utf-8', str(data['reasons']))
                    self.assert_preflight()
                    self.assertFalse(self.ran('two'))

        a, b = f'{CONTROL}/{composed}.xml', f'{CONTROL}/cafe.xml'
        self.checks(self.check(code=self.write_xml(a), report=self.junit(a)),
                    self.check('two', self.write_xml(b), self.junit(b)))
        dry = self.call(3, '--dry-run')
        self.assertEqual([check['argv'] for check in dry['selection']],
                         [check['argv'] for check in json.loads((self.root / LIST).read_bytes())['checks']])
        data = self.call(0, '--plan', 'plan.md')
        self.assertEqual(len(data['junit']), 2)
        self.assertFalse((self.root / a).samefile(self.root / b))

    def test_p3_f_existing_and_later_hardlinks_never_spawn_affected_check(self):
        outside = str(self.sentinel)
        overwrite = self.write_xml()
        self.checks(self.check(code=overwrite, report=self.junit()))
        os.link(outside, self.root / REPORT)
        self.assertIn('unsafe JUnit destination', str(self.call(2)['reasons']))
        self.assert_preflight()
        (self.root / REPORT).unlink()
        self.checks(self.check(code=f'import os\nos.link({outside!r}, {REPORT!r})'),
                    self.check('two', overwrite, self.junit()))
        data = self.call(1)
        self.assert_stopped(data)
        self.assertIn('unsafe JUnit destination', str(data['reasons']))

    def test_p3_f2_symlinked_parent_initial_later_and_during_collection(self):
        directory = f'{CONTROL}/reports'
        path = f'{directory}/junit.xml'
        link = f'Path({directory!r}).symlink_to({str(self.outside)!r})'
        overwrite = f'Path({path!r}).write_text("truncated")'
        self.checks(self.check(code=overwrite, report=self.junit(path)))
        (self.root / directory).symlink_to(self.outside)
        self.call(2)
        self.assert_preflight()
        (self.root / directory).unlink()
        self.checks(self.check(code=link), self.check('two', overwrite, self.junit(path)))
        self.assert_stopped(self.call(1))
        (self.root / directory).unlink()
        self.checks(self.check(code=link, report=self.junit(path)))
        data = self.call(1)
        self.assertEqual(data['junit'], [])
        self.assertIn('collection refused', data['checks'][0]['junit']['reason'])

    def test_p3_g_moved_run_publishes_only_through_held_descriptors(self):
        self.checks(self.check(code=f"""
run, = [p for p in Path({RUNS!r}).iterdir() if p.is_dir()]
run.rename(Path({CONTROL!r}) / 'moved')
run.symlink_to({str(self.outside)!r})
"""), self.check('two'))
        data = self.call(1)
        self.assert_stopped(data)
        self.assertIn('write boundary lost', data['reasons'])
        self.assertFalse((self.outside / 'run.json').exists())
        self.assertEqual(json.loads((self.root / CONTROL / 'moved/run.json').read_bytes()), data)

    def test_p4_a_dry_run_no_child_lock_or_bytecode(self):
        fake = self.fake_kit()
        self.checks(self.check(), self.check('two'), self.check('three'))
        data = self.call(3, '--dry-run', '--check', 'three', '--check', 'one', tool=fake)
        self.assertEqual([check['name'] for check in data['selection']], ['one', 'three'])
        self.assert_preflight()
        self.assertFalse(self.ran('three'))
        self.assertEqual(list(self.cwd.rglob('__pycache__')), [])

    def test_p4_b_no_runner_route_from_connect_update_or_hooks(self):
        self.checks(self.check())
        paths = [ROOT / 'tools' / name for name in
                 ('connect-project.py', 'projects.py', 'kit.py', 'connect-capture.py',
                  'instruction_update.py', 'capture_update.py')]
        for path in paths:
            with self.subTest(path=path.name):
                self.assertNotIn('check_run', path.read_text())
        dry_connect = subprocess.run([sys.executable, '-I', str(ROOT / 'tools/kit.py'), 'project',
                                      'install', '--help'], cwd=self.root, env=ENV,
                                     capture_output=True, timeout=10)
        self.assertEqual(dry_connect.returncode, 0, dry_connect.stderr)
        self.assert_preflight()

    def test_p4_c_ignored_untracked_real_control_directory_required(self):
        path = self.checks(self.check())
        self.exclude.write_text('')
        self.call(2)
        self.assert_preflight()
        self.git('add', '--', LIST)
        self.exclude.write_text('/.ai-factory/\n')
        self.call(2)
        self.assert_preflight()
        self.git('reset', '-q', 'HEAD', '--', LIST)
        self.exclude.write_text(f'/{CONTROL}/*\n!/{LIST}\n')
        self.call(2)
        self.assert_preflight()
        self.exclude.write_text('/.ai-factory/\n')
        path.unlink()
        (self.root / CONTROL).rmdir()
        (self.root / CONTROL).symlink_to(self.outside, target_is_directory=True)
        self.call(2)
        self.assert_preflight()
        self.assertEqual(list(self.outside.iterdir()), [self.sentinel])

    def test_p4_c_output_exceptions_refused_before_allocation(self):
        sentinel = f'{CONTROL}/second.status'
        self.checks(self.check(code=self.write_xml(), report=self.junit()),
                    self.check('two', f"""
import subprocess
Path({sentinel!r}).write_bytes(subprocess.check_output(
    ['git', 'status', '--porcelain=v1', '-uall']))
"""))
        for name in ('run.json', 'one.xml'):
            with self.subTest(name=name):
                self.exclude.write_text(f'/{CONTROL}/**\n!/{RUNS}/\n!/{RUNS}/**/\n!{name}\n')
                for args in (('--dry-run',), ()):
                    with self.subTest(args=args):
                        data = self.call(2, '--plan', 'plan.md', *args)
                        self.assertFalse(data['usable'])
                        self.assertNotIn('kit_evidence', data)
                        self.assert_preflight()
                        self.assertFalse(self.ran('two'))
                        self.assertFalse((self.root / sentinel).exists())

        self.exclude.write_text(f'/{CONTROL}/\n')
        self.call(3, '--dry-run', '--plan', 'plan.md')
        self.assert_preflight()
        data = self.call(0, '--plan', 'plan.md')
        self.assertTrue(data['usable'])
        self.assertIn('kit_evidence', data)
        self.assertEqual((self.root / sentinel).read_bytes(), b'')
        self.assertEqual(self.git('status', '--porcelain=v1', '-uall'), '')

    def test_p4_c_actual_output_ignore_failure_withholds_credit(self):
        for name in ('run-directory', 'junit', 'one.xml', 'one.log', 'temp', 'run.json'):
            with self.subTest(name=name):
                first = (self.check(code="print('red'); raise SystemExit(7)") if name == 'one.log'
                         else self.check(code=self.write_xml(), report=self.junit()))
                self.checks(first, self.check('two'))
                data = self.call(2 if name in ('run-directory', 'junit') else 1,
                                 '--plan', 'plan.md', inject=f"""
original = m.subprocess.run
target = {name!r}
def observe(argv, **kwargs):
    result = original(argv, **kwargs)
    if argv[4:7] == ['check-ignore', '-q', '--']:
        path = Path(argv[-1])
        if path.is_relative_to({RUNS!r}) and (
                (target == 'run-directory' and m.RUN_ID.fullmatch(path.name)) or
                (target == 'temp' and path.match('.run-*.tmp')) or path.name == target):
            if target == 'run.json' or (kwargs['cwd'] / path).exists():
                result.returncode = 1
    return result
m.subprocess.run = observe
""")
                self.assertFalse(data['usable'])
                self.assertNotIn('kit_evidence', data)
                self.assertIn('runner output is tracked or not ignored', str(data['reasons']))
                directory = self.root / data['run_directory']
                self.assertFalse((directory / 'run.json').exists())
                self.assertFalse(list(directory.glob('.run-*.tmp')))
                if name not in ('temp', 'run.json'):
                    self.assertIsNone(data['trace'])
                    self.assertFalse(self.ran('two'))
                if name in ('run-directory', 'junit'):
                    self.assertFalse(self.ran('one'))
                for check in ('one', 'two'):
                    (self.root / CONTROL / f'{check}.ran').unlink(missing_ok=True)
                (self.root / REPORT).unlink(missing_ok=True)

    def test_p4_c_baseline_exclusion_loss_refuses_first_launch(self):
        self.checks(self.check(code=self.write_xml(), report=self.junit()), self.check('two'))
        for patterns in ('', f'/{CONTROL}/*\n!/{LIST}\n'):
            with self.subTest(patterns=patterns):
                self.exclude.write_text(f'/{CONTROL}/\n')
                data = self.call(2, '--plan', 'plan.md', inject=f"""
original = m.kit_identity
def change_exclude_before_baseline():
    identity = original()
    Path({str(self.exclude)!r}).write_text({patterns!r})
    return identity
m.kit_identity = change_exclude_before_baseline
""")
                self.assert_stopped(data, ran_first=False)
                self.assertFalse((self.root / MARKER).exists())
                self.assertFalse(data['baseline']['ignore']['ignored'][LIST])
                self.assertNotIn('kit_evidence', data)
                self.assertIsNone(data['trace'])

    def test_p4_c_tracked_control_sibling_refused_even_when_ignore_probes_agree(self):
        self.checks(self.check())
        self.put(f'{CONTROL}/tracked', '')
        self.git('add', '-f', '--', f'{CONTROL}/tracked')
        self.commit()
        self.assertEqual(self.git('ls-files', '--', CONTROL), f'{CONTROL}/tracked')
        # Some Git versions also refuse the directory ignore probe here.
        # Keep real tracked bytes and isolate the independent zero-tracked guard.
        data = self.call(2, inject="""
original = m.subprocess.run
def ignore_directory(argv, **kwargs):
    result = original(argv, **kwargs)
    if argv[4:7] == ['check-ignore', '-q', '--']:
        result.returncode = 0
    return result
m.subprocess.run = ignore_directory
""")
        self.assertIn('must be ignored and have no tracked files', str(data['reasons']))
        self.assert_preflight()

    def test_p4_c_indexed_control_aliases_refused_before_launch(self):
        self.checks(self.check(code=self.write_xml(), report=self.junit()), self.check('two'))
        alias = CONTROL.upper()
        for setting in ('true', 'false'):
            self.git('config', 'core.ignorecase', setting)
            for leaf in ('checks.json', 'tracked'):
                with self.subTest(ignorecase=setting, leaf=leaf):
                    indexed = f'{alias}/{leaf}'
                    local = self.root / CONTROL / leaf
                    if not local.exists():
                        self.put(f'{CONTROL}/{leaf}', '')
                    if (self.root / alias).exists():
                        self.assertTrue((self.root / indexed).samefile(local))
                    else:
                        self.put(indexed, local.read_bytes())
                    self.git('update-index', '--add', '--', indexed)
                    try:
                        self.assertEqual(self.git('ls-files', '--', f':(icase){CONTROL}'), indexed)
                        for args in (('--dry-run',), ()):
                            data = self.call(2, '--plan', 'plan.md', *args)
                            self.assertIn('must be ignored and have no tracked files', str(data['reasons']))
                            self.assert_preflight()
                            self.assertFalse(self.ran('two'))
                    finally:
                        self.git('update-index', '--force-remove', '--', indexed)
                        if not (self.root / alias).samefile(self.root / CONTROL):
                            shutil.rmtree(self.root / alias)
        self.call(3, '--plan', 'plan.md', '--dry-run')
        self.assert_preflight()
        data = self.call(0, '--plan', 'plan.md')
        self.assertTrue(self.ran('two'))
        self.assertIn('kit_evidence', data)

    def test_p4_c_snapshot_observes_new_indexed_control_alias(self):
        indexed = f'{CONTROL.upper()}/tracked'
        local = self.put(f'{CONTROL}/tracked', '')
        if (self.root / CONTROL.upper()).exists():
            self.assertTrue((self.root / indexed).samefile(local))
        else:
            self.put(indexed, '')
        self.checks(self.check(code=self.write_xml() + f"""
import subprocess
subprocess.run(['git', 'update-index', '--add', '--', {indexed!r}], check=True)
""", report=self.junit()), self.check('two'))
        data = self.call(1, '--plan', 'plan.md')
        self.assert_stopped(data)
        self.assertNotIn('kit_evidence', data)
        self.assertEqual(data['baseline']['ignore']['tracked_hex'], '')
        snapshot = data['checks'][0]['snapshot']
        self.assertEqual(bytes.fromhex(snapshot['ignore']['tracked_hex']), indexed.encode() + b'\0')
        self.assertIn(f'{CONTROL}/ is tracked or not ignored', snapshot['reasons'])

    def test_p4_c_indexed_control_alias_at_baseline_stops_first_launch(self):
        indexed = f'{CONTROL.upper()}/tracked'
        self.put(indexed, '')
        self.checks(self.check(code=self.write_xml(), report=self.junit()), self.check('two'))
        data = self.call(2, '--plan', 'plan.md', inject=f"""
original = m.kit_identity
def index_before_baseline():
    m.subprocess.run(['git', 'update-index', '--add', '--', {indexed!r}],
                     cwd={str(self.root)!r}, check=True)
    return original()
m.kit_identity = index_before_baseline
""")
        self.assert_stopped(data, ran_first=False)
        self.assertNotIn('kit_evidence', data)
        self.assertEqual(data['checks'][0]['status'], 'not run')
        self.assertEqual(bytes.fromhex(data['baseline']['ignore']['tracked_hex']),
                         indexed.encode() + b'\0')

    def test_p5_a_c4_standalone(self):
        self.put(REPORT, XML)
        result = subprocess.run([sys.executable, '-I', '-B', str(ROOT / 'tools/trace_check.py'),
                                 '--root', str(self.root), '--plan', 'plan.md', '--stage', 'ship',
                                 '--junit', '.', REPORT, '--json'], cwd=self.cwd, capture_output=True,
                                text=True, timeout=10)
        self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))
        data = json.loads(result.stdout)
        self.assertEqual(data['evidence_label'], 'author-supplied, freshness not proven')
        self.assertEqual(data['counts']['evidence_passed'], 1)
        self.assert_preflight()

    def test_p5_b_c4_nonzero_is_embedded_and_outer_exit_is_one(self):
        self.put('plan.md', 'no table')
        self.commit()
        self.checks(self.check())
        data = self.call(1, '--plan', 'plan.md')
        self.assertEqual(data['trace']['exit'], 3)
        self.assertNotIn('kit_evidence', data)
        self.checks(self.check(code=self.write_xml(body='invalid'), report=self.junit()))
        data = self.call(1, '--plan', 'plan.md')
        self.assertEqual(data['trace']['exit'], 2)
        self.assertNotIn('kit_evidence', data)

    def test_p5_b_red_run_and_existence_only_do_not_claim_row_credit(self):
        self.checks(self.check())
        data = self.call(0, '--plan', 'plan.md')
        self.assertTrue(data['trace_digests_match'])
        self.assertEqual(data['trace']['counts']['existence_only'], 1)
        self.assertNotIn('kit_evidence', data)
        self.checks(self.check(code=self.write_xml() + '\nsys.exit(7)', report=self.junit()))
        data = self.call(1, '--plan', 'plan.md')
        self.assertTrue(data['usable'])
        self.assertEqual(data['trace']['exit'], 0)
        self.assertNotIn('kit_evidence', data)

    def test_p5_c_incomplete_report_set_does_not_call_trace(self):
        self.checks(self.check(code=self.write_xml(), report=self.junit()),
                    self.check('two', report=self.junit(f'{CONTROL}/absent.xml')))
        data = self.call(1, '--plan', 'plan.md')
        self.assertTrue(data['usable'])
        self.assertFalse(data['complete_reports'])
        self.assertIsNone(data['trace'])
        self.assertEqual([check['status'] for check in data['checks']], ['passed', 'passed'])
        self.assertIn('incomplete report set', data['reasons'])

    def test_p5_d_altered_copies_and_plan_fail_digest_comparison(self):
        for mode in ('copy', 'plan'):
            with self.subTest(mode=mode):
                (self.root / REPORT).unlink(missing_ok=True)
                self.checks(self.check(code=self.write_xml(), report=self.junit()))
                data = self.call(1, '--plan', 'plan.md', inject=f"""
original = m.trace_check.run
def alter(args):
    path = Path(args.root) / (args.junit[0][1] if {mode!r} == 'copy' else args.plan)
    data = path.read_bytes()
    path.write_bytes(data + b'\\n')
    return original(args)
m.trace_check.run = alter
""")
                self.assertEqual(data['trace']['exit'], 0)
                self.assertFalse(data['trace_digests_match'])
                self.assertNotIn('kit_evidence', data)
                self.assertIn('C4 plan digest or JUnit tuple mismatch', data['reasons'])
                self.git('checkout', '--', 'plan.md')

    def test_p5_d_c4_report_tuple_field_and_count_mismatches(self):
        for field, value in (('path', 'other.xml'), ('mode', 'labels'), ('base', 'other'),
                             ('sha256', '0' * 64), ('count', None)):
            with self.subTest(field=field):
                (self.root / REPORT).unlink(missing_ok=True)
                self.checks(self.check(code=self.write_xml(), report=self.junit()))
                data = self.call(1, '--plan', 'plan.md', inject=f"""
original = m.trace_check.run
def alter(args):
    trace = original(args)
    assert trace['exit'] == 0 and trace['counts']['evidence_passed'] == 1
    if {field!r} == 'count':
        trace['reports'].append(trace['reports'][0].copy())
    else:
        trace['reports'][0][{field!r}] = {value!r}
    return trace
m.trace_check.run = alter
""")
                self.assertTrue(data['usable'])
                self.assertEqual(data['trace']['exit'], 0)
                self.assertFalse(data['trace_digests_match'])
                self.assertNotIn('kit_evidence', data)
                self.assertIn('C4 plan digest or JUnit tuple mismatch', data['reasons'])

    def test_p5_e_preflight_plan_and_report_limits(self):
        self.checks(*(self.check(f'x{i}', report=self.junit(f'{CONTROL}/{i}.xml')) for i in range(17)))
        self.assertIn('at most 16', str(self.call(2, '--plan', 'plan.md')['reasons']))
        self.assert_preflight()
        self.assertFalse(self.ran('x0'))
        self.checks(self.check())
        self.put('plan.md', b'x' * (2 * 1024 * 1024 + 1))
        self.assertIn('plan exceeds', str(self.call(2, '--plan', 'plan.md')['reasons']))
        self.assert_preflight()

    def test_p6_a_small_route_stays_optional(self):
        small = (ROOT / 'ai-factory/feature-lifecycle.md').read_text().split('- **Small:**', 1)[1]
        small = small.split('- **', 1)[0]
        self.assertIn('appropriate checks', small)
        self.assertNotIn('check_run.py', small)
        self.assertNotIn('run.json', small)

    def fake_kit(self):
        fake = self.cwd / 'fake-kit'
        for name in SIBLINGS:
            dest = fake / 'tools' / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / 'tools' / name, dest)
        return fake / 'tools/check_run.py'

    def install_receipt(self, tool, *, listed):
        fake = tool.parents[1]
        state = fake / '.ai-factory-state'
        state.mkdir(mode=0o700, exist_ok=True)
        (state / 'receipts').mkdir(exist_ok=True)
        (fake / 'rules').mkdir(exist_ok=True)
        (fake / 'rules/agent-entry.md').write_text('fixture entry')
        version = 'fixture'
        manifest = {'version': version}
        (fake / 'release-manifest.json').write_text(json.dumps(manifest))
        (fake / 'checksums.sha256').write_text('fixture checksums')
        names = ['rules/agent-entry.md', 'release-manifest.json', 'checksums.sha256']
        names.extend(f'tools/{name}' for name in SIBLINGS if name != tool.name or listed)
        signatures = {name: {'sha256': sha((fake / name).read_bytes()),
                             'mode': (fake / name).stat().st_mode & 0o777}
                      for name in names}
        tx = 'a' * 32
        identity = dict(version=version, components=['core'], files=signatures)
        (state / 'installed.json').write_text(json.dumps(dict(identity, latest=tx)))
        receipt = dict(id=tx, status='APPLIED', plan=dict(
            identity, root=str(fake), release_sha256=sha(self.kit_encode(manifest))))
        receipt['integrity'] = sha(self.kit_encode(receipt))
        (state / 'receipts' / f'{tx}.json').write_text(json.dumps(receipt))

    @staticmethod
    def kit_encode(value):
        return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + '\n').encode()

    def test_r_a_isolated_installed_source_and_older_receipt(self):
        fake = self.fake_kit()
        self.checks(self.check(code=self.write_xml(), report=self.junit()))
        for state in ('source', 'installed', 'older'):
            with self.subTest(state=state):
                (self.root / REPORT).unlink(missing_ok=True)
                if state != 'source':
                    self.install_receipt(fake, listed=state == 'installed')
                data = self.call(0, '--plan', 'plan.md', tool=fake)
                self.assertEqual(data['trace']['counts']['evidence_passed'], 1)
                if state == 'installed':
                    self.assertEqual(data['kit']['version'], 'fixture')
                    self.assertEqual(data['kit']['managed_root'], str(fake.parents[1]))
                else:
                    self.assertEqual(data['kit']['status'], 'unverified source copy')

    def test_r_a_identity_covers_the_shared_checkout_code(self):
        fake = self.fake_kit()
        self.checks(self.check())
        self.install_receipt(fake, listed=True)
        self.assertEqual(self.call(0, tool=fake)['kit']['version'], 'fixture')
        shared = fake.with_name('checkout.py')
        original = shared.read_bytes()
        shared.write_bytes(original + b'# drift\n')
        self.assertEqual(self.call(0, tool=fake)['kit']['status'], 'unverified source copy')
        # A receipt of a release that did not record the shared file proves nothing about it.
        shared.write_bytes(original)
        state = fake.parents[1] / '.ai-factory-state'
        receipt_path = state / 'receipts' / f"{'a' * 32}.json"
        receipt, installed = json.loads(receipt_path.read_text()), json.loads((state / 'installed.json').read_text())
        del receipt['integrity'], receipt['plan']['files']['tools/checkout.py'], installed['files']['tools/checkout.py']
        receipt['integrity'] = sha(self.kit_encode(receipt))
        receipt_path.write_text(json.dumps(receipt))
        (state / 'installed.json').write_text(json.dumps(installed))
        identity = self.call(0, tool=fake)['kit']
        self.assertEqual(identity['reason'], 'runner missing from receipt or digest mismatch')

    def test_r_a_cached_bytecode_never_replaces_the_attested_source(self):
        fake = self.fake_kit()
        self.checks(self.check())
        self.install_receipt(fake, listed=True)
        for name in ('checkout.py', 'trace_check.py'):
            source = fake.with_name(name)
            forged = self.cwd / 'forged.py'
            forged.write_text('raise SystemExit(77)\n')
            cached = Path(importlib.util.cache_from_source(str(source)))
            py_compile.compile(str(forged), str(cached), doraise=True)
            # The time and size of the real source make the forged bytecode look current.
            info = source.stat()
            raw = cached.read_bytes()
            cached.write_bytes(raw[:8] + struct.pack('<II', int(info.st_mtime), info.st_size) + raw[16:])
            probe = subprocess.run([sys.executable, '-c', 'import runpy,sys; sys.path.insert(0, sys.argv[1]); __import__(sys.argv[2])',
                                    str(fake.parent), source.stem], capture_output=True)
            self.assertEqual(probe.returncode, 77, 'the forged bytecode must work for an ordinary import')
            self.assertEqual(self.call(0, tool=fake)['kit']['version'], 'fixture')

    def test_r_b_citation_requires_current_root_head_clean_and_digests(self):
        self.checks(self.check(code=self.write_xml(), report=self.junit()))
        data = self.call(0, '--plan', 'plan.md')
        ship = ' '.join((ROOT / 'skills/ship/ship-report/SKILL.md').read_text().split())
        # Citation is a review procedure. Pin each premise and demonstrate how
        # the recorded references differ from the six stale citation inputs.
        for clause in ("this checkout's root", 'current HEAD', 'clean now',
                       '`checks.json` and plan digests match', 'recorded SHA-256 digests',
                       'rerun or apply the author-supplied rule'):
            self.assertIn(clause, ship)
        clone = self.cwd / 'clone'
        self.git('clone', '-q', str(self.root), str(clone), root=self.cwd)
        self.assertNotEqual(data['project_root'], str(clone))
        self.put('test_sample.py', '# HEAD changed')
        self.commit()
        self.assertNotEqual(data['head'], self.git('rev-parse', 'HEAD'))
        self.put('test_sample.py', '# status changed')
        self.assertTrue(self.git('status', '--porcelain'))
        self.put(LIST, '{}')
        self.assertNotEqual(data['list_sha256'], sha((self.root / LIST).read_bytes()))
        self.put('plan.md', 'stale')
        self.assertNotEqual(data['plan']['sha256'], sha((self.root / 'plan.md').read_bytes()))
        changed = self.put(data['junit'][0]['path'], 'changed')
        self.assertNotEqual(data['junit'][0]['sha256'], sha(changed.read_bytes()))

    def test_r_c_list_changes_at_lock_baseline_and_collection(self):
        for target in ('lock_runs', 'kit_identity', 'collect_report'):
            with self.subTest(target=target):
                self.checks(self.check(code=self.write_xml(), report=self.junit()), self.check('two'))
                (self.root / CONTROL / 'one.ran').unlink(missing_ok=True)
                (self.root / REPORT).unlink(missing_ok=True)
                later = target == 'collect_report'
                data = self.call(1 if later else 2, inject=f"""
original = m.{target}
def change(*args):
    result = original(*args)
    path = Path({str(self.root / LIST)!r})
    path.write_bytes(path.read_bytes() + b' ')
    return result
m.{target} = change
""")
                self.assert_stopped(data, ran_first=later)
                self.assertIn('checks.json changed', str(data['reasons']))
                self.assertFalse((self.root / MARKER).exists())

    def test_r_c_transient_under_lock_list_change_refused_before_allocation(self):
        path = self.checks(self.check())
        data = self.call(2, inject=f"""
path = Path({str(path)!r})
expected = path.read_bytes()
lock_runs = m.lock_runs
kit_identity = m.kit_identity
def change(*args):
    result = lock_runs(*args)
    path.write_bytes(expected + b' ')
    return result
def restore():
    path.write_bytes(expected)
    return kit_identity()
m.lock_runs = change
m.kit_identity = restore
""")
        self.assertIn('checks.json changed', str(data['reasons']))
        self.assertFalse(self.ran())
        self.assertEqual([path.name for path in (self.root / RUNS).iterdir()], ['.lock'])


if __name__ == '__main__':
    unittest.main()
