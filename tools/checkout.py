"""Read-only identity snapshots of a Git checkout, shared by the check runner and the scanner.

Standard library only and no other kit file: an exported package can carry a copy of this file.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

CONTROL = '.ai-factory'
LIST = 'checks.json'
RUNS = 'runs'
READ = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
LIST_LIMIT = 64 * 1024


class Refused(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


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
