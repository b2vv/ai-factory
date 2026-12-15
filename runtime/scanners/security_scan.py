#!/usr/bin/env python3
"""Coordinate private commit-based security checks and approved scanner inputs."""
import argparse
from contextlib import ExitStack, contextmanager, suppress
import ctypes
import datetime as dt
import errno
import fcntl
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
KIT = HERE.parent.parent
sys.path.insert(0, str(HERE))
import scanner as s

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
RUN = re.compile(r'[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}')
OID = re.compile(rb'(?:[0-9a-f]{40}|[0-9a-f]{64})')
CHECK = re.compile(r'[a-z0-9][a-z0-9-]{0,39}')
INTENT = re.compile(r'factory-(?:scan-[a-f0-9]{32}-(?:semgrep|trivy|helper-[1-9][0-9]*)|db-[a-f0-9]{32})')
CHANNEL = ('AI_FACTORY_CHECK_OUT', 'AI_FACTORY_CHECK_RUN', 'AI_FACTORY_CHECK_NAME')
REPORTS = ('semgrep.json', 'trivy.json')


def git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    return dict(env, GIT_NO_REPLACE_OBJECTS='1', GIT_NO_LAZY_FETCH='1',
                GIT_OPTIONAL_LOCKS='0', GIT_CONFIG_NOSYSTEM='1', GIT_ALLOW_PROTOCOL='')


def encode(value):
    raw = (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()
    s.need(len(raw) <= s.MAX_FILE, 'scanner metadata exceeds JSON bound')
    return raw


def diagnostic(line):
    # Optional status messages must leave no buffered output for shutdown.
    with suppress(OSError):
        os.write(2, line)


def write_stdout(text):
    stream = sys.stdout
    if stream is None:
        raise OSError('stdout unavailable')
    if stream is not sys.__stdout__:
        stream.write(text)
        stream.flush()
        return
    if not os.get_blocking(1):
        raise OSError('stdout must be blocking')
    # Bypass text buffering so each write reports how many bytes reached fd 1.
    pending = memoryview(text.encode(stream.encoding, stream.errors))
    while pending:
        written = os.write(1, pending)
        if not written:
            raise OSError('stdout write made no progress')
        pending = pending[written:]


def read_at(parent, name, limit=s.MAX_FILE, *, private=True):
    with os.fdopen(os.open(name, READ, dir_fd=parent), 'rb') as incoming:
        return read_file(incoming, os.fstat(incoming.fileno()), limit, private)


def read_file(incoming, info, limit, private):
    s.need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'regular single-link file required')
    if private:
        s.need(info.st_uid == os.getuid() and not info.st_mode & 0o022, 'unsafe file ownership/mode')
    s.need(info.st_size <= limit, 'file exceeds size bound')
    data = incoming.read(limit + 1)
    s.need(len(data) <= limit, 'file exceeds size bound')
    return data


def optional_at(parent, name):
    try:
        return read_at(parent, name)
    except FileNotFoundError:
        return None


def require_held_lock(parent, name):
    with os.fdopen(os.open(name, READ, dir_fd=parent), 'rb') as stream:
        fd = stream.fileno()
        info = os.fstat(fd)
        s.need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
               and not info.st_mode & 0o022 and same_entry(parent, name, fd), 'unsafe lock')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        raise s.Blocked('writer lock is not held')


def write_at(parent, name, data, mode=0o600):
    write_file(os.open(name, NEW, mode, dir_fd=parent), data, mode)


def write_file(fd, data, mode):
    with os.fdopen(fd, 'wb') as stream:
        os.fchmod(fd, mode)
        stream.write(data)
        stream.flush()
        os.fsync(fd)


def same_entry(parent, name, fd):
    entry = os.stat(name, dir_fd=parent, follow_symlinks=False)
    opened = os.fstat(fd)
    return (entry.st_dev, entry.st_ino) == (opened.st_dev, opened.st_ino)


def owned(fd, *, private=False):
    info = os.fstat(fd)
    s.need(info.st_uid == os.getuid() and not info.st_mode & (0o077 if private else 0o022),
           'directory ownership/mode refused')


def open_dir(stack, parent, name):
    fd = os.open(name, DIR, dir_fd=parent)
    stack.callback(s.close_control_fd, fd)
    return fd


def open_private_dir(stack, parent, name):
    try:
        return open_dir(stack, parent, name)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise s.Blocked('private boundary must be a real directory') from error
        raise


def plain_path(value):
    path = s.canonical(value, exists=False)
    s.need(str(path) == str(value) and not any(c in str(path) for c in '\t|"\\'),
           'unsafe host path')
    return path


def reject_private_markers(fd):
    for name, reason in (('.git', 'Git checkout'), ('.ai-factory-state', 'managed kit')):
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise s.Blocked(f'private destination overlaps a {reason}')


def reject_git_destination(path):
    try:
        git = subprocess.run(['git', '-c', 'core.fsmonitor=false', 'rev-parse', '--absolute-git-dir'],
                             cwd=path, env=dict(git_env(), LC_ALL='C'), capture_output=True,
                             stdin=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        raise s.Blocked('private destination Git probe failed') from error
    s.need(git.returncode == 128 and not git.stdout and
           git.stderr == b'fatal: not a git repository (or any of the parent directories): .git\n',
           'private destination is Git-backed or Git probe failed')


class Private:
    """Guard G. Hold the verified home and actual child directory identities."""

    def __init__(self, stack, path):
        self.stack = stack
        self.path = plain_path(path)
        s.need(self.path != KIT and KIT not in self.path.parents, 'private destination overlaps the kit')
        fd = open_dir(stack, None, '/')
        self.entries = []
        for name in self.path.parts[1:]:
            child = open_private_dir(stack, fd, name)
            reject_private_markers(child)
            self.entries.append((fd, name, child))
            fd = child
        owned(fd, private=True)
        self.fd = fd
        reject_git_destination(self.path)
        self.verify()

    def verify(self):
        s.need(all(same_entry(*entry) for entry in self.entries), 'private directory identity changed')
        for _, _, fd in self.entries:
            reject_private_markers(fd)

    def walk(self, parts):
        fd = self.fd
        path = self.path
        for name in parts:
            s.need('/' not in name and name not in ('', '.', '..'), 'unsafe private component')
            child = open_private_dir(self.stack, fd, name)
            owned(child)
            reject_private_markers(child)
            path = path / name
            reject_git_destination(path)
            self.entries.append((fd, name, child))
            fd = child
        return fd

    def mkdir(self, parts):
        parent = self.walk(parts[:-1])
        self.verify()
        os.mkdir(parts[-1], 0o700, dir_fd=parent)
        return self.walk(parts)

    def layout(self):
        # Check every existing boundary before creating a run or taking an update lock.
        for name in ('rules', 'work', 'store'):
            try:
                self.walk((name,))
            except FileNotFoundError:
                continue
        self.verify()


def scanner_home():
    return os.environ.get('SCANNER_HOME', str(Path.home() / '.ai-factory/scanner'))


def checkout(project):
    spec = importlib.util.spec_from_file_location('_scanner_checkout', KIT / 'tools/check_run.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = plain_path(project)
    return module.Checkout(root, reject_replacements=True)


def clean_head(repo, expected=None):
    state, _ = repo.snapshot()
    s.need(state['clean'], 'checkout refused: ' + ', '.join(state['reasons']))
    head = state['head']
    s.need(OID.fullmatch(head.encode('ascii')) and (expected is None or head == expected), 'HEAD changed')
    return head


class Blobs:
    """Read raw Git objects without applying working tree filters."""

    def __init__(self, stack, repo):
        self.proc = subprocess.Popen(
            [repo.executable, '--no-optional-locks', '-c', 'core.fsmonitor=false',
             'cat-file', '--batch-command'], cwd=repo.root, env=repo.git_env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        stack.callback(self.close)

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
        try:
            self.proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.communicate()

    def ask(self, command, oid):
        self.proc.stdin.write(command + b' ' + oid + b'\n')
        self.proc.stdin.flush()
        fields = self.proc.stdout.readline(256).strip().split()
        s.need(len(fields) == 3 and fields[:2] == [oid, b'blob'] and fields[2].isdigit(),
               'missing or invalid Git blob')
        return int(fields[2])

    def get(self, oid, size):
        s.need(self.ask(b'contents', oid) == size, 'Git blob length changed')
        data = self.proc.stdout.read(size)
        s.need(len(data) == size and self.proc.stdout.read(1) == b'\n', 'incomplete Git blob')
        return data


def exclusions(repo, control):
    name = 'scan-exclude.json'
    relative = '.ai-factory/' + name
    try:
        fd = os.open(name, READ, dir_fd=control)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, 'rb') as incoming:
        info = os.fstat(fd)
        raw = read_file(incoming, info, s.MAX_FILE, True)
        tracked = repo.git('ls-files', '-z', '--', f':(icase,literal){relative}').stdout
        message = 'scan exclusion file must be ignored and untracked'
        s.need(repo.is_ignored(relative) and not tracked, message)
        # Git and the filesystem can disagree about which spellings alias.
        indexed = repo.git('ls-files', '-z', '--', ':(icase,literal).ai-factory').stdout
        for path in indexed.split(b'\0'):
            _, _, child = path.partition(b'/')
            if not child or b'/' in child:
                continue
            try:
                entry = os.stat(child, dir_fd=control, follow_symlinks=False)
            except FileNotFoundError:
                continue
            s.need(not os.path.samestat(info, entry), message)
        s.need(same_entry(control, name, fd), 'scan exclusion file identity changed')
    entries = s.strict_json(raw)
    s.need(isinstance(entries, dict) and set(entries) == {'schema', 'paths'} and
           type(entries['schema']) is int and entries['schema'] == 1 and isinstance(entries['paths'], dict),
           'invalid scan exclusion file')
    for path, reason in entries['paths'].items():
        p = Path(path)
        s.need(bool(p.parts) and not p.is_absolute() and str(p) == path and '..' not in p.parts
               and '\x00' not in path and s.selected_name(path) and isinstance(reason, str)
               and bool(reason.strip()), 'invalid scan exclusion entry')
    return entries['paths']


def yarn_pair(data):
    try:
        obj = s.strict_json(data)
        return isinstance(obj, dict) and isinstance(obj.get('devDependencies'), dict) and bool(obj['devDependencies'])
    except (ValueError, RecursionError):
        return False


def inventory(repo, head, private, run, excluded, result):
    raw = repo.git('ls-tree', '-r', '-z', '--full-tree', head).stdout
    s.need(not raw or raw.endswith(b'\0'), 'incomplete Git tree')
    refused = result['refusals']
    selected = {}
    pairs = set()
    total = 0
    with ExitStack() as stack:
        blobs = Blobs(stack, repo)
        for record in raw.split(b'\0')[:-1]:
            metadata, sep, raw_name = record.partition(b'\t')
            fields = metadata.split(b' ')
            s.need(sep and len(fields) == 3 and OID.fullmatch(fields[2]), 'invalid Git tree record')
            mode, kind, oid = fields
            name = os.fsdecode(raw_name)
            s.need(mode != b'160000', 'unsupported layout: gitlinks')
            if not s.selected_name(name):
                continue
            reason = None
            if mode not in (b'100644', b'100755') or kind != b'blob':
                reason = 'unsupported file mode'
            elif not s.safe_relative(name) or any(0xD800 <= ord(c) <= 0xDFFF for c in name):
                reason = 'hidden or unsafe path'
            elif s.SENSITIVE.search(name):
                reason = 'sensitive filename'
            else:
                size = blobs.ask(b'info', oid)
                if size > s.MAX_FILE:
                    reason = 'file exceeds 10 MiB'
                elif name not in excluded:
                    data = blobs.get(oid, size)
                    if s.CREDENTIAL.search(data):
                        reason = 'possible credential'
                    elif Path(name).name == 'yarn.lock' and not data:
                        reason = 'empty yarn.lock'
                    elif Path(name).name == 'package.json' and not yarn_pair(data):
                        reason = 'package.json requires nonempty devDependencies'
                    else:
                        if Path(name).name == 'package.json':
                            pairs.add(name)
                        selected[name] = (oid, size, hashlib.sha256(data).hexdigest())
                        total += size
            if reason:
                refused[name] = reason
        for name in list(selected):
            if Path(name).name == 'yarn.lock' and str(Path(name).with_name('package.json')) not in pairs:
                refused[name] = 'yarn.lock requires paired package.json with nonempty devDependencies'
                total -= selected.pop(name)[1]
        s.need(not refused.keys() - excluded.keys(), 'inventory contains unapproved refusals')
        s.need(any(Path(n).suffix in s.SOURCE_EXT for n in selected)
               and any(Path(n).name == 'yarn.lock' for n in selected), 'source or Yarn coverage empty')
        s.need(len(selected) <= s.MAX_INPUTS and total <= s.MAX_TOTAL, 'projection exceeds file/byte limit')
        projection = (run, 'projection')
        root = private.mkdir(('work', *projection))
        for name, (oid, size, digest) in sorted(selected.items()):
            parts = Path(name).parts
            with ExitStack() as parents:
                parent = root
                for component in parts[:-1]:
                    try:
                        os.mkdir(component, 0o700, dir_fd=parent)
                    except FileExistsError:
                        pass
                    parent = open_dir(parents, parent, component)
                    owned(parent)
                    reject_private_markers(parent)
                data = blobs.get(oid, size)
                s.need(hashlib.sha256(data).hexdigest() == digest, 'projection blob hash drift')
                write_at(parent, parts[-1], data, 0o400)
    return {name: values[2] for name, values in selected.items()}


class RuntimeFailure(Exception):
    pass


def rename_noreplace(parent, source, target):
    """Rename within a held directory, or return False if exclusive rename is unsupported."""
    if sys.platform == 'darwin':
        name, flag = 'renameatx_np', 0x00000004  # RENAME_EXCL
    elif sys.platform == 'linux':
        name, flag = 'renameat2', 1  # RENAME_NOREPLACE
    else:
        return False
    rename = getattr(ctypes.CDLL(None, use_errno=True), name, None)
    if rename is None:
        return False
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(parent, os.fsencode(source), parent, os.fsencode(target), flag) == 0:
        return True
    error = ctypes.get_errno()
    if error in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
        return False
    raise OSError(error, os.strerror(error), target)


def reject_output_git_marker(fd):
    try:
        os.stat('.git', dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise s.Blocked('nested Git marker in scanner output boundary')


class ReportEvidenceChanged(s.Blocked):
    pass


class Outputs:
    def __init__(self, stack, repo, run, env):
        self.repo = repo
        self.entries = []
        self.output_dirs = []
        root = open_dir(stack, None, '/')
        for name in repo.root.parts[1:]:
            root = self.open(stack, root, name)
        self.project_git = repo.git_directory(root)
        mode = [k in env for k in CHANNEL]
        s.need(not any(mode) or all(mode), 'partial runner output variables')
        control_path = '.ai-factory'
        s.need(repo.git('check-ignore', '--no-index', '-q', '--', control_path + '/',
                        allowed=(0, 1)).returncode == 0, 'scanner control directory must be ignored')
        if all(mode):
            value, run_id, name = (env[k] for k in CHANNEL)
            s.need(RUN.fullmatch(run_id) and CHECK.fullmatch(name), 'invalid runner output identity')
            self.relative = f'.ai-factory/runs/{run_id}/checks/{name}'
            s.need(value == str(repo.root / self.relative), 'foreign runner output')
        else:
            self.relative = f'.ai-factory/scans/{run}'
        self.require_names()
        if not any(mode):
            try:
                os.mkdir(control_path, 0o700, dir_fd=root)
            except FileExistsError:
                pass
        self.control = self.open(stack, root, control_path, check_owner=True)
        if all(mode):
            runs = self.open(stack, self.control, 'runs', check_owner=True)
            self.runner_liveness(runs, run_id, name)
            fd = runs
            for component in (run_id, 'checks', name):
                fd = self.open(stack, fd, component, check_owner=True)
            self.fd = fd
            s.need(not os.listdir(fd), 'runner output directory must be empty')
        else:
            try:
                os.mkdir('scans', 0o700, dir_fd=self.control)
            except FileExistsError:
                pass
            scans = self.open(stack, self.control, 'scans', check_owner=True)
            self.check_boundary()
            os.mkdir(run, 0o700, dir_fd=scans)
            self.fd = self.open(stack, scans, run, check_owner=True)
        owned(self.fd, private=True)
        self.check_boundary()

    def open(self, stack, parent, name, *, check_owner=False):
        fd = open_dir(stack, parent, name)
        if check_owner:
            owned(fd)
            self.require_project_git(fd)
            self.output_dirs.append(fd)
        self.entries.append((parent, name, fd))
        return fd

    @staticmethod
    def runner_liveness(runs, run_id, name):
        marker = s.strict_json(read_at(runs, '.inflight', 2048))
        s.need(isinstance(marker, dict) and marker.get('run_id') == run_id and marker.get('check') == name,
               'runner in-flight marker mismatch')
        pid = marker.get('runner_pid')
        s.need(type(pid) is int and 0 < pid <= 2**31 - 1, 'runner liveness missing')
        os.kill(pid, 0)
        s.need(pid == os.getppid() or marker.get('pgid') == os.getpgrp(), 'foreign or stale runner')
        require_held_lock(runs, '.lock')

    def require_ignored(self, path):
        s.need(self.repo.is_ignored(path) and not self.repo.git('ls-files', '-z', '--', path).stdout,
               'scanner output is tracked or not ignored')

    def require_names(self):
        for path in (self.relative, *(self.relative + '/' + n for n in (*REPORTS, 'result.json'))):
            self.require_ignored(path)

    def require_project_git(self, fd):
        reject_output_git_marker(fd)
        s.need(self.repo.git_directory(fd) == self.project_git,
               'nested Git directory in scanner output boundary')

    def check_boundary(self):
        s.need(all(same_entry(*entry) for entry in self.entries), 'output directory identity changed')
        for fd in self.output_dirs:
            self.require_project_git(fd)

    def copy_reports(self, reports, expected=None):
        self.check_boundary()
        self.require_names()
        with ExitStack() as stack:
            fd = open_dir(stack, None, reports)
            try:
                buffers = {name: read_at(fd, name) for name in REPORTS}
            except (OSError, s.Blocked) as error:
                if expected is None:
                    raise
                raise ReportEvidenceChanged('classified reports no longer readable') from error
            if expected is not None and {
                name: hashlib.sha256(data).hexdigest() for name, data in buffers.items()
            } != expected:
                raise ReportEvidenceChanged('classified report changed before publication')
            for name, data in buffers.items():
                write_at(self.fd, name, data)

    def publish(self, result):
        data = encode(result)
        temp = '.result-' + secrets.token_hex(16)
        self.check_boundary()
        self.require_names()
        self.require_ignored(self.relative + '/' + temp)
        fd = os.open(temp, NEW, 0o600, dir_fd=self.fd)
        renamed = linked = False
        try:
            write_file(fd, data, 0o600)
            self.check_boundary()
            self.require_names()
            self.require_ignored(self.relative + '/' + temp)
            renamed = rename_noreplace(self.fd, temp, 'result.json')
            if not renamed:
                os.link(temp, 'result.json', src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)
                linked = True
        finally:
            if not renamed:
                try:
                    os.unlink(temp, dir_fd=self.fd)
                except OSError:
                    if linked:
                        os.unlink('result.json', dir_fd=self.fd)
                    raise


def create_run(private):
    try:
        private.mkdir(('work',))
    except FileExistsError:
        private.walk(('work',))
    run = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ-') + secrets.token_hex(8)
    return run, private.mkdir(('work', run))


def settings(private):
    data = s.strict_json(read_at(private.fd, 'settings.json'))
    s.need(isinstance(data, dict), 'invalid scanner settings')
    return data


def socket_settings(data):
    socket = plain_path(data['socket'])
    s.need(stat.S_ISSOCK(socket.stat().st_mode), 'configured kiri Unix socket required')
    compose = s.regular(plain_path(data['compose']), 64 * 1024**2)
    digest = data['compose_sha256']
    s.need(isinstance(digest, str) and s.SHA.fullmatch(digest) and os.access(compose, os.X_OK)
           and s.sha(compose) == digest, 'configured Compose binary/hash mismatch')
    return socket, compose, digest


def guard(private, mode, config, work, m, db_source=None, *, now=None, runtime_args=None):
    private.layout()
    work = plain_path(work)
    config = plain_path(config)
    s.need(work.parent.parent == private.path / 'work' and RUN.fullmatch(work.parent.name),
           'NEW_WORK must be inside a private scanner run')
    run = work.parent.name
    fd = private.walk(('work', run))
    if mode == 'scan':
        s.need(work.name == 'scan' and config == work.parent / 'config.json', 'fixed scan work/config required')
        c = s.strict_json(read_at(fd, 'config.json'))
        s.need(isinstance(c, dict), 'invalid scanner configuration')
        s.rule_selection(m)
        revision = m['rules']['revision']
        expected = {'root': work.parent / 'projection', 'reports': work / 'reports',
                    'db_store': private.path / 'store', 'rules_root': private.path / 'rules' / revision,
                    'db_pin': private.path / 'db-pin.json'}
        s.need(all(c.get(key) == str(value) for key, value in expected.items()), 'fixed scanner root mismatch')
        private.walk(('work', run, 'projection'))
        private.walk(('rules', revision))
        private.walk(('store',))
        pin = s.strict_json(read_at(private.fd, 'db-pin.json'))
        source, _ = s.pin_fields(pin, m)
        s.need(c.get('db_source') == source and c.get('db_snapshot') == pin['snapshot'],
               'scan config disagrees with accepted DB pin')
        s.validate_pin(expected['db_store'], pin, m, now)
        rule_root = expected['rules_root']
    else:
        s.need(work.name == 'update-db' and config == private.path / 'store', 'fixed update work/store required')
        private.walk(('store',))
        s.need(isinstance(db_source, str) and s.PIN.fullmatch(db_source) and
               db_source.split('@')[0] == s.db_policy(m)[0], 'invalid updater digest argument')
        require_held_lock(private.fd, 'update.lock')
        rule_root = (private.path / 'db-pin.json'
                     if optional_at(private.fd, 'db-pin.json') is not None else None)
    if runtime_args is not None:
        pinned = socket_settings(settings(private))
        s.need(tuple(map(str, pinned)) == runtime_args, 'socket or Compose differs from scanner settings')
    reconcile(private)
    private.mkdir(('work', run, work.name))
    return rule_root


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


REGISTRY_AUTH = {
    s.DB_REPOSITORIES[0]: ('https://mirror.gcr.io/token', 'mirror.gcr.io'),
    s.DB_REPOSITORIES[1]: ('https://ghcr.io/token', 'ghcr.io'),
}
MANIFEST_TYPES = ('application/vnd.oci.image.manifest.v1+json',
                  'application/vnd.docker.distribution.manifest.v2+json')
INDEX_TYPES = ('application/vnd.oci.image.index.v1+json',
               'application/vnd.docker.distribution.manifest.list.v2+json')
HTTP_TOKEN = r"[!#$%&'*+.^_\x60|~0-9A-Za-z-]+"
QUOTED_STRING = r'"(?:[\t !#-\[\]-~\x80-\xff]|\\[\t -~\x80-\xff])*"'
AUTH_PARAM = re.compile(rf'({HTTP_TOKEN})[ \t]*=[ \t]*({HTTP_TOKEN}|{QUOTED_STRING})')


def bearer_parameters(headers):
    """Read HTTP challenge lists without treating quoted commas as separators."""
    value = ','.join(headers)
    bearer = None
    active = False
    position = 0
    for separator in re.finditer(rf'{QUOTED_STRING}|,|"|\Z', value):
        if separator.group() not in (',', ''):
            s.need(separator.group() != '"', 'invalid registry authentication challenge')
            continue
        item = value[position:separator.start()].strip(' \t')
        position = separator.end()
        if not item:
            continue
        param = AUTH_PARAM.fullmatch(item)
        if not param:
            challenge = re.fullmatch(rf'({HTTP_TOKEN})(?:[ \t]+(.+))?', item)
            s.need(challenge is not None, 'invalid registry authentication challenge')
            active = challenge[1].lower() == 'bearer'
            if not active:
                continue
            s.need(bearer is None and challenge[2] is not None, 'ambiguous registry Bearer challenge')
            bearer = {}
            param = AUTH_PARAM.fullmatch(challenge[2])
            s.need(param is not None, 'invalid registry Bearer parameter')
        if active:
            name, content = param.groups()
            name = name.lower()
            s.need(name not in bearer, 'duplicate registry Bearer parameter')
            bearer[name] = re.sub(r'\\(.)', r'\1', content[1:-1]) if content.startswith('"') else content
    s.need(bearer is not None, 'registry refused anonymous manifest resolution')
    return bearer


def validate_registry_manifest(media_type, obj):
    def descriptor(value):
        return (isinstance(value, dict) and isinstance(value.get('mediaType'), str)
                and value['mediaType'] and type(value.get('size')) is int and value['size'] >= 0
                and isinstance(value.get('digest'), str)
                and re.fullmatch(r'[a-z0-9]+(?:[+._-][a-z0-9]+)*:[A-Za-z0-9=_-]+', value['digest']))

    s.need(not (isinstance(obj, dict) and (obj.get('mediaType') in INDEX_TYPES or 'manifests' in obj)),
           'registry index or manifest list refused: child selection has not been reviewed')
    s.need(isinstance(obj, dict) and type(obj.get('schemaVersion')) is int and obj['schemaVersion'] == 2
           and obj.get('mediaType', media_type) == media_type and descriptor(obj.get('config'))
           and isinstance(obj.get('layers'), list) and all(map(descriptor, obj['layers'])),
           'invalid registry manifest envelope')


def registry_digest(repository, tag):
    def expired(number, frame):
        raise s.Blocked('registry resolution timed out')

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, 30)
        try:
            return resolve_registry_digest(repository, tag)
        except (http.client.HTTPException, OSError) as error:
            raise s.Blocked('registry protocol or transport failure') from error
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def resolve_registry_digest(repository, tag):
    s.need(repository in REGISTRY_AUTH, 'unreviewed DB registry repository')
    approved_realm, service = REGISTRY_AUTH[repository]
    host, name = repository.split('/', 1)
    url = f'https://{host}/v2/{name}/manifests/{tag}'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    accept = ', '.join(MANIFEST_TYPES + INDEX_TYPES)
    import time
    deadline = time.monotonic() + 30

    def open_url(target, headers):
        remaining = deadline - time.monotonic()
        s.need(remaining > 0, 'registry resolution timed out')
        return opener.open(urllib.request.Request(target, headers=headers), timeout=remaining)

    headers = {'Accept': accept}
    try:
        response = open_url(url, headers)
    except urllib.error.HTTPError as error:
        with error:
            s.need(error.code == 401,
                   'registry refused anonymous manifest resolution')
            challenge = bearer_parameters(error.headers.get_all('WWW-Authenticate', []))
            scope = f'repository:{name}:pull'
            s.need(challenge.get('realm') == approved_realm, 'untrusted registry token realm')
            s.need(challenge.get('service') == service, 'unexpected registry token service')
            s.need(challenge.get('scope', scope) == scope, 'unexpected registry token scope')
            query = urllib.parse.urlencode({'service': service, 'scope': scope})
            with open_url(approved_realm + '?' + query, {}) as token_response:
                s.need(token_response.status == 200, 'registry token response must be HTTP 200')
                data = token_response.read(65537)
            s.need(len(data) <= 65536, 'registry token response too large')
            obj = s.strict_json(data)
            s.need(isinstance(obj, dict), 'invalid registry token response')
            token = obj.get('token') or obj.get('access_token')
            s.need(isinstance(token, str) and re.fullmatch(r'[A-Za-z0-9._~+/=-]+', token),
                   'invalid anonymous registry token')
        response = open_url(url, dict(headers, Authorization='Bearer ' + token))
    with response:
        blob = response.read(s.MAX_FILE + 1)
        digest = response.headers.get('Docker-Content-Digest')
        content_type = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
        s.need(response.status == 200, 'registry manifest response must be HTTP 200')
    s.need(time.monotonic() <= deadline and len(blob) <= s.MAX_FILE
           and digest == 'sha256:' + hashlib.sha256(blob).hexdigest(), 'registry manifest digest mismatch')
    s.need(content_type not in INDEX_TYPES,
           'registry index or manifest list refused: child selection has not been reviewed')
    s.need(content_type in MANIFEST_TYPES, 'unsupported registry manifest Content-Type')
    try:
        obj = s.strict_json(blob)
    except ValueError as error:
        raise s.Blocked('invalid registry manifest envelope') from error
    validate_registry_manifest(content_type, obj)
    return digest


def approved_url(url):
    target = urllib.parse.urlsplit(url)
    s.need(target.scheme == 'https' and target.hostname and not target.username and not target.password
           and not target.query and not target.fragment and target.path.startswith('/')
           and not any(c.isspace() for c in url), 'confirmed HTTPS upstream URL required')


def acquisition(url, revision, destination, *, git=subprocess.run):
    approved_url(url)
    env = dict(git_env(), GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0',
               GIT_ALLOW_PROTOCOL='https')

    def run(*args, cwd, probe=False):
        command = ['git', '-c', 'core.hooksPath=/dev/null', '-c', 'credential.helper=',
                   '-c', 'http.followRedirects=false', *args]
        result = git(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
        if probe:
            return result.returncode == 0
        s.need(result.returncode == 0, 'private Git acquisition failed')
        return result.stdout.rstrip(b'\n')

    run('clone', '--no-checkout', '--no-tags', '--', url, str(destination), cwd=destination.parent)
    s.need(run('remote', 'get-url', 'origin', cwd=destination) == url.encode(),
           'acquired remote differs from confirmed URL')
    if not run('cat-file', '-e', revision + '^{commit}', cwd=destination, probe=True):
        run('fetch', '--no-tags', 'origin', revision, cwd=destination)
    run('checkout', '--detach', revision, cwd=destination)
    s.need(run('rev-parse', '--verify', 'HEAD', cwd=destination) == revision.encode(),
           'acquired HEAD differs from confirmed commit')
    s.need(run('rev-parse', '--abbrev-ref', 'HEAD', cwd=destination) == b'HEAD',
           'acquisition must be detached')


def rules_fetch(private, m, verify, clone=acquisition):
    private.layout()
    metadata = settings(private).get('rules_acquisition', {})
    s.need(isinstance(metadata, dict), 'invalid rules acquisition settings')
    url, revision = metadata.get('url'), metadata.get('revision')
    s.need(isinstance(url, str) and isinstance(revision, str) and s.REVISION.fullmatch(revision),
           'external rules not acquired: resolve and show upstream URL and full commit before fetch')
    approved_url(url)
    write_stdout(encode({'upstream': url, 'revision': revision}).decode())
    approved = metadata.get('owner_confirmed')
    s.need(approved == {'url': url, 'revision': revision}, 'owner confirmation required before acquisition')
    if verify:
        external, notices = s.rule_selection(m)
        s.need(m['rules']['revision'] == revision and m['rules'].get('upstream') == url
               and m['rules'].get('terms'), 'reviewed rule metadata differs from confirmed acquisition')
        try:
            private.walk(('rules', revision))
        except FileNotFoundError:
            pass
        else:
            s.rule_sources(m, private.path / 'rules' / revision)
            return 0
    run, run_fd = create_run(private)
    destination = private.path / 'work' / run / 'clone'
    private.verify()
    s.need(s.path_entry(destination) is None, 'fresh clone destination required')
    clone(url, revision, destination)
    if not verify:
        write_stdout(encode({'private_review': str(destination)}).decode())
        return 0
    # Verify all mapped bytes before creating the sealed selection.
    downloaded = {}
    total = 0
    for name, digest in {**external, **notices}.items():
        data = s.regular(destination / name, s.MAX_FILE).read_bytes()
        total += len(data)
        s.need(total <= s.MAX_TOTAL and hashlib.sha256(data).hexdigest() == digest,
               'acquired file differs from reviewed hash/size')
        downloaded[name] = data
    try:
        private.mkdir(('rules',))
    except FileExistsError:
        private.walk(('rules',))
    rule_fd = private.mkdir(('rules', revision))
    with ExitStack() as stack:
        directories = {(): rule_fd}
        for name, data in sorted(downloaded.items()):
            parts = Path(name).parts
            for count in range(1, len(parts)):
                key = parts[:count]
                if key not in directories:
                    parent = directories[key[:-1]]
                    os.mkdir(key[-1], 0o700, dir_fd=parent)
                    directories[key] = open_dir(stack, parent, key[-1])
            write_at(directories[parts[:-1]], parts[-1], data, 0o444)
        s.rule_sources(m, private.path / 'rules' / revision)
        for fd in directories.values():
            os.fchmod(fd, 0o555)
    private.verify()
    remove_tree(run_fd, 'clone')
    return 0


def run_container(mode, config, work, runtime, home, source=None):
    argv = ['sh', str(HERE / 'scan.sh'), mode, str(config), str(work), *map(str, runtime)]
    if source is not None:
        argv.append(source)
    env = dict(os.environ, SCANNER_HOME=str(home))
    with subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        previous = {}
        interrupted = False

        def relay(number, frame):
            nonlocal interrupted
            interrupted = True
            process.send_signal(number)

        try:
            for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                previous[number] = signal.signal(number, relay)
            try:
                output, _ = process.communicate(timeout=625)
                code = process.returncode
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=17)
                except subprocess.TimeoutExpired:
                    process.kill()
                return 2, None, False
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)
    if interrupted or code not in s.EXIT.values():
        return 2, None, False
    if code in (0, 1):
        prefix = b'scan' if mode == 'scan' else b'update'
        match = re.fullmatch(prefix + rb'\|([a-f0-9]{64})\n', output)
        return (code, match[1].decode(), True) if match else (3, None, False)
    return code, None, output == b'cleanup|confirmed\n'


def completion(value):
    """Normalize the subprocess evidence and injected runner results."""
    if type(value) is tuple:
        return value if len(value) == 3 else (*value, True)
    return value, None, True


def verified_result(path, proof):
    data = s.bounded_bytes(path)
    s.need(isinstance(proof, str) and hashlib.sha256(data).hexdigest() == proof,
           'verified result changed or coordinator witness missing')
    return s.strict_json(data)


def reconcile(private):
    """Refuse a retry while any earlier exact container intent is unresolved."""
    try:
        fd = private.walk(('work',))
    except FileNotFoundError:
        return
    for run in os.listdir(fd):
        if not RUN.fullmatch(run):
            continue
        with ExitStack() as stack:
            run_fd = open_dir(stack, fd, run)
            for mode in ('scan', 'update-db'):
                try:
                    work = open_dir(stack, run_fd, mode)
                except FileNotFoundError:
                    continue
                intents = optional_at(work, 'container-intents')
                if not intents:
                    raise s.Blocked('reconcile retained work with uncertain container cleanup')
                names = intents.decode().splitlines()
                s.need(all(INTENT.fullmatch(name) for name in names), 'invalid retained container intents')
                raise s.Blocked('reconcile retained exact container names before retry: ' + ', '.join(names))


def terminal_receipt(work, code):
    status = ('CLEAN', 'FINDINGS', 'ERROR', 'BLOCKED')[code]
    try:
        receipt = s.read_json(work / 'result.json')
        return (isinstance(receipt, dict) and type(receipt.get('exit_code')) is int
                and receipt == {'exit_code': code, 'status': status, 'cleanup': 'CONFIRMED'})
    except (OSError, ValueError):
        return False


@contextmanager
def db_lock(private):
    private.verify()
    fd = os.open('update.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                 0o600, dir_fd=private.fd)
    try:
        info = os.fstat(fd)
        s.need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
               and not info.st_mode & 0o077, 'unsafe DB update lock')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        s.need(same_entry(private.fd, 'update.lock', fd), 'DB lock identity changed')
        yield
    finally:
        s.close_control_fd(fd)


def atomic_pin(private, old, pin):
    private.verify()
    temporary = '.db-pin-' + secrets.token_hex(16)
    write_at(private.fd, temporary, encode(pin))
    try:
        s.need(optional_at(private.fd, 'db-pin.json') == old, 'DB pin changed during update')
        os.replace(temporary, 'db-pin.json', src_dir_fd=private.fd, dst_dir_fd=private.fd)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary, dir_fd=private.fd)
        raise


def remove_tree(parent, name):
    with ExitStack() as stack:
        fd = open_dir(stack, parent, name)
        owned(fd)
        os.fchmod(fd, 0o700)
        for entry in os.listdir(fd):
            info = os.stat(entry, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                remove_tree(fd, entry)
            else:
                os.unlink(entry, dir_fd=fd)
        s.need(same_entry(parent, name, fd), 'cleanup directory identity changed')
        os.rmdir(name, dir_fd=parent)


def cleanup_run(private, run):
    private.verify()
    with ExitStack() as stack:
        work = open_dir(stack, private.fd, 'work')
        owned(work)
        folder = open_dir(stack, work, run)
        subtree = {folder}
        folder_info = os.fstat(folder)
        for parent, name, fd in private.entries:
            info = os.fstat(fd)
            if parent in subtree or (info.st_dev, info.st_ino) == (folder_info.st_dev, folder_info.st_ino):
                subtree.add(fd)
        remove_tree(work, run)
        private.entries = [entry for entry in private.entries if entry[2] not in subtree]


def update_db(private, m, *, registry=registry_digest, runner=run_container, now=None,
              stale_only=False, runtime=None):
    private.layout()
    private.walk(('store',))
    store = private.path / 'store'
    repos = s.db_policy(m)
    with db_lock(private):
        reconcile(private)
        raw = optional_at(private.fd, 'db-pin.json')
        old = None if raw is None else s.strict_json(raw)
        if raw is not None:
            previous, _ = s.validate_pin(store, old, m, now, allow_expired=True)
            if stale_only and fresh(old, m, now):
                return old
        runtime = runtime or socket_settings(settings(private))
        digest = registry(repos[0], m['db']['tag'])
        s.need(isinstance(digest, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', digest)
               and digest == registry(repos[1], m['db']['tag']), 'DB registries disagree')
        if old is not None and old['digest'] == digest and fresh(old, m, now):
            return old
        source = repos[0] + '@' + digest
        run, _ = create_run(private)
        work = private.path / 'work' / run / 'update-db'
        rc, proof, cleanup_confirmed = completion(runner('update-db', store, work, runtime, private.path, source))
        terminal_confirmed = cleanup_confirmed and type(rc) is int and rc in s.EXIT.values() and terminal_receipt(work, rc)
        if rc in (2, 3) and terminal_confirmed and s.path_entry(store / '.update-lease') is None:
            cleanup_run(private, run)
        if rc == 0 and not terminal_confirmed:
            with suppress(FileNotFoundError):
                mark_unknown(private, run, 'update-db')
        s.need(rc == 0 and terminal_confirmed, 'updater terminal cleanup receipt missing')
        try:
            result = verified_result(work / 'update-result.json', proof)
            s.need(isinstance(result, dict) and result.get('status') in ('SNAPSHOT_CREATED', 'NOOP')
                   and result.get('terminal') is True
                   and type(result.get('exit_code')) is int and result['exit_code'] == 0
                   and result.get('source') == source
                   and isinstance(result.get('cid'), str) and s.SHA.fullmatch(result['cid'])
                   and isinstance(result.get('owner_token'), str) and s.SHA.fullmatch(result['owner_token'])
                   and (work / 'updater-removed').read_bytes() == b'CONFIRMED\n'
                   and s.path_entry(store / '.update-lease') is None, 'invalid owner-bound updater receipt')
            snapshot = result['snapshot']
            candidate, metadata = s.validate_snapshot(store, snapshot, m, now, source=source, allow_expired=True)
            db_bytes = s.bounded_bytes(candidate / 'db/metadata.json')
            s.need(hashlib.sha256(db_bytes).hexdigest() == metadata['files']['db/metadata.json'],
                   'verified DB metadata changed before pinning')
            updated = s.strict_json(db_bytes)['UpdatedAt']
        except (OSError, ValueError, KeyError, TypeError):
            mark_unknown(private, run, 'update-db')
            raise
        pin = {'digest': digest, 'repositories': list(repos), 'snapshot': snapshot, 'UpdatedAt': updated}
        try:
            s.need(fresh(pin, m, now), 'DB stale or timestamp in future')
            if old is not None and pin != old:
                s.need(s.timestamp(updated) > s.timestamp(old['UpdatedAt']), 'DB UpdatedAt did not advance')
                s.need(3 * (candidate / 'db/trivy.db').stat().st_size >=
                       2 * (previous / 'db/trivy.db').stat().st_size, 'DB size dropped by more than one third')
        except s.Blocked:
            # Publication and removal were independently verified. O6 rejections are retryable.
            cleanup_run(private, run)
            raise
        cleanup_run(private, run)
        if pin == old:
            return old
        atomic_pin(private, raw, pin)
        return pin


def fresh(pin, m, now):
    now = now or dt.datetime.now(dt.timezone.utc)
    return (now - dt.timedelta(hours=m['db']['max_age_hours']), 0) <= s.timestamp(pin['UpdatedAt']) <= (now, 0)


def mark_unknown(private, run, mode):
    fd = private.walk(('work', run, mode))
    # Replace the marker atomically without following an existing entry.
    name = '.cleanup-' + secrets.token_hex(16)
    write_at(fd, name, b'UNKNOWN\n')
    os.replace(name, 'cleanup-state', src_dir_fd=fd, dst_dir_fd=fd)


def verify_scan_receipt(work, code, pin, map_digest, confirmed, proof):
    if not confirmed or proof is None:
        raise RuntimeFailure('scan completion evidence missing')
    receipt = verified_result(work / 'result-pending-cleanup.json', proof)
    token = receipt.get('owner_token')
    s.need(isinstance(token, str) and s.SHA.fullmatch(token) and receipt.get('snapshot') == pin['snapshot']
           and receipt.get('status') == ('CLEAN', 'FINDINGS')[code] and receipt.get('map_digest') == map_digest
           and s.bounded_bytes(work / 'classification-verified.txt') == f'{token}|{code}\n'.encode(),
           'classification receipt missing or invalid')
    hashes = {name: receipt['engines'][name[:-5]]['report_sha256'] for name in REPORTS}
    s.need(all(isinstance(digest, str) and s.SHA.fullmatch(digest) for digest in hashes.values()),
           'classified report hashes missing')
    return hashes


def scan(private, m, project, *, runner=run_container, registry=registry_digest, runtime=None,
         env=None, now=None):
    private.layout()
    repo = checkout(project)
    run = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ-') + secrets.token_hex(8)
    result = dict(code=3, head=None, map_digest=None, rule_map_digest=None, db_source=None,
                  db_snapshot=None, exclusions={}, refusals={})
    with ExitStack() as stack:
        out = Outputs(stack, repo, run, os.environ if env is None else env)
        work = None
        safe_cleanup = True
        reports = None
        try:
            result['exclusions'] = exclusions(repo, out.control)
            head = clean_head(repo)
            result['head'] = head
            s.rule_selection(m)
            revision = m['rules']['revision']
            private.walk(('rules', revision))
            rule_root = private.path / 'rules' / revision
            s.rule_sources(m, rule_root)
            result['rule_map_digest'] = s.map_digest(m['rules']['files'])
            reconcile(private)
            try:
                private.mkdir(('work',))
            except FileExistsError:
                private.walk(('work',))
            parent_fd = private.mkdir(('work', run))
            parent = private.path / 'work' / run
            work = parent / 'scan'
            files = inventory(repo, head, private, run, result['exclusions'], result)
            result['map_digest'] = s.map_digest(files)
            store = private.path / 'store'
            raw = optional_at(private.fd, 'db-pin.json')
            pin = None if raw is None else s.strict_json(raw)
            if raw is not None:
                s.validate_pin(store, pin, m, now, allow_expired=True)
            if pin is None or not fresh(pin, m, now):
                pin = update_db(private, m, registry=registry, runner=runner, now=now,
                                stale_only=True, runtime=runtime)
            s.validate_pin(store, pin, m, now)
            source, _ = s.pin_fields(pin, m)
            result.update(db_source=source, db_snapshot=pin['snapshot'])
            config = dict(schema_version=1, sanitized_inputs_reviewed=True, root=str(parent / 'projection'),
                          files=files, map_digest=result['map_digest'], db_store=str(store),
                          db_pin=str(private.path / 'db-pin.json'), db_snapshot=pin['snapshot'],
                          db_source=source, rules_root=str(rule_root), reports=str(work / 'reports'))
            write_at(parent_fd, 'config.json', encode(config))
            runtime = runtime or socket_settings(settings(private))
            private.verify()
            safe_cleanup = False
            code, proof, cleanup_confirmed = completion(runner('scan', parent / 'config.json', work, runtime, private.path))
            known_code = type(code) is int and code in s.EXIT.values()
            result['code'] = code if known_code else 2
            if result['code'] in (2, 3):
                result['child_code'] = result['code']
            try:
                confirmed = known_code and cleanup_confirmed and terminal_receipt(work, code)
                safe_cleanup = confirmed
                if not confirmed:
                    try:
                        work.lstat()
                    except FileNotFoundError:
                        safe_cleanup = True
                    else:
                        if not cleanup_confirmed or code in (0, 1):
                            mark_unknown(private, run, 'scan')
            finally:
                clean_head(repo, head)
            if result['code'] in (0, 1):
                try:
                    report_hashes = verify_scan_receipt(work, code, pin, config['map_digest'], confirmed, proof)
                except (s.Blocked, OSError, ValueError, KeyError, TypeError):
                    safe_cleanup = False
                    mark_unknown(private, run, 'scan')
                    raise
                s.validate_pin(store, pin, m, now)
                s.need(exclusions(repo, out.control) == result['exclusions'], 'scan exclusions changed')
                reports = work / 'reports'
        except (s.Blocked, OSError, ValueError, KeyError, TypeError, RecursionError) as error:
            result.update(code=3, reason=str(error))
        except (RuntimeFailure, subprocess.SubprocessError, KeyboardInterrupt):
            result.update(code=2, reason='scanner interrupted or timed out')
        try:
            if reports is not None:
                try:
                    out.copy_reports(reports, report_hashes)
                except ReportEvidenceChanged as error:
                    safe_cleanup = False
                    mark_unknown(private, run, 'scan')
                    result.update(code=3, reason=str(error))
        finally:
            if work is not None and safe_cleanup:
                try:
                    cleanup_run(private, run)
                except (OSError, s.Blocked):
                    result.update(code=2, reason='private run removal failed')
        if result['code'] in (0, 1):
            try:
                clean_head(repo, head)
                s.need(exclusions(repo, out.control) == result['exclusions'], 'scan exclusions changed')
            except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as error:
                result.update(code=3, reason=str(error))
        out.publish(result)
        if result.get('reason') == 'external rules not acquired':
            diagnostic(b'BLOCKED: external rules not acquired\n')
    return result['code']


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise s.Blocked(message)

    def print_help(self, file=None):
        if file is None:
            write_stdout(self.format_help())
        else:
            super().print_help(file)


def main(argv=None):
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('scan').add_argument('--project', required=True)
    commands.add_parser('update-db')
    commands.add_parser('rules-fetch').add_argument('--verify', action='store_true')
    shell = commands.add_parser('_guard')
    shell.add_argument('mode', choices=('scan', 'update-db'))
    shell.add_argument('config')
    shell.add_argument('work')
    shell.add_argument('socket')
    shell.add_argument('compose')
    shell.add_argument('sha256')
    shell.add_argument('source', nargs='?')
    try:
        args = parser.parse_args(argv)
        with ExitStack() as stack:
            private = Private(stack, scanner_home())
            m = s.load_manifest()
            if args.command == '_guard':
                root = guard(private, args.mode, args.config, args.work, m, args.source,
                             runtime_args=(args.socket, args.compose, args.sha256))
                if root is not None:
                    write_stdout(f'{root}\n')
                return 0
            if args.command == 'rules-fetch':
                return rules_fetch(private, m, args.verify)
            if args.command == 'update-db':
                update_db(private, m)
                return 0
            return scan(private, m, args.project)
    except (s.Blocked, OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        # Private files carry detailed input/refusal reasons; process logs carry status only.
        if isinstance(error, s.Blocked) and 'external rules not acquired' in str(error):
            diagnostic(b'BLOCKED: external rules not acquired\n')
        else:
            diagnostic(b'BLOCKED: scanner precondition failed\n')
        return 3
    except (Exception, KeyboardInterrupt):
        diagnostic(b'ERROR: scanner failed\n')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
