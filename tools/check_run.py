"""Run explicitly selected project checks and record their observed evidence."""
import argparse
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import secrets
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
import unicodedata

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
CONTROL = '.ai-factory'
LIST = 'checks.json'
RUNS = 'runs'
MARKER = '.inflight'
LOCK = '.lock'
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
LIST_LIMIT = TAIL_LIMIT = 64 * 1024
TERM_GRACE = 10
KILL_GRACE = 2
NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,39}')
RUN_ID = re.compile(r'[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}')


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


trace_check = load('_check_run_trace', 'trace_check.py')


class Refused(ValueError):
    pass


def strict_json(data):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise Refused(f'duplicate JSON key {key!r}')
            result[key] = value
        return result

    def invalid(value):
        raise Refused(f'invalid JSON constant {value}')

    return json.loads(data.decode('utf-8'), object_pairs_hook=unique, parse_constant=invalid)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, indent=2, sort_keys=True) + '\n').encode('utf-8')


def now():
    return datetime.now(timezone.utc).isoformat()


def kit_identity():
    try:
        kit = load('_check_run_kit', 'kit.py')
        previous = sys.modules.get('kit')
        sys.modules['kit'] = kit
        try:
            connection = load('_check_run_connection', 'connect-project.py')
        finally:
            if previous is None:
                del sys.modules['kit']
            else:
                sys.modules['kit'] = previous
        identity = connection.kit_identity(HERE.parent)
        receipt = kit.read_tx(Path(identity['install_receipt']))
        entry = receipt['plan']['files'].get('tools/check_run.py')
        if not entry or entry['sha256'] != digest(Path(__file__).read_bytes()):
            raise Refused('runner missing from receipt or digest mismatch')
        return identity
    except (OSError, ValueError, ImportError, KeyError, TypeError, AttributeError, RuntimeError) as error:
        return {'status': 'unverified source copy', 'reason': str(error)}


def close_control_fd(fd):
    # Directory and lock handles carry no pending file writes.
    with suppress(OSError):
        os.close(fd)


def open_dir(stack, parent, name):
    fd = os.open(name, DIR, dir_fd=parent)
    stack.callback(close_control_fd, fd)
    return fd


def read_at(parent, name, limit, kind, owner_only=False):
    fd = os.open(name, READ, dir_fd=parent)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise Refused(f'{kind} must be a regular file')
        if owner_only and (info.st_uid != os.getuid() or info.st_mode & 0o022):
            raise Refused(f'{kind} must be owned by the current user and not group/other writable')
        if info.st_size > limit:
            raise Refused(f'{kind} exceeds {limit} bytes')
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise Refused(f'{kind} exceeds {limit} bytes')
        return data


def read_list(control):
    return read_at(control, LIST, LIST_LIMIT, LIST, owner_only=True)


def argv_string(value):
    if not isinstance(value, str):
        return False
    # JSON escape sequences can introduce controls or unpaired surrogates.
    return all(unicodedata.category(char) not in ('Cc', 'Cs') for char in value)


def parse_list(raw, names):
    try:
        spec = strict_json(raw)
        if (not isinstance(spec, dict) or set(spec) != {'schema', 'checks'}
                or type(spec['schema']) is not int or spec['schema'] != 1
                or not isinstance(spec['checks'], list) or not 1 <= len(spec['checks']) <= 32):
            raise Refused('expected schema 1 and 1–32 checks')
        checks = {}
        destinations = set()
        for check in spec['checks']:
            if (not isinstance(check, dict) or not {'name', 'argv'} <= check.keys()
                    or check.keys() - {'name', 'argv', 'junit'}):
                raise Refused('invalid check fields')
            name, argv = check['name'], check['argv']
            if not isinstance(name, str) or not NAME.fullmatch(name) or name in checks:
                raise Refused('invalid or duplicate check name')
            if (not isinstance(argv, list) or not argv or not argv[0]
                    or not all(argv_string(arg) for arg in argv)):
                raise Refused(f'{name}: invalid argv')
            if 'junit' in check:
                report = check['junit']
                if (not isinstance(report, dict) or set(report) != {'path', 'mode', 'base'}
                        or report['mode'] not in ('file', 'labels')
                        or not all(isinstance(report[key], str) for key in ('path', 'base'))):
                    raise Refused(f'{name}: invalid JUnit declaration')
                # JSON escape syntax can encode surrogates that alias filesystem bytes.
                report['path'].encode('utf-8')
                report['base'].encode('utf-8')
                path = '/'.join(trace_check.raw_parts(report['path']))
                if report['base'] != '.':
                    trace_check.raw_parts(report['base'])
                # Check that the OS can represent the declared names.
                os.fsencode(report['path'])
                os.fsencode(report['base'])
                destination = unicodedata.normalize('NFC', unicodedata.normalize('NFC', path).casefold())
                if destination in destinations:
                    raise Refused(f'{name}: shared JUnit destination')
                destinations.add(destination)
            checks[name] = check
        if set(names) - checks.keys():
            raise Refused(f'unknown check: {", ".join(sorted(set(names) - checks.keys()))}')
        return [check for name, check in checks.items() if not names or name in names]
    except (ValueError, RecursionError) as error:
        raise Refused(f'invalid {LIST}: {error}') from error


class Checkout:
    def __init__(self, project, *, reject_replacements=False):
        if not Path(project).is_absolute():
            raise Refused('--project must be absolute')
        self.root = Path(project).resolve(strict=True)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        git = shutil.which('git', path=self.env.get('PATH'))
        if git is None:
            raise Refused('git executable unavailable')
        self.executable = str(Path(git).resolve(strict=True))
        self.git_env = dict(self.env, GIT_CONFIG_NOSYSTEM='1', GIT_OPTIONAL_LOCKS='0',
                            GIT_NO_LAZY_FETCH='1')
        if reject_replacements:
            self.git_env.update(GIT_NO_REPLACE_OBJECTS='1', GIT_ALLOW_PROTOCOL='')
        self.verify_root()

    def git(self, *args, allowed=(0,), directory=None):
        command = [self.executable, '--no-optional-locks', '-c', 'core.fsmonitor=false', *args]
        options = {}
        if directory is not None:
            # Change directory in the child without reopening the boundary by pathname.
            command = [sys.executable, '-I', '-B', '-c',
                       'import os, sys; fd = int(sys.argv[1]); os.fchdir(fd); os.close(fd); '
                       'os.execv(sys.argv[2], sys.argv[2:])',
                       str(directory), *command]
            options.update(pass_fds=(directory,), timeout=5)
        try:
            result = subprocess.run(command, cwd=self.root if directory is None else None,
                                    env=self.git_env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
        except (OSError, subprocess.SubprocessError) as error:
            raise Refused(f'git {args[0]} could not complete') from error
        if result.returncode not in allowed:
            raise Refused(f'git {args[0]} failed (exit {result.returncode})')
        if result.stderr:
            raise Refused(f'git {args[0]} emitted stderr')
        return result

    def git_directory(self, directory):
        path = self.git('rev-parse', '--absolute-git-dir', directory=directory).stdout.removesuffix(b'\n')
        if not os.path.isabs(path):
            raise Refused('Git directory probe did not return an absolute path')
        return path

    def verify_root(self):
        top = os.fsdecode(self.git('rev-parse', '--show-toplevel').stdout.removesuffix(b'\n'))
        if top != str(self.root):
            raise Refused('--project is not the git top level')
        return top

    def is_ignored(self, path):
        return self.git('check-ignore', '-q', '--', path, allowed=(0, 1)).returncode == 0

    def require_ignored_outputs(self, paths):
        for path in paths:
            if not self.is_ignored(path):
                raise Refused(f'runner output is tracked or not ignored: {path}')

    def ignore_state(self):
        ignored = {
            path: self.is_ignored(path)
            for path in (CONTROL, CONTROL + '/', f'{CONTROL}/{LIST}', f'{CONTROL}/{RUNS}/x')
        }
        tracked = self.git('ls-files', '-z', '--', f':(icase){CONTROL}').stdout
        return {'ignored': ignored, 'tracked_hex': tracked.hex()}

    def snapshot(self, expected_list=None, control=None):
        snapshot = {}
        reasons = []
        identity_errors = []

        def probe(key, get, errors):
            try:
                snapshot[key] = get()
            except (OSError, ValueError) as error:
                snapshot[key] = None
                errors.append(f'{key} probe failed: {error}')

        probe('root', self.verify_root, identity_errors)
        probe('head', lambda: self.git('rev-parse', '--verify', 'HEAD^{commit}').stdout
              .strip().decode('ascii'), identity_errors)
        probe('status_hex', lambda: self.git('status', '--porcelain=v1', '-z',
              '--untracked-files=all', '--ignore-submodules=none').stdout.hex(), reasons)
        probe('index', self.index_state, reasons)
        if control is not None:
            probe('ignore', self.ignore_state, reasons)
            probe('list_sha256', lambda: digest(read_list(control)), identity_errors)
            if snapshot['list_sha256'] is not None and snapshot['list_sha256'] != expected_list:
                identity_errors.append(f'{LIST} changed')
        if snapshot['status_hex']:
            reasons.append('dirty tree')
        index = snapshot['index']
        if index and index['hidden']:
            reasons.append('hidden index flag')
        if index and index['gitlinks']:
            reasons.append('unsupported layout: gitlinks')
        ignore = snapshot.get('ignore')
        if ignore and not valid_ignore(ignore):
            identity_errors.append(f'{CONTROL}/ is tracked or not ignored')
        snapshot['clean'] = not (reasons or identity_errors)
        snapshot['reasons'] = identity_errors + reasons
        return snapshot, bool(identity_errors)

    def index_state(self):
        raw = self.git('ls-files', '-v', '--stage', '-z').stdout
        if raw and not raw.endswith(b'\0'):
            raise Refused('incomplete index records')
        tags = bytearray()
        hidden = gitlinks = False
        for line in raw.split(b'\0')[:-1]:
            header, separator, _path = line.partition(b'\t')
            fields = header.split(b' ')
            if (not separator or len(fields) != 4 or len(fields[0]) != 1
                    or fields[0] not in b'HSMRCKThsmrckt'
                    or not re.fullmatch(rb'[0-7]{6}', fields[1])):
                raise Refused('invalid index record')
            tag, mode, _object, _stage = fields
            tags.extend(tag)
            hidden |= tag == b'S' or tag.islower()
            gitlinks |= mode == b'160000'
        return {'tags': tags.decode('ascii'), 'hidden': hidden, 'gitlinks': gitlinks}


def valid_ignore(state):
    return all(state['ignored'].values()) and not state['tracked_hex']


def precheck_report(root, report):
    if report is None:
        return False
    path = root
    parts = trace_check.raw_parts(report['path'])
    try:
        for i, part in enumerate(parts):
            path = path / part
            info = path.lstat()
            if i < len(parts) - 1 and stat.S_ISDIR(info.st_mode):
                continue
            if i == len(parts) - 1 and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                return True
            raise Refused('expected real parent directories and a single-link regular destination')
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as error:
        raise Refused(f'unsafe JUnit destination {report["path"]!r}: {error}') from error
    return False


def collect_report(root_fd, junit, run_path, name, report, existed, quiescent):
    if existed:
        return {'reason': 'present before this check, no credit'}
    if not quiescent:
        return {'reason': 'check group did not exit normally, no credit'}
    try:
        parts = trace_check.raw_parts(report['path'])
        with ExitStack() as stack:
            parent = root_fd
            for part in parts[:-1]:
                parent = open_dir(stack, parent, part)
            data = read_at(parent, parts[-1], trace_check.MAX_REPORT, 'JUnit report')
        filename = f'{name}.xml'
        write_new(junit, filename, data)
        return dict(path=f'{run_path}/junit/{filename}', mode=report['mode'],
                    base=report['base'], sha256=digest(data))
    except (OSError, ValueError) as error:
        return {'reason': f'JUnit collection refused: {error}'}


def write_new(directory, name, data):
    with os.fdopen(os.open(name, NEW, 0o600, dir_fd=directory), 'wb') as stream:
        stream.write(data)


def same_object(first, second):
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def same_entry(parent, name, fd):
    return same_object(os.stat(name, dir_fd=parent, follow_symlinks=False), os.fstat(fd))


def boundary_intact(entries):
    try:
        return all(same_entry(parent, name, fd) for parent, name, fd in entries)
    except OSError:
        return False


def require_run_git_directory(checkout, project_git, *directories):
    for directory in directories:
        try:
            os.stat('.git', dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise Refused('nested Git marker in check run boundary')
        if checkout.git_directory(directory) != project_git:
            raise Refused('nested Git directory in check run boundary')


def list_guard(control, expected):
    try:
        actual = digest(read_list(control))
    except (OSError, ValueError) as error:
        raise Refused(f'{LIST} read failed: {error}') from error
    if actual != expected:
        raise Refused(f'{LIST} changed')


def lock_runs(stack, runs):
    lock = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                   0o600, dir_fd=runs)
    stack.callback(close_control_fd, lock)
    info = os.fstat(lock)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise Refused('lock must be a regular file owned by the current user')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        raise Refused('another check run holds the lock') from error
    if not same_entry(runs, LOCK, lock):
        raise Refused('lock path changed')
    return lock


def marker_data(runs):
    # lstat detects even an unreadable or dangling marker.
    try:
        info = os.stat(MARKER, dir_fd=runs, follow_symlinks=False)
    except FileNotFoundError:
        return None, None
    try:
        raw = read_at(runs, MARKER, 2048, 'in-flight marker', owner_only=True)
        marker = strict_json(raw)
        if not isinstance(marker, dict):
            raise Refused('in-flight marker must be an object')
    except (OSError, ValueError, RecursionError):
        marker = {}
    return info, marker


def refuse_inflight(runs):
    _, marker = marker_data(runs)
    if marker is not None:
        run_id = marker.get('run_id')
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            run_id = 'unknown'
        raise Refused(f'unresolved check from run {run_id}')


def probe_group(pgid):
    try:
        os.killpg(pgid, 0)
    except OSError as error:
        return 'gone' if error.errno == errno.ESRCH else 'uncertain'
    except OverflowError:
        return 'uncertain'
    return 'present'


def resolve_inflight(runs):
    info, marker = marker_data(runs)
    if marker is None:
        return {'exit': 0, 'message': 'no in-flight marker'}
    run_id, name, pgid = (marker.get(key) for key in ('run_id', 'check', 'pgid'))
    if (set(marker) in ({'run_id', 'check', 'pgid'}, {'run_id', 'check', 'pgid', 'runner_pid'})
            and isinstance(run_id, str) and RUN_ID.fullmatch(run_id)
            and isinstance(name, str) and NAME.fullmatch(name)
            and type(pgid) is int and 0 < pgid <= 2**31 - 1
            and ('runner_pid' not in marker or
                 type(marker['runner_pid']) is int and 0 < marker['runner_pid'] <= 2**31 - 1)
            and probe_group(pgid) == 'gone'
            and same_object(info, os.stat(MARKER, dir_fd=runs, follow_symlinks=False))):
        os.unlink(MARKER, dir_fd=runs)
        return {'exit': 0, 'message': f'resolved in-flight check from run {run_id}'}
    raise Refused('unresolved check: confirm no writer survives and delete the marker by hand')


def signal_group(pgid, sig):
    try:
        os.killpg(pgid, sig)
    except OSError:
        # Only the subsequent probe can establish whether the group is gone.
        pass


@contextmanager
def interruption():
    received = {'signal': None}

    def note(signum, _frame):
        received['signal'] = signum

    with ExitStack() as stack:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(sig, note)
            stack.callback(signal.signal, sig, previous)
        yield received


class OutputTail:
    """Drain bounded chunks while separately checking the leader and the deadline."""
    def __init__(self, pipe, selector):
        self.pipe = pipe
        self.selector = selector
        self.data = bytearray()
        os.set_blocking(pipe.fileno(), False)
        selector.register(pipe, selectors.EVENT_READ)

    def drain(self, delay):
        if not self.selector.get_map():
            time.sleep(delay)
            return
        if not self.selector.select(delay):
            return
        try:
            data = os.read(self.pipe.fileno(), TAIL_LIMIT)
        except BlockingIOError:
            return
        if not data:
            self.selector.unregister(self.pipe)
            return
        self.data.extend(data)
        del self.data[:-TAIL_LIMIT]


def cleanup_group(process, group, output):
    for sig, grace in ((signal.SIGTERM, TERM_GRACE), (signal.SIGKILL, KILL_GRACE)):
        if group == 'gone':
            break
        signal_group(process.pid, sig)
        until = time.monotonic() + grace
        while group != 'gone' and time.monotonic() < until:
            output.drain(min(0.05, max(0, until - time.monotonic())))
            process.poll()
            group = probe_group(process.pid)
    return group


def monitor(process, timeout, received):
    with process.stdout, selectors.DefaultSelector() as selector:
        output = OutputTail(process.stdout, selector)
        deadline = time.monotonic() + timeout
        while process.poll() is None and not received['signal'] and time.monotonic() < deadline:
            output.drain(min(0.05, max(0, deadline - time.monotonic())))
        signum = received['signal']
        timed_out = process.returncode is None and not signum
        group = probe_group(process.pid)
        reasons = []
        if signum:
            reasons.append('interrupted')
        if timed_out:
            reasons.append('timeout')
        if group == 'present' and not (timed_out or signum):
            reasons.append('background process outlived the check')
        if group == 'uncertain':
            reasons.append('process group probe uncertain')
        if reasons:
            group = cleanup_group(process, group, output)
        if group != 'gone':
            reasons.append('process group not confirmed gone')
        process.poll()
        # The pipe may still be open outside the group. Drain available data only.
        for _ in range(16):
            output.drain(0)
            if not selector.get_map():
                break
        return group, timed_out, reasons, output.data


def execute(checkout, runs, run_id, check, timeout, received):
    name = check['name']
    marker = {'run_id': run_id, 'check': name, 'runner_pid': os.getpid()}
    env = dict(checkout.env, AI_FACTORY_CHECK_RUN=run_id, AI_FACTORY_CHECK_NAME=name,
               AI_FACTORY_CHECK_OUT=str(checkout.root / CONTROL / RUNS / run_id / 'checks' / name))
    fd = os.open(MARKER, NEW, 0o600, dir_fd=runs)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(encode(marker))
        stream.flush()
        result = {'start': now(), 'exit_code': None, 'signal': None, 'timeout': False,
                  'spawn_error': None, 'group': None}
        start = time.monotonic()
        tail = b''
        process = None
        reasons = []
        try:
            cancelled = bool(received['signal'])
            if not cancelled:
                process = subprocess.Popen(check['argv'], cwd=checkout.root, env=env,
                                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, start_new_session=True)
        except (OSError, ValueError) as error:
            result['spawn_error'] = str(error)
            reasons.append('spawn error')
        if process is not None:
            # If the runner dies during this update, an invalid or incomplete marker stays.
            marker['pgid'] = process.pid
            try:
                stream.seek(0)
                stream.write(encode(marker))
                stream.flush()
                stream.truncate()
            except OSError as error:
                reasons.append(f'could not record process group: {error}')
            try:
                group, timed_out, issues, tail = monitor(process, timeout, received)
                result.update(group=group, timeout=timed_out)
                reasons.extend(issues)
            except (OSError, ValueError) as error:
                # Preserve the retry barrier when monitoring cannot confirm cleanup.
                signal_group(process.pid, signal.SIGKILL)
                try:
                    process.wait(timeout=KILL_GRACE)
                except subprocess.TimeoutExpired:
                    pass
                reasons.append(f'process monitoring failed: {error}')
            code = process.returncode
            if code is not None:
                result['exit_code' if code >= 0 else 'signal'] = abs(code)

        if cancelled:
            reasons.append('interrupted')
        if cancelled or result['spawn_error'] is not None or result['group'] == 'gone':
            try:
                if not same_entry(runs, MARKER, fd):
                    raise Refused('in-flight marker changed during the check')
                os.unlink(MARKER, dir_fd=runs)
            except (OSError, ValueError) as error:
                reasons.append(f'in-flight marker cleanup failed: {error}')
        status = 'failed'
        if cancelled:
            status = 'not run'
        elif result['exit_code'] == 0 and not reasons:
            status = 'passed'
        result.update(end=now(), duration_seconds=time.monotonic() - start, reasons=reasons, status=status)
    return result, tail


def publish(run, record, received, checkout, output_paths):
    temp = f'.run-{secrets.token_hex(8)}.tmp'
    if output_paths is not None:
        path = record['run_directory']
        paths = [*output_paths, f'{path}/{temp}', f'{path}/run.json']
        checkout.require_ignored_outputs(paths[-2:])
    write_new(run, temp, encode(record))
    try:
        if output_paths is not None:
            checkout.require_ignored_outputs(paths)
        # A record already marked interrupted can still be published.
        if received['signal'] and 'interrupted' not in record['reasons']:
            return False
        os.link(temp, 'run.json', src_dir_fd=run, dst_dir_fd=run, follow_symlinks=False)
    finally:
        try:
            os.unlink(temp, dir_fd=run)
        except OSError:
            # A warning must not leave buffered output for shutdown.
            with suppress(OSError):
                os.write(2, b'run record temp cleanup failed\n')
    return True


def apply_trace(root, plan, record):
    specs = {mode: [(item['base'], item['path']) for item in record['junit']
                    if item['mode'] == mode] for mode in ('file', 'labels')}
    trace = trace_check.run(argparse.Namespace(root=str(root), stage='ship', plan=plan['path'],
                                               junit=specs['file'], junit_labels=specs['labels']))
    record['trace'] = trace
    try:
        after = digest(trace_check.read_input(root, plan['path'],
                      trace_check.guards.parser.MAX_MARKDOWN, 'plan'))
    except trace_check.InvalidInput:
        after = None

    def tuples(items):
        return sorted((item['path'], item['mode'], item['base'], item['sha256']) for item in items)

    matched = (after == plan['sha256'] == trace['plan']['sha256']
               and tuples(record['junit']) == tuples(trace['reports']))
    record['trace_digests_match'] = matched
    if not matched:
        record['reasons'].append('C4 plan digest or JUnit tuple mismatch')
    if trace['exit']:
        record['reasons'].append(f'C4 returned exit {trace["exit"]}')
    if (matched and trace['exit'] == 0 and trace['counts']['evidence_passed']
            and all(item['status'] == 'passed' for item in record['checks'])):
        record['kit_evidence'] = (f'kit run on HEAD {record["head"]}, clean tree, '
                                  f'{LIST} {record["list_sha256"]}, complete report set')
    return matched and trace['exit'] == 0


def run_batch(args, checkout, project_git, root_fd, control, runs, run, junit, checks, entries, record, received):
    expected = record['list_sha256']
    baseline, identity_failed = checkout.snapshot(expected, control)
    record.update(head=baseline['head'], baseline=baseline, usable=baseline['clean'])
    record['reasons'].extend(baseline['reasons'])
    previous = baseline
    stop = ('baseline identity probe failed' if identity_failed else None)
    bad_ignore = baseline['ignore'] is not None and not valid_ignore(baseline['ignore'])
    exit_code = 2 if bad_ignore or baseline['list_sha256'] != expected else 0
    run_path = record['run_directory']
    output_paths = [f'{CONTROL}/{RUNS}/{LOCK}', f'{CONTROL}/{RUNS}/{MARKER}',
                    run_path, f'{run_path}/junit', f'{run_path}/checks']

    for check in record['selection']:
        item = {'name': check['name'], 'status': 'not run'}
        record['checks'].append(item)
        if stop:
            item['reason'] = stop
            continue
        if received['signal']:
            stop = 'interrupted'
            record['usable'] = False
            record['reasons'].append(stop)
            item['reason'] = stop
            continue

        report = check.get('junit')
        try:
            if not boundary_intact(entries):
                raise Refused('write boundary lost before launch')
            checkout.require_ignored_outputs(output_paths)
            existed = precheck_report(checkout.root, report)
            list_guard(control, expected)
            check_path = f'{run_path}/checks/{check["name"]}'
            checkout.require_ignored_outputs([check_path])
            require_run_git_directory(checkout, project_git, control, runs)
            os.mkdir(check['name'], 0o700, dir_fd=checks)
            output_paths.append(check_path)
            result, tail = execute(checkout, runs, record['run_id'], check, args.timeout, received)
        except (OSError, ValueError) as error:
            stop = str(error)
            record['usable'] = False
            record['reasons'].append(stop)
            item['reason'] = stop
            if len(record['checks']) == 1:
                exit_code = 2
            continue

        if result['status'] == 'not run':
            stop = item['reason'] = 'interrupted'
            record['usable'] = False
            record['reasons'].extend(result['reasons'])
            continue
        item.update(result)
        issues = list(result['reasons'])
        intact = boundary_intact(entries)
        if not intact:
            issues.append('write boundary lost')
        current, _identity_failed = checkout.snapshot(expected, control)
        item['snapshot'] = current
        if current != previous:
            changed = [key for key in ('root', 'head', 'status_hex', 'index', 'ignore', 'list_sha256')
                       if current[key] != previous[key]]
            fields = ', '.join(changed) or 'probe results'
            issues.append(f'checkout snapshot changed ({fields})')
        previous = current
        issues.extend(current['reasons'])

        if item['status'] == 'failed' and tail:
            name = f'{check["name"]}.log'
            try:
                write_new(run, name, tail)
                item['log'] = f'{run_path}/{name}'
                output_paths.append(item['log'])
            except OSError as error:
                issues.append(f'output tail publication failed: {error}')
        if report:
            item['junit'] = collect_report(root_fd, junit, run_path, check['name'], report,
                                           existed, result['group'] == 'gone' and not result['reasons'])
            if 'sha256' in item['junit']:
                record['junit'].append(item['junit'])
                output_paths.append(item['junit']['path'])
        if intact:
            try:
                checkout.require_ignored_outputs(output_paths)
            except (OSError, ValueError) as error:
                issues.append(str(error))
        if received['signal'] and 'interrupted' not in issues:
            issues.append('interrupted')
        if issues:
            record['usable'] = False
            record['reasons'].extend(issue for issue in issues if issue not in record['reasons'])
            stop = issues[0]
        if not baseline['clean']:
            stop = 'dirty start: porcelain cannot show a rewrite of an already-modified file'

    declared = sum('junit' in check for check in record['selection'])
    record['complete_reports'] = len(record['junit']) == declared
    if not record['complete_reports']:
        record['reasons'].append('incomplete report set')
    trace_ok = True
    if record['usable'] and record['complete_reports'] and record['plan']:
        trace_ok = apply_trace(checkout.root, record['plan'], record)
    if received['signal']:
        record['usable'] = False
        record.pop('kit_evidence', None)
        if 'interrupted' not in record['reasons']:
            record['reasons'].append('interrupted')
    succeeded = (record['usable'] and record['complete_reports'] and trace_ok
                 and all(item['status'] == 'passed' for item in record['checks']))
    record['exit'] = exit_code or int(not succeeded)
    if bad_ignore:
        return record
    # A moved boundary can hold diagnostics, but its former paths cannot verify those files.
    if not record['usable'] and not boundary_intact(entries):
        output_paths = None
    try:
        published = publish(run, record, received, checkout, output_paths)
    except (OSError, ValueError) as error:
        published = False
        record['reasons'].append(f'publication failed: {error}')
    else:
        if not published:
            record['reasons'].extend(('interrupted', 'run record publication withheld'))
    if not published:
        record.update(usable=False, exit=exit_code or 1)
        record.pop('kit_evidence', None)
        if boundary_intact(entries) and marker_data(runs)[1] is None:
            # An unpublished batch can discard empty handoff scaffolding.
            # Never discard a check's files, even when the batch record fails.
            for name in os.listdir(checks):
                try:
                    os.rmdir(name, dir_fd=checks)
                except OSError:
                    pass
            try:
                os.rmdir('checks', dir_fd=run)
            except OSError:
                pass
    return record


def run(args):
    checkout = Checkout(args.project)
    root = checkout.root
    with ExitStack() as stack:
        root_fd = open_dir(stack, None, root.anchor)
        entries = [(None, root.anchor, root_fd)]
        for component in root.parts[1:]:
            parent = root_fd
            root_fd = open_dir(stack, parent, component)
            entries.append((parent, component, root_fd))
        project_git = checkout.git_directory(root_fd)
        control = open_dir(stack, root_fd, CONTROL)
        entries.append((root_fd, CONTROL, control))
        require_run_git_directory(checkout, project_git, control)
        if not valid_ignore(checkout.ignore_state()):
            raise Refused(f'{CONTROL}/ must be ignored and have no tracked files')

        try:
            runs = open_dir(stack, control, RUNS)
        except FileNotFoundError:
            runs = None
        else:
            require_run_git_directory(checkout, project_git, runs)
        if not args.resolve_inflight:
            record = select_checks(args, root, control, runs)
            if args.dry_run:
                return dict(record, exit=3, dry_run=True)

        if runs is None:
            try:
                os.mkdir(RUNS, 0o700, dir_fd=control)
            except FileExistsError:
                pass
            runs = open_dir(stack, control, RUNS)
        require_run_git_directory(checkout, project_git, control, runs)
        lock = lock_runs(stack, runs)
        entries.extend(((control, RUNS, runs), (runs, LOCK, lock)))
        if not boundary_intact(entries):
            raise Refused('write boundary lost after locking')
        require_run_git_directory(checkout, project_git, control, runs)
        if args.resolve_inflight:
            return resolve_inflight(runs)
        list_guard(control, record['list_sha256'])
        refuse_inflight(runs)
        run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ-') + secrets.token_hex(8)
        os.mkdir(run_id, 0o700, dir_fd=runs)
        run_fd = open_dir(stack, runs, run_id)
        os.mkdir('junit', 0o700, dir_fd=run_fd)
        junit = open_dir(stack, run_fd, 'junit')
        os.mkdir('checks', 0o700, dir_fd=run_fd)
        checks = open_dir(stack, run_fd, 'checks')
        entries.extend(((runs, run_id, run_fd), (run_fd, 'junit', junit), (run_fd, 'checks', checks)))
        record.update(run_id=run_id, run_directory=f'{CONTROL}/{RUNS}/{run_id}',
                      kit=kit_identity(), checks=[], junit=[], reasons=[],
                      trace=None, trace_digests_match=None)
        with interruption() as received:
            return run_batch(args, checkout, project_git, root_fd, control, runs, run_fd, junit, checks,
                             entries, record, received)


def select_checks(args, root, control, runs):
    if runs is not None:
        refuse_inflight(runs)
    raw = read_list(control)
    selection = parse_list(raw, args.check)
    plan = None
    if args.plan is not None:
        if sum('junit' in check for check in selection) > 16:
            raise Refused('at most 16 selected JUnit reports with --plan')
        plan = {'path': args.plan, 'sha256': digest(trace_check.read_input(
            root, args.plan, trace_check.guards.parser.MAX_MARKDOWN, 'plan'))}
    for check in selection:
        precheck_report(root, check.get('junit'))
    return {'project_root': str(root), 'list_sha256': digest(raw), 'selection': selection,
            'plan': plan, 'usable': False}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused(message)

    def print_help(self, file=None):
        if file is None:
            if not write_stdout(self.format_help()):
                self.exit(2)
        else:
            super().print_help(file)


def positive_timeout(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('timeout must be positive and finite')
    return number


def write_stdout(text):
    try:
        stream = sys.stdout
        if stream is None:
            raise OSError('stdout unavailable')
        if stream is not sys.__stdout__:
            stream.write(text)
            stream.flush()
            return True
        if not os.get_blocking(1):
            raise OSError('stdout must be blocking')
        # Bypass text buffering so each write reports how many bytes reached fd 1.
        pending = memoryview(text.encode(stream.encoding, stream.errors))
        while pending:
            written = os.write(1, pending)
            if not written:
                raise OSError('stdout write made no progress')
            pending = pending[written:]
    except (OSError, UnicodeError):
        return False
    return True


def record_text(record):
    lines = []
    if 'message' in record:
        lines.append(record['message'])
    if record.get('dry_run'):
        for check in record['selection']:
            lines.append(f'{check["name"]} {json.dumps(check["argv"])}')
    if 'run_directory' in record:
        lines.append(f'{record["run_directory"]} (usable={str(record["usable"]).lower()})')
        for item in record['checks']:
            lines.append(f'{item["name"]}: {item["status"]}')
        if record.get('kit_evidence'):
            lines.append(record['kit_evidence'])
    lines.extend(record.get('reasons', []))
    return ''.join(f'{line}\n' for line in lines)


def main(argv=None):
    parser = Parser(description=__doc__, epilog=(
        'Preview with --project /absolute/root --dry-run. To exclude local runner files, '
        'add /.ai-factory/ to .git/info/exclude (locate it with '
        'git rev-parse --git-path info/exclude in a linked worktree). '
        'JUnit destinations must be unique after Unicode normalization and case folding '
        'of their root-relative paths.'))
    parser.add_argument('--project', required=True)
    parser.add_argument('--check', action='append', default=[])
    parser.add_argument('--plan')
    parser.add_argument('--timeout', type=positive_timeout)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--resolve-inflight', action='store_true')
    tokens = sys.argv[1:] if argv is None else argv
    try:
        args = parser.parse_args(tokens)
        if args.resolve_inflight and (args.check or args.plan is not None or args.timeout is not None
                                      or args.dry_run or args.json):
            raise Refused('--resolve-inflight is a separate call with --project only')
        if args.timeout is None:
            args.timeout = 1800
        record = run(args)
    except (OSError, ValueError, RuntimeError) as error:
        record = {'exit': 2, 'usable': False, 'reasons': [str(error)]}
    output = encode(record).decode('utf-8') if '--json' in tokens else record_text(record)
    delivered = write_stdout(output)
    return record['exit'] if delivered else record['exit'] or 2


if __name__ == '__main__':
    raise SystemExit(main())
