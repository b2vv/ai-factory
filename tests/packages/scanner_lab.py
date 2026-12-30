"""Temporary Git projects and offline Docker stand-ins for scanner integration tests."""
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import kit  # noqa: E402


def git_env():
    return dict({k: v for k, v in os.environ.items() if not k.startswith('GIT_')}, GIT_OPTIONAL_LOCKS='0')


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / 'project'
        self.project.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        (self.project / '.git/info/exclude').write_text('/.ai-factory/\n')
        self.commit()

    @staticmethod
    def put(path, value):
        path.write_bytes(kit.encode(value))

    @staticmethod
    def inventory(root):
        entries = {}
        for path in (root, *root.rglob('*')):
            mode = path.lstat().st_mode
            contents = (os.readlink(path) if stat.S_ISLNK(mode)
                        else path.read_bytes() if stat.S_ISREG(mode) else None)
            entries[str(path.relative_to(root))] = (mode, contents)
        return entries

    def git(self, *args, project=None):
        return subprocess.run(['git', *args], cwd=project or self.project, env=git_env(),
                              check=True, capture_output=True).stdout.strip()

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'fixture', '--allow-empty')
        return self.git('rev-parse', 'HEAD').decode()

    def markerless_checkout(self, directory, *tracked):
        directory.mkdir(exist_ok=True)
        self.git('init', '-q', '--bare', project=directory)
        administrative = {path.name for path in directory.iterdir() if path.name not in tracked}
        administrative.update(('COMMIT_EDITMSG', 'index', 'logs'))
        (directory / 'info/exclude').write_text(''.join(f'/{name}\n' for name in sorted(administrative)))
        self.git('config', 'core.bare', 'false', project=directory)
        self.git('config', 'core.worktree', '.', project=directory)
        if tracked:
            self.git('add', '--', *tracked, project=directory)
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 'commit', '-qm', 'nested fixture', '--allow-empty', project=directory)
        self.assertFalse(os.path.lexists(directory / '.git'))
        self.assertEqual(Path(os.fsdecode(self.git('rev-parse', '--show-toplevel', project=directory))),
                         directory)
        git_dir = self.git('rev-parse', '--absolute-git-dir', project=directory)
        self.assertEqual(Path(os.fsdecode(git_dir)), directory)
        self.assertNotEqual(git_dir, self.git('rev-parse', '--absolute-git-dir'))
        for name in tracked:
            self.assertEqual(self.git('show', f'HEAD:{name}', project=directory),
                             (directory / name).read_bytes().strip())
        self.assertEqual(self.git('status', '--porcelain', '-uall', project=directory), b'')
        self.assertEqual(self.git('status', '--porcelain', '-uall'), b'')

    def mock_git_directory(self, directory, response):
        info = directory.stat()
        run = subprocess.run

        def dispatch(command, *args, **kwargs):
            fds = kwargs.get('pass_fds', ())
            if command[-2:] == ['rev-parse', '--absolute-git-dir'] and fds:
                if os.path.samestat(os.fstat(fds[0]), info):
                    return response
            return run(command, *args, **kwargs)

        return patch.object(subprocess, 'run', side_effect=dispatch)

def launcher(package):
    return [sys.executable, '-I', '-B', str(package / 'factory-scan')]


def invoke(package, home, *args, pass_fds=()):
    env = {**git_env(), 'SCANNER_HOME': str(home)}
    if args[:1] == ('install',):
        env['PATH'] = str(home.parent)
    return subprocess.run([*launcher(package), *map(str, args)], capture_output=True, text=True, timeout=25, pass_fds=pass_fds,
                          env=env)


def prepare(case, package, home, program):
    docker = home.parent / 'docker'
    docker.write_text(f'#!{sys.executable}\n' + '''
import json, os, pathlib, sys
root = pathlib.Path(__file__).parent
args = sys.argv[1:]
assert os.environ['DOCKER_HOST'].startswith('unix:///dev/fd/')
assert not list(pathlib.Path(os.environ['DOCKER_CONFIG']).iterdir())
with (root / 'calls').open('a') as log:
    print(json.dumps(args),file=log)
if args[0]=='info':
    if (root / 'daemon').exists():
        sys.exit('cannot reach daemon')
    print('' if (root / 'arch').exists() else 'aarch64')
elif args[0]=='image':
    raise SystemExit(int(not (root/args[-1].split(':')[-1]).exists()))
elif args[0]=='pull':
    (root/args[-1].split(':')[-1]).touch()
elif args[0]=='run':
    assert '--network' in args and 'none' in args and '--pull' in args and 'never' in args
    assert 'linux/arm64' in args and os.environ['GOOS']==sys.platform
    assert args[args.index('--user')+1] == f'{os.getuid()}:{os.getgid()}'
    assert args[args.index('--network')+1] == 'none' and 'GOPROXY=off' in args
    assert args[args.index('--mount')+1] == f'type=bind,src={(root / "source").resolve()},dst=/src,readonly'
    assert args[args.index('go')-1] == 'golang@sha256:205c7636d74e0ffbe3d007162df7d74f859f5a8c8322dfb9f907977686c126cf'
    out = pathlib.Path.cwd()/'factory-scan'
    if (root / 'link').exists():
        out.symlink_to(root / 'program')
    elif not (root / 'empty').exists():
        out.write_bytes((root / 'program').read_bytes())
    raise SystemExit(int((root / 'fail').exists()))
else:
    raise SystemExit(2)
''')
    docker.chmod(0o700)
    (home.parent / 'program').write_bytes(f'#!{sys.executable}\nimport os,sys\n'.encode() + program)
    (home.parent / 'source').symlink_to(package / 'runtime/factory-scan')
    inert = home.parent / 'not-executable'
    inert.touch(mode=0o600)
    sock, peer = socket.socketpair()
    with sock, peer:
        fd = sock.fileno()
        args = ['install', '--socket', f'/dev/fd/{fd}', '--compose', sys.executable, '--docker', docker]
        for i in (2, 4, 6):
            bad = args.copy()
            bad[i] = home.parent if i == 2 else inert
            case.assertEqual(invoke(package, home, *bad, pass_fds=(fd,)).returncode, 3)
            case.assertFalse((home / 'settings.json').exists())
        done = invoke(package, home, *args, pass_fds=(fd,))
    case.assertEqual(done.returncode, 0, done)
