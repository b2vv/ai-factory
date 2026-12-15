"""Offline C4c contracts with temporary Git, registry and container seams."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import datetime as dt
from email.message import Message
import errno
import hashlib
import http.client
import io
import runpy
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / 'runtime/scanners'
sys.path.insert(0, str(RUNTIME))
import security_scan as r
import scanner as s
import container_helper as h

DIGEST = 'sha256:' + 'a' * 64
CHANGED_DIGEST = 'sha256:' + 'c' * 64
REVISION = '1' * 40
TOKEN = '2' * 64
RUN = '20261214T000000000000Z-0123456789abcdef'
UPSTREAM = 'https://example.invalid/fixture/rules'
ENGINE_STATE = {'Status': 'exited', 'Paused': False, 'Restarting': False, 'Running': False, 'OOMKilled': False, 'Dead': False,
                'Error': '', 'ExitCode': 0}
RULE = b'rules: [{id: fixture-external-only, languages: [python], message: fixture, severity: WARNING, pattern: fixture_marker(...)}]\n'
PRIVATE_REPORT = 'SYNTHETIC_PRIVATE_REPORT_975a1ce'


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.addCleanup(self.unseal)
        self.home = self.root / 'home'
        self.home.mkdir(mode=0o700)
        self.private_home = self.home / 'scanner'
        self.private_home.mkdir(mode=0o700)
        self.env = patch.dict(os.environ, HOME=str(self.home), SCANNER_HOME=str(self.private_home))
        self.env.start()
        self.addCleanup(self.env.stop)
        self.store = self.private_home / 'store'
        self.store.mkdir(mode=0o700)
        self.put(self.store / 'owner.json', {'owner': 'AI Factory', 'schema_version': 1})
        self.project = self.root / 'project'
        self.project.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'core.autocrlf', 'false')
        (self.project / '.git/info/exclude').write_text('/.ai-factory/\n')
        (self.project / 'a.py').write_text('x = 1\n')
        self.put(self.project / 'package.json', {'devDependencies': {'example': '1'}})
        (self.project / 'yarn.lock').write_text('# fixture lock\n')
        self.commit()
        self.manifest = s.load_manifest()
        self.manifest['rules'].update(revision=REVISION, upstream=UPSTREAM, terms='Synthetic fixture',
                                      notices={'NOTICE': self.hash(b'fixture notice')})
        self.manifest['rules']['files']['semgrep-rules/fixture.yaml'] = self.hash(RULE)
        self.rules = self.private_home / 'rules' / REVISION
        self.rules.mkdir(parents=True)
        (self.rules / 'fixture.yaml').write_bytes(RULE)
        (self.rules / 'NOTICE').write_bytes(b'fixture notice')
        for path in self.rules.iterdir():
            path.chmod(0o444)
        self.now = dt.datetime(2026, 12, 14, 12, tzinfo=dt.timezone.utc)
        self.runtime = ('/fake/socket', '/fake/compose', 'd' * 64)

    def unseal(self):
        for path in self.root.rglob('*'):
            if not path.is_symlink() and path.is_dir():
                path.chmod(0o700)

    @staticmethod
    def hash(value):
        return hashlib.sha256(value).hexdigest()

    @staticmethod
    def put(path, value):
        path.write_bytes(r.encode(value))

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
        return subprocess.run(['git', *args], cwd=project or self.project, env=r.git_env(),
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

    def snapshot(self, age=1, size=300, fill=b'x', digest=DIGEST, activate=False, updated=None):
        updated = updated or (self.now - dt.timedelta(hours=age)).isoformat()
        data = {'db/trivy.db': fill * size, 'db/metadata.json': r.encode({
            'Version': 2, 'UpdatedAt': updated, 'NextUpdate': '2000-01-01T00:00:00Z',
        })}
        files = {path: self.hash(value) for path, value in data.items()}
        snapshot = self.hash(json.dumps(files, sort_keys=True).encode())
        target = self.store / snapshot
        if not target.exists():
            (target / 'db').mkdir(parents=True)
            for path, value in data.items():
                (target / path).write_bytes(value)
            self.put(target / 'snapshot.json', {
                'schema_version': 1, 'engine_image': self.manifest['engines']['trivy']['image'],
                'db_source': s.DB_REPOSITORIES[0] + '@' + digest, 'files': files,
            })
            for path in target.rglob('*'):
                path.chmod(0o555 if path.is_dir() else 0o444)
            target.chmod(0o555)
        pin = dict(digest=digest, repositories=list(s.DB_REPOSITORIES), snapshot=snapshot, UpdatedAt=updated)
        if activate:
            self.put(self.private_home / 'db-pin.json', pin)
        return pin

    def terminal(self, work, code):
        self.put(work / 'result.json', {'exit_code': code, 'status': ('CLEAN', 'FINDINGS', 'ERROR', 'BLOCKED')[code],
                                        'cleanup': 'CONFIRMED'})

    def scan_engine(self, code=0, after=None, receipt=True, cleanup=True, stage=False, evaluate=None):
        def run(mode, config, work, runtime, home):
            self.assertEqual(mode, 'scan')
            self.assertEqual(runtime, self.runtime)
            with ExitStack() as stack:
                private = r.Private(stack, home)
                rule_root = r.guard(private, 'scan', config, work, self.manifest, now=self.now)
                config = s.read_json(config)
                projection = Path(config['root'])
                if stage:
                    mapping = h.plan(config, 501, 20)
                    h.stage(config, mapping, work / 'source', projection)
                    s.stage_rules(self.manifest, work / 'rules', rule_root)
                if after:
                    after(work, projection)
                completed = s.EXIT[evaluate(work, config['files'])] if evaluate else code
                if cleanup:
                    self.terminal(work, completed)
                else:
                    (work / 'container-intents').write_text('factory-scan-' + 'a'*32 + '-semgrep\n')
                if completed in (0, 1) and receipt:
                    (work / 'classification-verified.txt').write_text(f'{TOKEN}|{completed}\n')
                    (work / 'reports').mkdir(exist_ok=True)
                    engines = {}
                    for name in r.REPORTS:
                        path = work / 'reports' / name
                        if not path.exists():
                            self.put(path, {'fixture': PRIVATE_REPORT})
                        engines[name[:-5]] = {'report_sha256': self.hash(path.read_bytes())}
                    pending = work / 'result-pending-cleanup.json'
                    self.put(pending, {'status': ('CLEAN', 'FINDINGS')[completed], 'owner_token': TOKEN,
                                       'snapshot': config['db_snapshot'], 'map_digest': config['map_digest'],
                                       'engines': engines})
                    return completed, self.hash(pending.read_bytes())
                return completed
        return Mock(side_effect=run)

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

    def scan(self, runner, project=None, **kwargs):
        with ExitStack() as stack:
            private = r.Private(stack, self.private_home)
            return r.scan(private, self.manifest, project or self.project, runner=runner,
                          runtime=self.runtime, now=self.now, env={}, **kwargs)

    def scan_command(self, runner, **kwargs):
        scan = r.scan
        with patch.object(r.s, 'load_manifest', return_value=self.manifest), patch.object(
                r, 'scan', side_effect=lambda private, manifest, project: scan(
                    private, manifest, project, runner=runner, runtime=self.runtime,
                    now=self.now, env={}, **kwargs)), redirect_stderr(io.StringIO()):
            return r.main(['scan', '--project', str(self.project)])

    def latest(self):
        paths = sorted((self.project / '.ai-factory/scans').iterdir())
        return s.read_json(paths[-1] / 'result.json')

    def refresh(self, candidate, *, registry=None, runner=None):
        registry = registry or Mock(return_value=candidate['digest'])
        runner = runner or self.update_engine(candidate)
        with ExitStack() as stack:
            private = r.Private(stack, self.private_home)
            return r.update_db(private, self.manifest, registry=registry, runner=runner,
                               runtime=self.runtime, now=self.now)

    def update_engine(self, candidate):
        def run(mode, store, work, runtime, home, source):
            self.assertEqual(mode, 'update-db')
            with ExitStack() as stack:
                r.guard(r.Private(stack, home), 'update-db', store, work, self.manifest, source)
            self.terminal(work, 0)
            self.put(work / 'update-result.json', {'status': 'SNAPSHOT_CREATED', 'terminal': True,
                                                  'owner_token': TOKEN, 'snapshot': candidate['snapshot'],
                                                  'cid': '3' * 64, 'source': source, 'exit_code': 0})
            (work / 'updater-removed').write_text('CONFIRMED\n')
            return 0, self.hash((work / 'update-result.json').read_bytes())
        return Mock(side_effect=run)


class InputTests(Fixture):
    def test_head_blobs_even_under_clean_smudge_filter(self):
        self.snapshot(activate=True)
        self.git('config', 'filter.fixture.smudge', "sed 's/= 1/= 9/'")
        self.git('config', 'filter.fixture.clean', "sed 's/= 9/= 1/'")
        (self.project / '.gitattributes').write_text('a.py filter=fixture\n')
        head = self.commit()
        (self.project / 'a.py').unlink()
        self.git('checkout', '--', 'a.py')
        self.assertEqual((self.project / 'a.py').read_text(), 'x = 9\n')
        self.assertEqual(self.git('status', '--porcelain'), b'')

        def check_blob(work, projection):
            self.assertEqual((projection / 'a.py').read_text(), 'x = 1\n')
            self.assertEqual((projection / 'a.py').stat().st_mode & 0o777, 0o400)

        self.assertEqual(self.scan(self.scan_engine(after=check_blob, stage=True)), 0)
        self.assertEqual(self.latest()['head'], head)
        self.assertEqual(self.git('status', '--porcelain'), b'')

    def test_clean_head_blocks_dirty_hidden_changed_and_failed_probes(self):
        self.snapshot(activate=True)
        runner = self.scan_engine()
        (self.project / 'a.py').write_text('x = 2\n')
        self.assertEqual(self.scan(runner), 3)
        runner.assert_not_called()
        self.git('checkout', '--', 'a.py')
        self.git('update-index', '--assume-unchanged', 'a.py')
        self.assertEqual(self.scan(runner), 3)
        self.git('update-index', '--no-assume-unchanged', 'a.py')
        changed = self.scan_engine(after=lambda *_: self.commit())
        self.assertEqual(self.scan(changed), 3)
        dirty = self.scan_engine(after=lambda *_: (self.project / 'a.py').write_text('changed\n'))
        self.assertEqual(self.scan(dirty), 3)
        self.git('checkout', '--', 'a.py')
        repo = r.checkout(self.project)
        with patch.object(repo, 'index_state', side_effect=OSError('fixture probe')):
            with self.assertRaisesRegex(s.Blocked, 'index probe failed'):
                r.clean_head(repo)
        (self.project / 'child').mkdir()
        with self.assertRaisesRegex(ValueError, 'top level'):
            r.checkout(self.project / 'child')
        head = self.git('rev-parse', 'HEAD').decode()
        self.git('update-index', '--add', '--cacheinfo', f'160000,{head},module')
        self.git('commit', '-qm', 'gitlink')
        self.assertEqual(self.scan(runner), 3)
        runner.assert_not_called()

    def test_inventory_refusal_and_owner_exclusions(self):
        self.snapshot(activate=True)
        (self.project / 'tokenize.ts').write_text('const fixture = 1;\n')
        (self.project / 'linked.py').symlink_to('a.py')
        self.commit()
        runner = self.scan_engine()
        self.assertEqual(self.scan(runner), 3)
        self.assertIn('tokenize.ts', self.latest()['refusals'])
        self.assertIn('linked.py', self.latest()['refusals'])
        runner.assert_not_called()
        control = self.project / '.ai-factory'
        excludes = {'tokenize.ts': 'owner fixture approval', 'linked.py': 'owner fixture approval'}
        self.put(control / 'scan-exclude.json', {'schema': 1, 'paths': excludes})
        self.assertEqual(self.scan(self.scan_engine()), 0)
        self.assertEqual(self.latest()['exclusions'], excludes)
        (control / 'scan-exclude.json').write_text('{"schema":1,"paths":{},"paths":{}}')
        self.assertEqual(self.scan(runner), 3)
        self.put(control / 'scan-exclude.json', {'schema': 1, 'paths': excludes})
        self.git('add', '-f', '.ai-factory/scan-exclude.json')
        self.git('commit', '-qm', 'tracked exclusion')
        self.assertEqual(self.scan(runner), 3)

    def test_standalone_refuses_tracked_exclusion_case_alias(self):
        control = self.project / '.ai-factory'
        control.mkdir()

        self.snapshot(activate=True)
        (self.project / 'tokenize.ts').write_text('const fixture = 1;\n')
        head = self.commit()
        paths = {'tokenize.ts': 'owner fixture approval'}
        exclusion = {'schema': 1, 'paths': paths}
        lower = control / 'scan-exclude.json'
        self.put(lower, exclusion)
        self.assertEqual(self.scan_command(self.scan_engine()), 0)
        self.assertEqual(self.latest()['exclusions'], paths)

        lower.unlink()
        for name in ('SCAN-EXCLUDE.JSON', 'ſcan-exclude.json', 'scan-exclude.jſon'):
            with self.subTest(name=name):
                alias = control / name
                self.put(alias, exclusion)
                try:
                    if not lower.exists():
                        self.skipTest(f'temporary project volume does not alias {name} to {lower.name}')
                    self.assertTrue(lower.samefile(alias))
                    self.git('add', '-f', '--', f'.ai-factory/{name}')
                    self.git('commit', '-qm', 'tracked exclusion case alias')
                    self.assertEqual(self.git('status', '--porcelain'), b'')
                    runner = self.scan_engine()
                    with patch('subprocess.run', wraps=subprocess.run) as commands:
                        self.assertEqual(self.scan_command(runner), 3)
                    self.assertEqual(self.latest()['code'], 3)
                    self.assertIn('ignored and untracked', self.latest()['reason'])
                    self.assertEqual(self.latest()['exclusions'], {})
                    runner.assert_not_called()
                    self.assertTrue(any(
                        call.args[0][-4:] == ['ls-files', '-z', '--',
                                              ':(icase,literal).ai-factory/scan-exclude.json']
                        for call in commands.call_args_list
                    ), 'case-insensitive literal index check was not run')
                finally:
                    self.git('reset', '--hard', head)
                    alias.unlink(missing_ok=True)

    def test_standalone_refuses_nested_git_boundaries(self):
        control = self.project / '.ai-factory'
        control.mkdir()
        scans = control / 'scans'
        self.snapshot(activate=True)
        (self.project / 'tokenize.ts').write_text('const fixture = 1;\n')
        self.commit()
        paths = {'tokenize.ts': 'owner fixture approval'}
        approval = control / 'scan-exclude.json'
        self.put(approval, {'schema': 1, 'paths': paths})

        runner = self.scan_engine()
        self.assertEqual(self.scan_command(runner), 0)
        runner.assert_called_once()
        self.assertEqual(self.latest()['code'], 0)
        self.assertEqual(self.latest()['exclusions'], paths)
        shutil.rmtree(scans)

        for layout in ('directory', 'gitfile', 'scans', 'dangling'):
            with self.subTest(layout=layout):
                nested = scans if layout == 'scans' else control
                nested.mkdir(exist_ok=True)
                args = ('--separate-git-dir', str(self.root / 'nested.git')) if layout == 'gitfile' else ()
                if layout == 'dangling':
                    (nested / '.git').symlink_to('missing')
                    self.assertEqual(self.git('rev-parse', '--absolute-git-dir', project=nested),
                                     self.git('rev-parse', '--absolute-git-dir'))
                else:
                    self.git('init', '-q', *args, project=nested)
                if nested == control and layout != 'dangling':
                    self.git('add', '--', approval.name, project=nested)
                    self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                             'commit', '-qm', 'tracked nested approval', project=nested)
                self.assertEqual(self.git('status', '--porcelain', project=nested), b'')
                before = self.inventory(control)
                runner = self.scan_engine()
                try:
                    self.assertEqual(self.scan_command(runner), 3)
                    runner.assert_not_called()
                    self.assertEqual(self.inventory(control), before)
                finally:
                    marker = nested / '.git'
                    if marker.is_dir():
                        shutil.rmtree(marker)
                    else:
                        marker.unlink()
                    if scans.exists():
                        shutil.rmtree(scans)

    def test_standalone_refuses_markerless_git_boundaries(self):
        control = self.project / '.ai-factory'
        scans = control / 'scans'
        control.mkdir()
        self.snapshot(activate=True)
        (self.project / 'tokenize.ts').write_text('const fixture = 1;\n')
        self.commit()
        approval = control / 'scan-exclude.json'
        self.put(approval, {'schema': 1, 'paths': {'tokenize.ts': 'owner fixture approval'}})

        for directory, tracked in ((scans, ()), (control, (approval.name,))):
            with self.subTest(directory=directory.relative_to(self.project)):
                self.markerless_checkout(directory, *tracked)
                before = self.inventory(control)
                runner = self.scan_engine()
                try:
                    self.assertEqual(self.scan_command(runner), 3)
                    runner.assert_not_called()
                    self.assertEqual(list(control.rglob('result.json')), [])
                    self.assertEqual(self.inventory(control), before)
                finally:
                    if directory == scans:
                        shutil.rmtree(scans)

    def test_standalone_requires_project_git_identity_before_approval(self):
        control = self.project / '.ai-factory'
        scans = control / 'scans'
        scans.mkdir(parents=True)
        self.snapshot(activate=True)
        runner = self.scan_engine()
        with patch.object(r, 'exclusions', wraps=r.exclusions) as approval:
            for boundary in (control, scans):
                for code in (0, 128):
                    with self.subTest(boundary=boundary, probe_exit=code):
                        before = self.inventory(control)
                        response = subprocess.CompletedProcess(
                            [], code, b'/other/git-directory\n' if code == 0 else b'', b'')
                        with self.mock_git_directory(boundary, response):
                            self.assertEqual(self.scan_command(runner), 3)
                        self.assertEqual(self.inventory(control), before)
            approval.assert_not_called()
        runner.assert_not_called()

    def replace_during_approval_reads(self, target, replacement, reads):
        read_file = r.read_file

        def read(incoming, info, limit, private):
            if os.path.samestat(info, target.stat()):
                reads.append(info.st_ino)
                replacement_file = target.with_name('replacement')
                data = replacement(len(reads))
                if data is not None:
                    replacement_file.write_bytes(data)
                    replacement_file.replace(target)
            return read_file(incoming, info, limit, private)

        return patch.object(r, 'read_file', side_effect=read)

    def test_repeated_atomic_replacement_of_tracked_alias(self):
        control = self.project / '.ai-factory'
        control.mkdir()
        self.snapshot(activate=True)
        (self.project / 'tokenize.ts').write_text('const fixture = 1;\n')
        self.commit()
        alias = control / 'ſcan-exclude.json'
        self.put(alias, {'schema': 1, 'paths': {'tokenize.ts': 'owner fixture approval'}})
        if not (control / 'scan-exclude.json').exists():
            self.skipTest('temporary project volume does not alias the long-s approval name')
        self.git('add', '-f', '--', '.ai-factory/' + alias.name)
        self.git('commit', '-qm', 'tracked exclusion alias')
        self.assertEqual(self.git('status', '--porcelain'), b'')
        original = alias.read_bytes()

        reads = []
        runner = self.scan_engine()
        with self.replace_during_approval_reads(alias, lambda _: original, reads):
            self.assertEqual(self.scan_command(runner), 3)
        self.assertEqual(len(reads), 1)
        runner.assert_not_called()
        self.assertIn('exclusion file identity changed', self.latest()['reason'])
        self.assertEqual(self.latest()['exclusions'], {})
        self.assertEqual(self.git('status', '--porcelain'), b'')

    def test_last_approval_read_refuses_atomic_replacement(self):
        control = self.project / '.ai-factory'
        control.mkdir()
        self.snapshot(activate=True)
        (self.project / 'tokenize.ts').write_text('const fixture = 1;\n')
        self.commit()
        approval = control / 'scan-exclude.json'
        paths = {'tokenize.ts': 'owner fixture approval'}
        self.put(approval, {'schema': 1, 'paths': paths})
        empty = r.encode({'schema': 1, 'paths': {}})

        reads = []
        runner = self.scan_engine()
        with self.replace_during_approval_reads(approval, lambda count: empty if count == 3 else None, reads):
            self.assertEqual(self.scan_command(runner), 3)
        self.assertEqual(len(reads), 3)
        runner.assert_called_once()
        result = self.latest()
        self.assertEqual(result['code'], 3)
        self.assertIn('exclusion file identity changed', result['reason'])
        self.assertEqual(approval.read_bytes(), empty)

    def test_exclusions_on_dirty_start_and_end_probe_on_failed_child(self):
        self.snapshot(activate=True)
        (self.project / 'tokenize.ts').write_text('const fixture = 1;\n')
        self.commit()
        control = self.project / '.ai-factory'
        control.mkdir()
        paths = {'tokenize.ts': 'owner fixture approval'}
        self.put(control / 'scan-exclude.json', {'schema': 1, 'paths': paths})
        source = self.project / 'a.py'
        source.write_text('dirty start\n')
        runner = self.scan_engine()
        self.assertEqual(self.scan(runner), 3)
        self.assertEqual(self.latest()['exclusions'], paths)
        runner.assert_not_called()
        self.git('checkout', '--', 'a.py')
        dirty = self.scan_engine(2, after=lambda *_: source.write_text('dirty end\n'))
        self.assertEqual(self.scan(dirty), 3)
        self.assertEqual(self.latest()['child_code'], 2)
        self.assertIn('checkout refused', self.latest()['reason'])
        self.assertFalse(list((self.private_home / 'work').iterdir()))

    def test_missing_blob_zero_coverage_and_broken_second_pair(self):
        self.snapshot(activate=True)
        runner = self.scan_engine()
        second = self.project / 'second'
        second.mkdir()
        (second / 'yarn.lock').write_text('second\n')
        self.put(second / 'package.json', {'devDependencies': {}})
        self.commit()
        self.assertEqual(self.scan(runner), 3)
        self.assertIn('second/yarn.lock', self.latest()['refusals'])
        control = self.project / '.ai-factory/scan-exclude.json'
        paths = {'second/yarn.lock': 'owner fixture approval'}
        self.put(control, {'schema': 1, 'paths': paths})
        self.assertEqual(self.scan(runner), 3)
        self.assertIn('second/package.json', self.latest()['refusals'])
        runner.assert_not_called()
        paths['second/package.json'] = 'owner fixture approval'
        self.put(control, {'schema': 1, 'paths': paths})
        def verify_projection(work, projection):
            for name in paths:
                self.assertFalse((projection / name).exists())
                self.assertFalse((work / 'source' / name).exists())
        self.assertEqual(self.scan(self.scan_engine(after=verify_projection, stage=True)), 0)
        control.unlink()
        self.git('rm', '-rq', 'second')
        (self.project / 'yarn.lock').write_bytes(b'')
        self.commit()
        self.assertEqual(self.scan(runner), 3)
        (self.project / 'yarn.lock').write_text('restored\n')
        self.git('rm', '-q', 'a.py')
        self.commit()
        self.assertEqual(self.scan(runner), 3)
        (self.project / 'a.py').write_text('unique missing object fixture\n')
        self.commit()
        oid = self.git('rev-parse', 'HEAD:a.py').decode()
        (self.project / '.git/objects' / oid[:2] / oid[2:]).unlink()
        self.assertEqual(self.scan(runner), 3)
        runner.assert_not_called()

    def test_ten_thousand_long_paths_then_one_over(self):
        self.snapshot(activate=True)
        (self.project / 'a.py').unlink()
        parent = self.project / ('nested_' + 'n'*120)
        parent.mkdir()
        for index in range(9998):
            (parent / (f'f{index:05}_' + 'p'*95 + '.js')).write_text('let x = 1;\n')
        self.commit()
        self.assertEqual(self.scan(self.scan_engine(stage=True)), 0)
        (parent / 'one_more.js').write_text('let extra = 1;\n')
        self.commit()
        runner = self.scan_engine()
        self.assertEqual(self.scan(runner), 3)
        self.assertIn('limit', self.latest()['reason'])
        runner.assert_not_called()

    def test_config_root_cannot_mount_checkout(self):
        self.snapshot(activate=True)
        with ExitStack() as stack:
            private = r.Private(stack, self.private_home)
            run, fd = r.create_run(private)
            private.mkdir(('work', run, 'projection'))
            parent = self.private_home / 'work' / run
            work = parent / 'scan'
            (self.project / '.git/private-sentinel').write_text('private')
            pin = s.read_json(self.private_home / 'db-pin.json')
            source, _ = s.pin_fields(pin, self.manifest)
            r.write_at(fd, 'config.json', r.encode({
                'root': str(self.project), 'reports': str(work / 'reports'), 'db_store': str(self.store),
                'db_pin': str(self.private_home / 'db-pin.json'), 'rules_root': str(self.rules),
                'db_snapshot': pin['snapshot'], 'db_source': source}))
            with self.assertRaisesRegex(s.Blocked, 'fixed scanner root'):
                r.guard(private, 'scan', parent / 'config.json', work, self.manifest, now=self.now)
            self.assertFalse(work.exists())

    def test_metadata_bound_is_explicit(self):
        with self.assertRaisesRegex(s.Blocked, 'JSON bound'):
            r.encode({'name': 'x'*s.MAX_FILE})


class RuleAndGuardTests(Fixture):
    def test_external_only_fixture_and_baseline_negative_control(self):
        self.snapshot(activate=True)
        def classify(work, selected, rules):
            source = (work / 'source/a.py').read_text()
            self.assertFalse((work / 'rules/NOTICE').exists())
            findings = []
            for path in rules:
                for rule_id, pattern in re.findall(r'id["\s]*:[\s"]*([\w.-]+).*?pattern["\s]*:[\s"]*(\w+)\(',
                                                   path.read_text(), re.S):
                    if re.search(r'\b' + re.escape(pattern) + r'\(', source):
                        findings.append({'check_id': rule_id})
            (work / 'reports').mkdir(exist_ok=True)
            self.put(work / 'reports/semgrep.json',
                     {'results': findings, 'errors': [], 'paths': {'scanned': ['a.py']}})
            self.put(work / 'semgrep-terminal.json', [{'Id': '3'*64, 'Config': {'Labels': {'ai-factory.run': TOKEN}}, 'State': ENGINE_STATE}])
            return h.runtime_result('semgrep', '3'*64, work, selected, TOKEN)['status']

        def evaluate(work, selected):
            baseline = work / 'rules/baseline.yaml'
            staged_rule = work / 'rules/semgrep-rules/fixture.yaml'
            if 'fixture_marker' in (work / 'source/a.py').read_text():
                self.assertEqual(classify(work, selected, [baseline]), 'CLEAN')
            return classify(work, selected, [baseline, staged_rule])

        for source, expected in [('x = 1\n', 0), ('eval("1")\n', 1), ('fixture_marker(1)\n', 1)]:
            with self.subTest(source=source):
                (self.project / 'a.py').write_text(source)
                self.commit()
                self.assertEqual(self.scan(self.scan_engine(stage=True, evaluate=evaluate)), expected)
                self.assertEqual(self.latest()['code'], expected)
        self.manifest = s.load_manifest()
        log = io.BytesIO()
        write = os.write

        def capture_diagnostic(fd, data):
            return log.write(data) if fd == 2 else write(fd, data)

        with patch.object(r.os, 'write', side_effect=capture_diagnostic):
            self.assertEqual(self.scan(self.scan_engine()), 3)
        self.assertEqual(log.getvalue().decode().strip(), 'BLOCKED: external rules not acquired')

    def test_rule_closure_tamper_link_missing_and_wrong_revision(self):
        self.snapshot(activate=True)
        runner = self.scan_engine()
        path = self.rules / 'fixture.yaml'
        path.chmod(0o644)
        path.write_bytes(b'tampered')
        path.chmod(0o444)
        self.assertEqual(self.scan(runner), 3)
        path.chmod(0o644)
        path.write_bytes(RULE)
        path.chmod(0o444)
        extra = self.rules / 'extra.yaml'
        extra.write_text('extra')
        self.assertEqual(self.scan(runner), 3)
        extra.unlink()
        path.unlink()
        path.symlink_to(self.rules / 'NOTICE')
        self.assertEqual(self.scan(runner), 3)
        path.unlink()
        self.assertEqual(self.scan(runner), 3)
        path.write_bytes(RULE)
        path.chmod(0o444)
        self.manifest['rules']['revision'] = '3' * 40
        self.assertEqual(self.scan(runner), 3)
        self.manifest['rules']['revision'] = REVISION
        del self.manifest['rules']['files']['baseline.yaml']
        self.assertEqual(self.scan(runner), 3)
        runner.assert_not_called()

    def test_owner_confirmation_and_detached_exact_revision(self):
        remote = self.root / 'remote-fixture'
        remote.mkdir()
        self.git('init', '-q', project=remote)
        self.git('config', 'user.name', 'Fixture', project=remote)
        self.git('config', 'user.email', 'fixture@example.invalid', project=remote)
        (remote / 'fixture.yaml').write_bytes(RULE)
        (remote / 'NOTICE').write_text('fixture notice')
        self.git('add', '.', project=remote)
        self.git('commit', '-qm', 'reviewed', project=remote)
        revision = self.git('rev-parse', 'HEAD', project=remote).decode()
        (remote / 'NOTICE').write_text('changed default branch notice')
        self.git('commit', '-qam', 'new notice', project=remote)
        self.assertNotEqual(self.git('rev-parse', 'HEAD', project=remote).decode(), revision)
        self.manifest['rules']['revision'] = revision
        settings = {'rules_acquisition': {'url': UPSTREAM, 'revision': revision}}
        self.put(self.private_home / 'settings.json', settings)
        mock_clone = Mock()
        with ExitStack() as stack, redirect_stdout(io.StringIO()) as output:
            private = r.Private(stack, self.private_home)
            with self.assertRaisesRegex(s.Blocked, 'owner confirmation'):
                r.rules_fetch(private, self.manifest, False, mock_clone)
            self.assertIn(revision, output.getvalue())
            self.assertIn(UPSTREAM, output.getvalue())
        mock_clone.assert_not_called()
        settings['rules_acquisition']['owner_confirmed'] = {'url': UPSTREAM, 'revision': revision}
        self.put(self.private_home / 'settings.json', settings)

        def fake_git(argv, **kwargs):
            # Preserve real checkout and HEAD probes. Substitute only the synthetic local remote.
            if 'remote' in argv:
                return subprocess.CompletedProcess(argv, 0, (UPSTREAM + '\n').encode(), b'')
            if 'clone' in argv:
                argv = [str(remote) if arg == UPSTREAM else arg for arg in argv]
                argv.insert(argv.index('clone') + 1, '--no-local')
            kwargs['env'] = dict(kwargs['env'], GIT_ALLOW_PROTOCOL='file')
            return subprocess.run(argv, **kwargs)

        git = Mock(side_effect=fake_git)
        clone = Mock(side_effect=lambda url, rev, dest: r.acquisition(url, rev, dest, git=git))
        with ExitStack() as stack, redirect_stdout(io.StringIO()):
            private = r.Private(stack, self.private_home)
            self.assertEqual(r.rules_fetch(private, self.manifest, True, clone), 0)
            self.assertEqual(r.rules_fetch(private, self.manifest, True, clone), 0)
        clone.assert_called_once()
        sealed = self.private_home / 'rules' / revision
        self.assertEqual((sealed / 'NOTICE').read_text(), 'fixture notice')
        self.assertEqual((sealed / 'fixture.yaml').stat().st_mode & 0o777, 0o444)
        self.assertFalse(any((self.private_home / 'work').glob('*/clone')))
        self.assertTrue(any(call.args[0][7:9] == ['cat-file', '-e'] for call in git.call_args_list))
        self.assertFalse(any('fetch' in call.args[0] for call in git.call_args_list))

        tree = self.git('rev-parse', 'HEAD^{tree}', project=remote).decode()
        missing = self.git('commit-tree', tree, '-m', 'outside clone branch', project=remote).decode()
        self.git('update-ref', 'refs/fixture/only', missing, project=remote)
        git.reset_mock()
        destination = self.root / 'fetched'
        r.acquisition(UPSTREAM, missing, destination, git=git)
        self.assertEqual([call.args[0][7] for call in git.call_args_list],
                         ['clone', 'remote', 'cat-file', 'fetch', 'checkout', 'rev-parse', 'rev-parse'])
        self.assertEqual(self.git('rev-parse', 'HEAD', project=destination), missing.encode())
        self.assertEqual(self.git('rev-parse', '--abbrev-ref', 'HEAD', project=destination), b'HEAD')

    def test_guard_refuses_linked_checkout_and_kit_before_creation(self):
        sentinel = self.project / '.git/private-sentinel'
        sentinel.write_bytes(b'unmodified')
        approval = {'url': UPSTREAM, 'revision': REVISION}
        self.put(self.private_home / 'settings.json',
                 {'rules_acquisition': dict(approval, owner_confirmed=approval)})
        self.rules.rename(self.root / 'saved-rules')
        (self.private_home / 'rules').rmdir()
        clone = Mock()
        for part in ('rules', 'work', 'store'):
            path = self.private_home / part
            if path.exists():
                path.rename(self.root / ('saved-' + part))
            for target in (self.project, ROOT):
                path.symlink_to(target, target_is_directory=True)
                before = {entry.name for entry in target.iterdir()}
                for verify in (False, True):
                    with ExitStack() as stack, self.assertRaises((s.Blocked, OSError)):
                        r.rules_fetch(r.Private(stack, self.private_home), self.manifest, verify, clone)
                self.assertEqual({entry.name for entry in target.iterdir()}, before)
                self.assertEqual(sentinel.read_bytes(), b'unmodified')
                self.assert_init_store_blocked()
                path.unlink()
            path.write_bytes(b'not a directory')
            self.assert_init_store_blocked()
            path.unlink()
        path = self.private_home / 'rules'
        path.mkdir()
        (path / '.git').write_text('gitdir: foreign-sentinel\n')
        for verify in (False, True):
            with ExitStack() as stack, self.assertRaisesRegex(s.Blocked, 'Git checkout'):
                r.rules_fetch(r.Private(stack, self.private_home), self.manifest, verify, clone)
        self.assertEqual({entry.name for entry in path.iterdir()}, {'.git'})
        clone.assert_not_called()

    def assert_init_store_blocked(self):
        before = self.inventory(self.root)
        command = [sys.executable, '-I', '-B', str(RUNTIME / 'update_db.py'),
                   'init-store', '--execute', '--store', str(self.store)]
        call = subprocess.run(command, capture_output=True, timeout=10)
        self.assertEqual(call.returncode, 3, call)
        self.assertEqual(self.inventory(self.root), before)

    def test_guard_refuses_bare_and_separate_git_directories_without_changes(self):
        bare = self.root / 'bare'
        self.git('init', '--bare', '-q', str(bare))
        bare.chmod(0o700)
        admin = self.root / 'admin'
        self.git('init', '-q', '--separate-git-dir', str(admin), str(self.root / 'checkout'))
        admin.chmod(0o700)
        for git_dir in (bare, admin):
            with self.subTest(layout=git_dir.name):
                before = self.inventory(self.root)
                command = [sys.executable, '-I', '-B', str(RUNTIME / 'update_db.py'),
                           'init-store', '--execute', '--store', str(git_dir / 'store')]
                call = subprocess.run(command, env=dict(os.environ, SCANNER_HOME=str(git_dir)),
                                      capture_output=True, timeout=10)
                self.assertEqual(call.returncode, 3, call)
                self.assertEqual(self.inventory(self.root), before)
                for part in ('rules', 'work', 'store'):
                    path = self.private_home / part
                    saved = self.root / ('saved-' + part)
                    if path.exists():
                        path.rename(saved)
                    git_dir.rename(path)
                    try:
                        before = self.inventory(self.root)
                        clone = Mock()
                        for verify in (False, True):
                            with ExitStack() as stack, self.assertRaisesRegex(s.Blocked, 'Git-backed'):
                                r.rules_fetch(r.Private(stack, self.private_home), self.manifest, verify, clone)
                        clone.assert_not_called()
                        self.assertEqual(self.inventory(self.root), before)
                    finally:
                        path.rename(git_dir)
                        if saved.exists():
                            saved.rename(path)

    def test_guard_refuses_git_probe_errors(self):
        before = self.inventory(self.root)
        for response in (subprocess.CompletedProcess([], 128, b'', b'fatal: unsafe repository\n'),
                         subprocess.TimeoutExpired('git', 5)):
            patch_args = {'side_effect': response} if isinstance(response, Exception) else {'return_value': response}
            with patch.object(r.subprocess, 'run', **patch_args), ExitStack() as stack:
                with self.assertRaisesRegex(s.Blocked, 'Git probe failed'):
                    r.Private(stack, self.private_home)
            self.assertEqual(self.inventory(self.root), before)

    def test_selected_external_content_absent_from_tracked_tree_and_clean_export(self):
        digest = self.manifest['rules']['files']['semgrep-rules/fixture.yaml']
        if not (ROOT / '.git').exists():
            for path in ROOT.rglob('*'):
                if path.is_file():
                    self.assertNotEqual(s.sha(path), digest, f'selected bytes in package path {path.name}')
            return

        tracked = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, env=r.git_env(),
                                 capture_output=True, check=True).stdout.split(b'\0')
        for name in filter(None, tracked):
            path = ROOT / os.fsdecode(name)
            if path.is_file() and not path.is_symlink():
                self.assertNotEqual(s.sha(path), digest, f'selected bytes in tracked path {path.name}')
        source = self.root / 'source-export'
        output = self.root / 'clean-export'
        manifest = s.read_json(ROOT / 'release-manifest.json')
        archive = s.read_json(ROOT / 'provenance/research-archive.json')
        package = {row['path'] for row in manifest['files']}
        package.update(archive['files'])
        package.update(('release-manifest.json', 'checksums.sha256'))
        for name in package:
            destination = source / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if name == '.gitignore':
                committed = subprocess.run(['git', 'show', 'HEAD:.gitignore'], cwd=ROOT, env=r.git_env(),
                                           capture_output=True, check=True).stdout
                destination.write_bytes(committed)
            else:
                shutil.copyfile(ROOT / name, destination)
        exported = subprocess.run(
            [sys.executable, '-B', str(ROOT / 'tools/export_release.py'), '--root', str(source),
             '--destination', str(output)], capture_output=True, timeout=30)
        self.assertEqual(exported.returncode, 0, exported.stderr.decode() + exported.stdout.decode())
        for path in output.rglob('*'):
            if path.is_file():
                self.assertNotEqual(s.sha(path), digest, f'selected bytes exported as {path.name}')

    def test_direct_shell_refuses_checkout_or_kit_new_work_before_docker(self):
        self.now = dt.datetime.now(dt.timezone.utc)
        pin = self.snapshot(activate=True)
        kit = self.root / 'kit'
        scanner = kit / 'runtime/scanners'
        shutil.copytree(RUNTIME, scanner)
        self.put(scanner / 'manifest.json', self.manifest)
        binary = self.root / 'compose'
        binary.write_text('#!/bin/sh\nexit 0\n')
        binary.chmod(0o700)
        socket_path = self.root / 'kiri.sock'
        socket_path.touch(mode=0o600)
        self.put(self.private_home / 'settings.json', {
            'socket': str(socket_path), 'compose': str(binary), 'compose_sha256': s.sha(binary)})
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        # Mock only the socket file type. The sandbox denies even a temporary Unix bind.
        python = bin_dir / 'python3'
        python.write_text(f'''#!{sys.executable} -I
import os
import stat
import sys
if sys.argv[1:4] == ['-I', '-B', '-c']:
    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
sys.dont_write_bytecode = True
sys.path.insert(0, {str(scanner)!r})
import security_scan
is_socket = stat.S_ISSOCK
fixture_mode = security_scan.Path({str(socket_path)!r}).stat().st_mode
stat.S_ISSOCK = lambda mode: mode == fixture_mode or is_socket(mode)
raise SystemExit(security_scan.main(sys.argv[4:]))
''')
        python.chmod(0o700)
        docker = bin_dir / 'docker'
        docker.write_text('#!/bin/sh\n: > "$MOCK_DOCKER_LOG"\n[ "$1" = ps ] && exit 0\nexit 99\n')
        docker.chmod(0o700)
        log = self.root / 'docker.log'
        env = dict(os.environ, PATH=str(bin_dir) + ':' + os.environ['PATH'], MOCK_DOCKER_LOG=str(log))
        with ExitStack() as stack:
            private = r.Private(stack, self.private_home)
            run, fd = r.create_run(private)
            private.mkdir(('work', run, 'projection'))
            parent = self.private_home / 'work' / run
            source, _ = s.pin_fields(pin, self.manifest)

            def invoke(base, mode):
                work = base / mode
                config = parent / 'config.json' if mode == 'scan' else self.store
                if mode == 'scan':
                    # The host guard reads this file by the held private run fd.
                    self.put(config, {'root': str(base / 'projection'), 'reports': str(work / 'reports'),
                                      'db_store': str(self.store), 'db_pin': str(self.private_home / 'db-pin.json'),
                                      'rules_root': str(self.rules), 'db_snapshot': pin['snapshot'],
                                      'db_source': source})
                    config = base / 'config.json'
                args = ['sh', str(scanner / 'scan.sh'), mode, str(config), str(work),
                        str(socket_path), str(binary), s.sha(binary)]
                if mode == 'update-db':
                    args.append(source)
                return subprocess.run(args, env=env, capture_output=True, timeout=10)

            with r.db_lock(private):
                for mode in ('scan', 'update-db'):
                    for target in (self.project, kit):
                        with self.subTest(mode=mode, target=target.name):
                            before = self.inventory(target)
                            self.assertEqual(invoke(target / run, mode).returncode, 3)
                            self.assertEqual(self.inventory(target), before)
                            self.assertFalse((parent / mode).exists())
                            self.assertFalse(log.exists())
                retained, _ = r.create_run(private)
                private.mkdir(('work', retained, 'scan'))
                earlier = self.private_home / 'work' / retained / 'scan'
                (earlier / 'container-intents').write_text('factory-scan-' + 'a'*32 + '-semgrep\n')
                (earlier / 'cleanup-state').write_text('UNKNOWN\n')
                for mode in ('scan', 'update-db'):
                    with self.subTest(mode=mode, cleanup='unknown'):
                        self.assertEqual(invoke(parent, mode).returncode, 3)
                        self.assertFalse((parent / mode).exists())
                        self.assertFalse(log.exists())
                (earlier / 'cleanup-state').write_text('CONFIRMED\n')
                self.assertEqual(invoke(parent, 'scan').returncode, 3)
                self.assertFalse(log.exists())
                earlier.parent.rename(self.private_home / 'reconciled-run')
                for mode in ('scan', 'update-db'):
                    self.assertEqual(invoke(parent, mode).returncode, 3)
                    self.assertTrue((parent / mode).is_dir())
                    self.assertTrue(log.exists())
                    self.assertEqual((parent / mode / 'cleanup-state').read_bytes(), b'CONFIRMED\n')
                    (parent / mode).rename(self.private_home / ('resolved-' + mode))
                    log.unlink()


class RegistryTests(unittest.TestCase):
    @staticmethod
    def response(payload, media_type=None, status=200):
        blob = r.encode(payload)
        response = io.BytesIO(blob)
        response.status = status
        response.headers = Message()
        response.headers['Docker-Content-Digest'] = 'sha256:' + hashlib.sha256(blob).hexdigest()
        if media_type is not None:
            response.headers['Content-Type'] = media_type
        return response

    def manifest_response(self, status=200):
        descriptor = {'mediaType': 'application/octet-stream', 'digest': DIGEST, 'size': 10}
        return self.response({'schemaVersion': 2, 'config': descriptor, 'layers': [descriptor]},
                             r.MANIFEST_TYPES[0] + '; charset=utf-8', status)

    @staticmethod
    def challenge(*values):
        fields = Message()
        for value in values:
            fields['WWW-Authenticate'] = value
        return r.urllib.error.HTTPError('https://example.invalid', 401, 'fixture', fields, io.BytesIO())

    def resolve(self, repo, *responses):
        opener = Mock()
        opener.open.side_effect = responses
        with patch.object(r.urllib.request, 'build_opener', return_value=opener):
            digest = r.registry_digest(repo, '2')
        return digest, [call.args[0] for call in opener.open.call_args_list]

    def test_anonymous_manifest_200(self):
        response = self.manifest_response()
        digest, requests = self.resolve(s.DB_REPOSITORIES[0], response)
        self.assertEqual(digest, response.headers['Docker-Content-Digest'])
        self.assertEqual([request.full_url for request in requests],
                         ['https://mirror.gcr.io/v2/aquasec/trivy-db/manifests/2'])
        self.assertNotIn('Authorization', requests[0].headers)

    def test_bearer_uses_reviewed_endpoint_service_and_pull_scope(self):
        cases = (
            (s.DB_REPOSITORIES[1], ('Bearer realm="https://ghcr.io/token",service="ghcr.io",'
                                    'scope="repository:aquasecurity/trivy-db:pull"',)),
            (s.DB_REPOSITORIES[0], ('Basic realm="old, \\"quoted\\""',
                                    'bEaReR ReAlM = "https://mirror.gcr.io/token" , '
                                    'SeRvIcE	=	mirror.gcr.io, Scope = "repository:aquasec/trivy-db:pull" , '
                                    'Basic realm="another"')))
        for repo, challenges in cases:
            with self.subTest(repo=repo):
                response = self.manifest_response()
                token = self.response({'access_token': 'fixture-token'})
                digest, requests = self.resolve(repo, self.challenge(*challenges), token, response)
                self.assertEqual(digest, response.headers['Docker-Content-Digest'])
                unauthenticated, token_request, retry = requests
                host, name = repo.split('/', 1)
                url, query = token_request.full_url.split('?')
                self.assertEqual(url, 'https://' + host + '/token')
                self.assertEqual(r.urllib.parse.parse_qs(query),
                                 {'service': [host], 'scope': [f'repository:{name}:pull']})
                self.assertNotIn('Authorization', token_request.headers)
                self.assertEqual(retry.full_url, unauthenticated.full_url)
                self.assertEqual(retry.headers['Authorization'], 'Bearer fixture-token')

    def test_bearer_refuses_unreviewed_parameters_before_token_request(self):
        realm = 'realm="https://ghcr.io/token"'
        service = 'service="ghcr.io"'
        scope = 'scope="repository:aquasecurity/trivy-db:pull"'
        for params, reason in (
                ((realm, service, 'scope="repository:other/repo:pull"'), 'scope'),
                ((realm, service, 'scope="repository:aquasecurity/trivy-db:pull,push"'), 'scope'),
                (('realm="http://ghcr.io/token"', service, scope), 'realm'),
                (('realm="https://ghcr.io/unreviewed"', service, scope), 'realm'),
                (('realm="https://example.invalid/token"', service, scope), 'realm'),
                ((realm, 'service="mirror.gcr.io"', scope), 'service'),
                ((realm, service, 'SERVICE=ghcr.io', scope), 'duplicate')):
            with self.subTest(params=params):
                opener = Mock()
                opener.open.side_effect = [self.challenge('Bearer ' + ', '.join(params))]
                with patch.object(r.urllib.request, 'build_opener', return_value=opener), \
                        self.assertRaisesRegex(s.Blocked, reason):
                    r.registry_digest(s.DB_REPOSITORIES[1], '2')
                opener.open.assert_called_once()

    def test_refuses_non_200_token(self):
        challenge = self.challenge('Bearer realm="https://ghcr.io/token", service=ghcr.io')
        with self.assertRaisesRegex(s.Blocked, 'token response must be HTTP 200'):
            self.resolve(s.DB_REPOSITORIES[1], challenge, self.response({'token': 'fixture'}, status=201))

    def test_refuses_matching_digest_for_unsupported_manifest_response(self):
        bad_digest = self.manifest_response()
        bad_digest.headers.replace_header('Docker-Content-Digest', DIGEST)
        for response, reason in (
                (self.manifest_response(status=206), 'manifest response must be HTTP 200'),
                (self.response({'schemaVersion': 2}, 'text/plain'), 'Content-Type'),
                (self.response({'schemaVersion': 2}, r.MANIFEST_TYPES[0]), 'manifest envelope'),
                (self.response({'schemaVersion': 2, 'manifests': []}, r.INDEX_TYPES[0]), 'child selection'),
                (self.response({'schemaVersion': 2, 'manifests': []}, r.INDEX_TYPES[1]), 'child selection'),
                (self.response({'schemaVersion': 2, 'manifests': []}, r.MANIFEST_TYPES[0]), 'child selection'),
                (bad_digest, 'digest mismatch')):
            with self.subTest(reason=reason), self.assertRaisesRegex(s.Blocked, reason):
                self.resolve(s.DB_REPOSITORIES[0], response)


class DatabaseTests(Fixture):
    def test_scanner_root_type_checks_propagate_lookup_errors(self):
        root = self.rules
        real_stat = Path.stat

        def fail_stat(path, *args, **kwargs):
            if path == root and kwargs.get('follow_symlinks', True):
                raise OSError(errno.EIO, 'root type lookup')
            return real_stat(path, *args, **kwargs)

        checks = (
            (s.tree_files, (root,)),
            (s.rules_files, (self.manifest, root)),
            (s.source_files, ({'root': str(root), 'schema_version': 1, 'sanitized_inputs_reviewed': True},)),
        )
        with patch.object(Path, 'stat', fail_stat):
            for check, args in checks:
                with self.subTest(check=check.__name__), self.assertRaisesRegex(OSError, 'root type lookup'):
                    check(*args)

    def assert_cross_source_duplicate(self, fault=None):
        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        old = self.snapshot(age=2, activate=True)
        pin_path = self.private_home / 'db-pin.json'
        encoded_pin = pin_path.read_bytes()
        snapshot = self.store / old['snapshot']
        existing_db = snapshot / 'db/trivy.db'
        metadata = (snapshot / 'db/metadata.json').read_bytes()
        data = existing_db.read_bytes()
        prior = {path: (path.read_bytes(), path.stat().st_mtime_ns)
                 for path in (snapshot / 'snapshot.json', existing_db, snapshot / 'db/metadata.json')}
        fresh_digest = 'sha256:' + 'b' * 64
        registry = Mock(side_effect=[CHANGED_DIGEST, CHANGED_DIGEST, fresh_digest, fresh_digest])

        def run(mode, store, work, runtime, home, source):
            with ExitStack() as stack:
                mounted_pin = r.guard(r.Private(stack, home), mode, store, work, self.manifest, source)
            self.assertEqual(mounted_pin, pin_path)
            duplicate = runner.call_count == 1
            token = ('4' if duplicate else '5') * 64
            cid = '3' * 64
            h.acquire_lease(store, token, {'container_name': 'factory-db-' + token[:32]})
            (work / 'updater.cid').write_text(cid + '\n')
            self.put(work / 'updater-verified.json', {'cid': cid})
            self.put(work / 'updater-terminal.json', [
                {'Id': cid, 'State': ENGINE_STATE, 'Config': {'Labels': {'ai-factory.run': token}}}])
            (work / 'updater-removed').write_text('CONFIRMED\n')
            database = store / ('download-' + token) / 'cache/db'
            database.mkdir(parents=True)
            (database / 'trivy.db').write_bytes(data)
            if duplicate:
                (database / 'metadata.json').write_bytes(metadata)
            else:
                self.put(database / 'metadata.json', {
                    'Version': 2, 'UpdatedAt': (self.now - dt.timedelta(hours=1)).isoformat()})
            args = ['--host-work', str(work), '--host-store', str(store), '--token', token,
                    '--db-source', source, '--proof', cid + ':0']
            mounts = {'/work': work, '/store': store, '/pin': mounted_pin}
            with ExitStack() as stack:
                stack.enter_context(patch.object(h, 'Path', side_effect=lambda value: mounts.get(value, Path(value))))
                if fault == 'corrupt':
                    existing_db.chmod(0o644)
                    existing_db.write_bytes(b'corrupted')
                    existing_db.chmod(0o444)
                    expected_error, message = s.Blocked, 'DB snapshot hash mismatch'
                elif fault == 'wrong pin':
                    self.put(pin_path, dict(old, UpdatedAt=self.now.isoformat()))
                    expected_error, message = s.Blocked, 'DB pin timestamp mismatch'
                elif fault == 'other snapshot':
                    self.snapshot(age=3, activate=True)
                    expected_error, message = s.Blocked, 'DB provenance mismatch'
                elif fault == 'I/O':
                    sha = s.sha

                    def fail_hash(path):
                        if path == existing_db:
                            raise OSError(errno.EIO, 'existing snapshot read')
                        return sha(path)

                    stack.enter_context(patch.object(s, 'sha', side_effect=fail_hash))
                    expected_error, message = OSError, 'existing snapshot read'
                elif fault == 'cleanup lookup':
                    remove = h.u.remove_private_tree
                    lstat = Path.lstat
                    removed_paths = []

                    def track_removal(path):
                        remove(path)
                        removed_paths.append(path)

                    def fail_removed_lookup(path):
                        if path in removed_paths:
                            raise OSError(errno.EIO, 'staged duplicate cleanup lookup')
                        return lstat(path)

                    stack.enter_context(patch.object(h.u, 'remove_private_tree', side_effect=track_removal))
                    stack.enter_context(patch.object(Path, 'lstat', fail_removed_lookup))
                    expected_error, message = OSError, 'staged duplicate cleanup lookup'
                if fault:
                    with self.assertRaisesRegex(expected_error, message):
                        h.cli(['publish', *args])
                    self.assertFalse((work / 'update-result.json').exists())
                    self.assertEqual(h.check_lease(store, token), store / '.update-lease')
                    return 3
                self.assertEqual(h.cli(['publish', *args]), 0)
                with redirect_stdout(io.StringIO()) as evidence:
                    self.assertEqual(h.cli(['release', *args]), 0)
                kind, digest = evidence.getvalue().strip().split('|')
                code = 0 if kind == 'update' else 3
            if duplicate:
                self.assertEqual(code, 3)
                self.assertEqual(s.read_json(work / 'update-result.json'), {
                    'status': 'DOWNLOAD_REJECTED', 'exit_code': 0, 'cid': cid,
                    'owner_token': token, 'terminal': True, 'source': source,
                    'reason': 'duplicate DB snapshot is pinned to a different source'})
            else:
                self.assertEqual(code, 0)
            self.terminal(work, code)
            return (code, digest) if code == 0 else code

        runner = Mock(side_effect=run)
        with self.assertRaisesRegex(s.Blocked, 'updater terminal cleanup receipt missing'):
            self.refresh(None, registry=registry, runner=runner)
        runner.assert_called_once()
        if fault:
            self.assertTrue((self.store / '.update-lease').exists())
            if fault not in ('wrong pin', 'other snapshot'):
                self.assertEqual(pin_path.read_bytes(), encoded_pin)
            return
        self.assertEqual(pin_path.read_bytes(), encoded_pin)
        self.assertFalse((self.store / '.update-lease').exists())
        for path, (content, modified) in prior.items():
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(path.stat().st_mtime_ns, modified)
        self.assertEqual({path.name for path in self.store.iterdir() if s.SHA.fullmatch(path.name)},
                         {old['snapshot']})
        new = self.refresh(None, registry=registry, runner=runner)
        self.assertEqual(new['digest'], fresh_digest)
        self.assertEqual(s.read_json(pin_path), new)
        self.assertFalse((self.store / '.update-lease').exists())
        self.assertEqual(runner.call_count, 2)

    def test_cross_source_duplicate_releases_lease_and_preserves_current_pin(self):
        self.assert_cross_source_duplicate()

    def test_cross_source_duplicate_with_corrupt_snapshot_keeps_lease(self):
        self.assert_cross_source_duplicate('corrupt')

    def test_cross_source_duplicate_with_pin_mismatch_keeps_lease(self):
        self.assert_cross_source_duplicate('wrong pin')

    def test_cross_source_duplicate_of_snapshot_outside_pin_keeps_lease(self):
        self.assert_cross_source_duplicate('other snapshot')

    def test_cross_source_duplicate_with_read_error_keeps_lease(self):
        self.assert_cross_source_duplicate('I/O')

    def test_cross_source_duplicate_with_uncertain_removal_keeps_lease(self):
        self.assert_cross_source_duplicate('cleanup lookup')

    def test_uncertain_lease_lookup_blocks_pin_switch(self):
        old = self.snapshot(age=2, activate=True)
        candidate = self.snapshot(age=1, digest=CHANGED_DIGEST)
        pin_path = self.private_home / 'db-pin.json'
        before = pin_path.read_bytes()
        lease = self.store / '.update-lease'
        lstat = Path.lstat

        def uncertain_lease(path):
            if path == lease:
                raise OSError(errno.EIO, 'lease lookup')
            return lstat(path)

        with patch.object(Path, 'lstat', uncertain_lease), self.assertRaisesRegex(OSError, 'lease lookup'):
            self.refresh(candidate)
        self.assertEqual(pin_path.read_bytes(), before)
        self.assertEqual(s.read_json(pin_path), old)

    def test_wrapper_refuses_metadata_changed_after_snapshot_validation(self):
        self.snapshot(age=25, activate=True)
        candidate = self.snapshot(age=1, fill=b'y')
        pin = self.private_home / 'db-pin.json'
        original_pin = pin.read_bytes()
        validate = s.validate_snapshot

        def change_after_validation(store, snapshot, *args, **kwargs):
            checked = validate(store, snapshot, *args, **kwargs)
            if snapshot == candidate['snapshot']:
                path = checked[0] / 'db/metadata.json'
                path.chmod(0o644)
                path.write_bytes(r.encode({'Version': 2, 'UpdatedAt': self.now.isoformat()}))
                path.chmod(0o444)
            return checked

        with patch.object(s, 'validate_snapshot', side_effect=change_after_validation), \
                self.assertRaisesRegex(s.Blocked, 'verified DB metadata changed'):
            self.refresh(candidate)
        self.assertEqual(pin.read_bytes(), original_pin)
        marker, = (self.private_home / 'work').glob('*/update-db/cleanup-state')
        self.assertEqual(marker.read_bytes(), b'UNKNOWN\n')

    def test_wrapper_cannot_pin_snapshot_redirect_after_verified_release(self):
        original = self.snapshot(age=25, activate=True)
        candidate = self.snapshot(age=1, fill=b'y')
        redirect = self.snapshot(age=2, fill=b'z')
        engine = self.update_engine(candidate)
        pin = self.private_home / 'db-pin.json'
        before = pin.read_bytes()

        def runner(mode, store, work, runtime, home, source):
            completed = engine(mode, store, work, runtime, home, source)
            receipt = work / 'update-result.json'
            receipt.write_bytes(r.encode(dict(s.read_json(receipt), snapshot=redirect['snapshot'])))
            return completed

        with self.assertRaisesRegex(s.Blocked, 'verified result changed'):
            self.refresh(candidate, runner=runner)
        self.assertEqual(pin.read_bytes(), before)
        self.assertEqual(s.read_json(pin), original)

    def test_failed_download_releases_owner_lease_then_retry_publishes(self):
        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        old = self.snapshot(age=25, activate=True)
        pin_path = self.private_home / 'db-pin.json'
        before = pin_path.read_bytes()
        source = s.DB_REPOSITORIES[0] + '@' + DIGEST
        updated = (self.now - dt.timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%S') + '.123456789Z'
        metadata = r.encode({'Version': 2, 'UpdatedAt': updated})
        cid = '3' * 64
        def run(mode, store, work, runtime, home, db_source):
            self.assertEqual(db_source, source)
            with ExitStack() as stack:
                r.guard(r.Private(stack, home), mode, store, work, self.manifest, db_source)
            success = runner.call_count == 2
            token = ('5' if success else '4') * 64
            h.acquire_lease(store, token, {'container_name': 'factory-db-' + token[:32]})
            (work / 'updater.cid').write_text(cid + '\n')
            self.put(work / 'updater-verified.json', {'cid': cid})
            self.put(work / 'updater-terminal.json', [
                {'Id': cid, 'State': dict(ENGINE_STATE, ExitCode=0 if success else 17),
                 'Config': {'Labels': {'ai-factory.run': token}}}])
            (work / 'updater-removed').write_text('CONFIRMED\n')
            if success:
                database = store / ('download-' + token) / 'cache/db'
                database.mkdir(parents=True)
                (database / 'trivy.db').write_bytes(b'y' * 300)
                (database / 'metadata.json').write_bytes(metadata)
            receipt = work / 'update-result.json'
            mounts = {'/work': work, '/store': store}
            args = ['--host-work', str(work), '--host-store', str(store), '--token', token,
                    '--db-source', source, '--proof', cid + (':0' if success else ':17')]
            with patch.object(h, 'Path', side_effect=lambda value: mounts.get(value, Path(value))):
                self.assertEqual(h.cli(['publish', *args]), 0)
                if not success:
                    self.assertEqual(s.read_json(receipt), {'status': 'DOWNLOAD_FAILED', 'exit_code': 17,
                                                           'cid': cid, 'owner_token': token, 'terminal': True, 'source': source})
                with redirect_stdout(io.StringIO()) as evidence:
                    self.assertEqual(h.cli(['release', *args]), 0)
                kind, digest = evidence.getvalue().strip().split('|')
                code = 0 if kind == 'update' else 3
            self.assertEqual(code, 0 if success else 3)
            self.terminal(work, code)
            return (code, digest) if code == 0 else code

        runner = Mock(side_effect=run)
        with self.assertRaisesRegex(s.Blocked, 'updater terminal cleanup receipt missing'):
            self.refresh(old, runner=runner)
        self.assertEqual(pin_path.read_bytes(), before)
        self.assertFalse((self.store / '.update-lease').exists())
        self.assertEqual({p.name for p in self.store.iterdir()}, {'owner.json', old['snapshot']})
        pin = self.refresh(old, runner=runner)
        self.assertEqual(pin['UpdatedAt'], updated)
        self.assertEqual((self.store / pin['snapshot'] / 'db/metadata.json').read_bytes(), metadata)
        self.assertEqual(s.read_json(pin_path), pin)
        self.assertFalse((self.store / '.update-lease').exists())
        self.assertEqual(runner.call_count, 2)

    def assert_stale_download_can_retry(self, install_predecessor):
        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        old = self.snapshot(age=25, activate=True) if install_predecessor else None
        pin_path = self.private_home / 'db-pin.json'
        before = pin_path.read_bytes() if old else None
        cid = '3' * 64

        def run(mode, store, work, runtime, home, source):
            with ExitStack() as stack:
                r.guard(r.Private(stack, home), mode, store, work, self.manifest, source)
            retry = runner.call_count == 2
            digest = CHANGED_DIGEST if retry else DIGEST
            self.assertEqual(source, s.DB_REPOSITORIES[0] + '@' + digest)
            token = ('5' if retry else '4') * 64
            name = 'factory-db-' + token[:32]
            h.acquire_lease(store, token, {'container_name': name})
            (work / 'container-intents').write_text(name + '\n')
            (work / 'updater.cid').write_text(cid + '\n')
            self.put(work / 'updater-verified.json', {'cid': cid})
            self.put(work / 'updater-terminal.json', [
                {'Id': cid, 'State': ENGINE_STATE, 'Config': {'Labels': {'ai-factory.run': token}}}])
            (work / 'updater-removed').write_text('CONFIRMED\n')
            database = store / ('download-' + token) / 'cache/db'
            database.mkdir(parents=True)
            (database / 'trivy.db').write_bytes(b'y' * 300)
            updated = (self.now - dt.timedelta(hours=1 if retry else 25)).isoformat()
            self.put(database / 'metadata.json', {'Version': 2, 'UpdatedAt': updated})
            args = ['--host-work', str(work), '--host-store', str(store), '--token', token,
                    '--db-source', source, '--proof', cid + ':0']
            mounts = {'/work': work, '/store': store}
            with patch.object(h, 'Path', side_effect=lambda value: mounts.get(value, Path(value))):
                self.assertEqual(h.cli(['publish', *args]), 0)
                if not retry:
                    self.assertEqual(s.read_json(work / 'update-result.json'), {
                        'status': 'DOWNLOAD_REJECTED', 'exit_code': 0, 'cid': cid,
                        'owner_token': token, 'terminal': True, 'source': source,
                        'reason': 'DB stale or timestamp in future'})
                with redirect_stdout(io.StringIO()) as evidence:
                    self.assertEqual(h.cli(['release', *args]), 0)
                kind, digest = evidence.getvalue().strip().split('|')
                code = 0 if kind == 'update' else 3
            self.assertEqual(code, 0 if retry else 3)
            (work / 'cleanup-state').write_text('CONFIRMED\n')
            self.terminal(work, code)
            return (code, digest) if code == 0 else code

        runner = Mock(side_effect=run)
        registry = Mock(side_effect=[DIGEST, DIGEST, CHANGED_DIGEST, CHANGED_DIGEST])
        with self.assertRaisesRegex(s.Blocked, 'updater terminal cleanup receipt missing'):
            self.refresh(None, runner=runner, registry=registry)
        self.assertEqual(pin_path.read_bytes() if pin_path.exists() else None, before)
        self.assertFalse((self.store / '.update-lease').exists())
        self.assertEqual({p.name for p in self.store.iterdir() if s.SHA.fullmatch(p.name)},
                         {old['snapshot']} if old else set())
        pin = self.refresh(None, runner=runner, registry=registry)
        self.assertEqual(pin['digest'], CHANGED_DIGEST)
        self.assertEqual(s.read_json(pin_path), pin)
        self.assertFalse((self.store / '.update-lease').exists())
        self.assertEqual(runner.call_count, 2)

    def test_stale_first_install_releases_lease_for_changed_digest_retry(self):
        self.assert_stale_download_can_retry(install_predecessor=False)

    def test_stale_same_digest_refresh_releases_lease_for_changed_digest_retry(self):
        self.assert_stale_download_can_retry(install_predecessor=True)

    def test_synced_download_failure_receipt_survives_directory_close_failure(self):
        work = self.root / 'download-failure'
        work.mkdir()
        cid = '3' * 64
        lease = h.acquire_lease(self.store, TOKEN, {'container_name': 'factory-db-' + TOKEN[:32]})
        (work / 'updater.cid').write_text(cid + '\n')
        self.put(work / 'updater-verified.json', {'cid': cid})
        self.put(work / 'updater-terminal.json', [
            {'Id': cid, 'State': dict(ENGINE_STATE, ExitCode=17),
             'Config': {'Labels': {'ai-factory.run': TOKEN}}}])
        (work / 'updater-removed').write_bytes(b'CONFIRMED\n')
        close = os.close
        closed = []

        def fail_directory_close(fd):
            directory = stat.S_ISDIR(os.fstat(fd).st_mode)
            close(fd)
            if directory:
                closed.append(fd)
                raise OSError('fixture receipt directory close failure')

        with patch.object(h.os, 'close', side_effect=fail_directory_close):
            h.complete_update(self.store, work, TOKEN, self.manifest, s.DB_REPOSITORIES[0] + '@' + DIGEST, proof=cid + ':17')
        self.assertEqual(len(closed), 2)
        result = h.release_lease(self.store, TOKEN, work, s.DB_REPOSITORIES[0] + '@' + DIGEST, cid + ':17')
        self.assertEqual(result['status'], 'DOWNLOAD_FAILED')
        self.assertFalse(lease.exists())

    def test_failed_download_retains_lease_without_bound_terminal_removal(self):
        work = self.root / 'failed-update'
        work.mkdir()
        cid = '3' * 64
        h.acquire_lease(self.store, TOKEN, {'container_name': 'factory-db-' + TOKEN[:32]})
        (work / 'updater.cid').write_text(cid + '\n')
        self.put(work / 'updater-verified.json', {'cid': cid})
        for changes, removed, reason in (
                ({}, 'UNKNOWN\n', 'removal unknown'),
                ({'Id': '4' * 64}, 'CONFIRMED\n', r'inspect\.Id'),
                ({'Config': {'Labels': {'ai-factory.run': '4' * 64}}}, 'CONFIRMED\n', r'inspect\.Config\.Labels\.ai-factory\.run'),
                ({'State': dict(ENGINE_STATE, ExitCode=17, Running=True)},
                 'CONFIRMED\n', r'inspect\.State\.Running')):
            with self.subTest(reason=reason):
                terminal = {'Id': cid, 'State': dict(ENGINE_STATE, ExitCode=17),
                            'Config': {'Labels': {'ai-factory.run': TOKEN}}}
                self.put(work / 'updater-terminal.json', [dict(terminal, **changes)])
                (work / 'updater-removed').write_text(removed)
                with self.assertRaisesRegex(s.Blocked, reason):
                    h.complete_update(self.store, work, TOKEN, self.manifest, s.DB_REPOSITORIES[0] + '@' + DIGEST, proof=cid + ':17')
                self.assertFalse((work / 'update-result.json').exists())
                self.assertEqual(h.check_lease(self.store, TOKEN), self.store / '.update-lease')

    def test_updater_created_inspect_must_match_docker_create_cid(self):
        from test_docker_migration_regressions import inspect, service

        work = self.root / 'updater-verify'
        work.mkdir()
        spec = service()
        spec['image'] = s.load_manifest()['engines']['trivy']['image']
        cache = '/host/store/download-' + TOKEN + '/cache'
        source = s.DB_REPOSITORIES[0] + '@' + DIGEST
        spec['command'] = ['fs', '--download-db-only', '--db-repository', source,
                           '--cache-dir', '/cache', '--disable-telemetry']
        spec['volumes'][0].update(source=cache, target='/cache', read_only=False)
        image_id = 'sha256:' + 'f' * 64
        obj = inspect(spec)
        obj.update(Id='4' * 64, Image=image_id, Name='/factory-db-' + TOKEN[:32])
        obj['Config'].update(Labels={'ai-factory.run': TOKEN},
                             Env=['HOME=/tmp', 'TRIVY_DISABLE_TELEMETRY=true'])
        obj['HostConfig'].update(NetworkMode='bridge', LogConfig={'Type': 'local', 'Config': s.LOG_OPTIONS})
        (work / 'updater.cid').write_text('3' * 64 + '\n')
        self.put(work / 'updater.json', {'image': spec['image'], 'command': spec['command'], 'cache': cache})
        self.put(work / 'updater-inspect.json', [obj])
        self.put(work / 'trivy-image.json', [{'Id': image_id, 'Os': 'linux', 'Architecture': 'amd64',
                                             'Size': 1, 'RepoDigests': [spec['image']]}])
        with patch.object(h, 'Path', side_effect=lambda value: work if value == '/work' else Path(value)), \
                patch.object(h, 'budget'):
            with self.assertRaisesRegex(s.Blocked, r'inspect\.Id'):
                h.cli(['update-verify', '--host-work', str(work), '--host-store', '/host/store', '--token', TOKEN, '--db-source', source])
        self.assertFalse((work / 'updater-verified.json').exists())

    def test_malformed_updater_receipt_retains_lease_at_either_exit(self):
        work = self.root / 'receipt-drift'
        work.mkdir()
        cid = '3' * 64
        lease = h.acquire_lease(self.store, TOKEN, {'container_name': 'factory-db-' + TOKEN[:32]})
        source = s.DB_REPOSITORIES[0] + '@' + DIGEST
        database = self.store / ('download-' + TOKEN) / 'cache/db'
        database.mkdir(parents=True)
        (database / 'trivy.db').write_bytes(b'fixture database')
        self.put(database / 'metadata.json', {
            'Version': 2, 'UpdatedAt': (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).isoformat()})
        (work / 'updater.cid').write_text(cid + '\n')
        (work / 'updater-removed').write_text('CONFIRMED\n')
        cases = (({'cid': None}, cid), ({'cid': None}, None), ({}, cid), ({}, None),
                 ({'cid': '4' * 64}, '4' * 64), ({'cid': '3'}, '3'))
        for code in (0, 17):
            for receipt, observed_cid in cases:
                with self.subTest(code=code, receipt=receipt, observed_cid=observed_cid):
                    terminal = {'State': dict(ENGINE_STATE, ExitCode=code),
                                'Config': {'Labels': {'ai-factory.run': TOKEN}}}
                    if observed_cid is not None:
                        terminal['Id'] = observed_cid
                    (work / 'updater-verified.json').unlink(missing_ok=True)
                    (work / 'updater-terminal.json').unlink(missing_ok=True)
                    self.put(work / 'updater-verified.json', receipt)
                    self.put(work / 'updater-terminal.json', [terminal])
                    with self.assertRaisesRegex(s.Blocked, 'verification receipt'):
                        h.complete_update(self.store, work, TOKEN, self.manifest, source, proof=f'{cid}:{code}')
                    self.assertFalse((work / 'update-result.json').exists())
                    with self.assertRaises((s.Blocked, OSError)):
                        h.release_lease(self.store, TOKEN, work, source, f'{cid}:{code}')
                    self.assertEqual(h.check_lease(self.store, TOKEN), lease)
                    self.assertFalse(any(s.SHA.fullmatch(path.name) for path in self.store.iterdir()))

    def test_rfc3339_fraction_precision_and_freshness_boundaries(self):
        same_second = self.now.replace(hour=11)
        for digits, micros, nanos in (('1', 100000, 0), ('12', 120000, 0), ('1234', 123400, 0),
                                      ('12345', 123450, 0), ('1234567', 123456, 700),
                                      ('123456789', 123456, 789)):
            with self.subTest(digits=digits):
                value = '2026-12-14T16:30:00.' + digits + '+05:30'
                self.assertEqual(s.timestamp(value), (same_second.replace(microsecond=micros), nanos))
                pin = self.snapshot(updated=value)
                s.validate_pin(self.store, pin, self.manifest, self.now)
                self.assertTrue(r.fresh(pin, self.manifest, self.now))
        for value in ('2026-12-14T11:00:00.1234567890Z', '2026-12-14T11:00:00.Z',
                      '2026-12-14 11:00:00Z', '2026-12-14T11:00:00+05:60'):
            with self.subTest(invalid=value), self.assertRaisesRegex(s.Blocked, 'invalid DB timestamp'):
                s.timestamp(value)
        for value, valid in (('2026-12-14T12:00:00Z', True),
                             ('2026-12-14T12:00:00.000000001Z', False),
                             ('2026-12-13T12:00:00.000000001Z', True),
                             ('2026-12-13T12:00:00.000000000Z', True),
                             ('2026-12-13T11:59:59.999999999Z', False)):
            with self.subTest(value=value):
                pin = self.snapshot(updated=value)
                self.assertEqual(r.fresh(pin, self.manifest, self.now), valid)
                if valid:
                    s.validate_pin(self.store, pin, self.manifest, self.now)
                else:
                    with self.assertRaisesRegex(s.Blocked, 'stale or timestamp in future'):
                        s.validate_pin(self.store, pin, self.manifest, self.now)
        pin = self.snapshot(updated='2026-12-14T11:00:00.123456789Z')
        with self.assertRaisesRegex(s.Blocked, 'pin timestamp mismatch'):
            s.validate_pin(self.store, dict(pin, UpdatedAt='2026-12-14T11:00:00.123456788Z'),
                           self.manifest, self.now)

    def test_digest_disagreement_keeps_pin_and_skips_updater(self):
        self.snapshot(activate=True)
        before = (self.private_home / 'db-pin.json').read_bytes()
        candidate = self.snapshot(age=0)
        runner = self.update_engine(candidate)
        with self.assertRaisesRegex(s.Blocked, 'registries disagree'):
            self.refresh(candidate, registry=Mock(side_effect=[DIGEST, 'sha256:' + 'b'*64]), runner=runner)
        runner.assert_not_called()
        self.assertEqual((self.private_home / 'db-pin.json').read_bytes(), before)

    def test_db_updatedat_and_one_third_size_boundary(self):
        old = self.snapshot(age=25, size=300, activate=True)
        for age, size in ((26, 300), (25, 300), (1, 199)):
            candidate = self.snapshot(age=age, size=size, fill=b'y')
            with self.assertRaises(s.Blocked):
                self.refresh(candidate)
            self.assertEqual(s.read_json(self.private_home / 'db-pin.json'), old)
        good = self.snapshot(age=1, size=200, fill=b'y')
        self.assertEqual(self.refresh(good), good)
        self.assertEqual(s.read_json(self.private_home / 'db-pin.json'), good)
        different = self.snapshot(age=1, size=210, fill=b'z', digest=CHANGED_DIGEST)
        with self.assertRaisesRegex(s.Blocked, 'UpdatedAt'):
            self.refresh(different)

    def test_first_install_and_identical_reuse_without_advancing_freshness(self):
        pin = self.snapshot(age=1)
        self.assertEqual(self.refresh(pin), pin)
        path = self.private_home / 'db-pin.json'
        before = path.stat().st_mtime_ns
        self.assertEqual(self.refresh(pin), pin)
        self.assertEqual(path.stat().st_mtime_ns, before)
        self.assertEqual(s.read_json(path), pin)

    def test_same_digest_reuses_fresh_pin_but_downloads_when_expired(self):
        pin = self.snapshot(activate=True)
        path = self.private_home / 'db-pin.json'
        before = path.read_bytes()
        candidate = self.snapshot(age=0, fill=b'y')
        runner = self.update_engine(candidate)
        registry = Mock(return_value=DIGEST)
        self.assertEqual(self.refresh(candidate, runner=runner, registry=registry), pin)
        self.assertEqual([call.args for call in registry.call_args_list],
                         [(repo, '2') for repo in s.DB_REPOSITORIES])
        runner.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        self.snapshot(age=25, activate=True)
        self.assertEqual(self.refresh(candidate, runner=runner, registry=registry), candidate)
        runner.assert_called_once()

    def test_ages_refresh_and_failed_expired_refresh(self):
        for age in (23, 24):
            with self.subTest(age=age):
                self.snapshot(age=age, activate=True)
                registry = Mock(side_effect=AssertionError('fresh DB must not use network'))
                self.assertEqual(self.scan(self.scan_engine(), registry=registry), 0)
                registry.assert_not_called()
        old = self.snapshot(age=25, activate=True)
        registry = Mock(side_effect=[DIGEST, 'sha256:' + 'b'*64])
        self.assertEqual(self.scan(self.scan_engine(), registry=registry), 3)
        self.assertEqual(s.read_json(self.private_home / 'db-pin.json'), old)
        candidate = self.snapshot(age=1, fill=b'y')
        scan = self.scan_engine()
        update = self.update_engine(candidate)
        registry = Mock(return_value=DIGEST)
        self.assertEqual(self.scan(lambda mode, *args: (scan if mode == 'scan' else update)(mode, *args),
                                   registry=registry), 0)
        update.assert_called_once()
        self.assertEqual(registry.call_count, 2)

    def test_expired_pin_survives_registry_response_failures(self):
        self.snapshot(age=25, activate=True)
        path = self.private_home / 'db-pin.json'
        old = path.read_bytes()
        host = s.DB_REPOSITORIES[0].split('/')[0]
        token_response = io.BytesIO(b'[]')
        token_response.status = 200
        fields = Message()
        fields['WWW-Authenticate'] = f'Bearer realm="https://{host}/token",service="{host}"'
        challenge = r.urllib.error.HTTPError(
            'https://' + host, 401, 'fixture',
            fields, io.BytesIO())
        incomplete = Mock()
        incomplete.__enter__ = Mock(return_value=incomplete)
        incomplete.__exit__ = Mock(return_value=False)
        incomplete.read.side_effect = http.client.IncompleteRead(b'private-response-fixture', 100)
        for responses, reason in (
                ([challenge, token_response], 'invalid registry token response'),
                ([incomplete], 'registry protocol or transport failure')):
            with self.subTest(reason=reason):
                opener = Mock()
                opener.open.side_effect = responses
                runner = Mock()
                with patch.object(r.urllib.request, 'build_opener', return_value=opener):
                    self.assertEqual(self.scan_command(runner), 3)
                self.assertEqual(opener.open.call_count, len(responses))
                runner.assert_not_called()
                self.assertEqual(path.read_bytes(), old)
                self.assertEqual(self.latest()['code'], 3)
                self.assertEqual(self.latest()['reason'], reason)
                self.assertEqual(list((self.private_home / 'work').iterdir()), [])

    def test_update_refuses_non_integer_terminal_code(self):
        self.snapshot(age=25, activate=True)
        path = self.private_home / 'db-pin.json'
        old = path.read_bytes()
        candidate = self.snapshot()
        for value in (False, 0.0):
            with self.subTest(value=value), patch.object(
                    self, 'terminal', side_effect=lambda work, code: self.put(
                        work / 'result.json', {'exit_code': value, 'status': 'CLEAN', 'cleanup': 'CONFIRMED'})):
                with self.assertRaisesRegex(s.Blocked, 'terminal cleanup receipt missing'):
                    self.refresh(candidate)
                self.assertEqual(path.read_bytes(), old)
                work, = (self.private_home / 'work').glob('*/update-db')
                self.assertEqual((work / 'cleanup-state').read_bytes(), b'UNKNOWN\n')
                work.parent.rename(self.private_home / ('reconciled-' + work.parent.name))
        self.assertEqual(self.refresh(candidate), candidate)

    def test_lock_and_interrupted_pin_switch(self):
        old = self.snapshot(age=2, activate=True)
        candidate = self.snapshot(age=1, fill=b'y', digest=CHANGED_DIGEST)
        with ExitStack() as stack:
            private = r.Private(stack, self.private_home)
            with r.db_lock(private), self.assertRaises(BlockingIOError):
                self.refresh(candidate)
        with patch.object(r.os, 'replace', side_effect=OSError('fixture interrupt')):
            with self.assertRaisesRegex(OSError, 'fixture interrupt'):
                self.refresh(candidate)
        self.assertEqual(s.read_json(self.private_home / 'db-pin.json'), old)
        self.assertFalse(list(self.private_home.glob('.db-pin-*')))
        path = self.private_home / 'db-pin.json'
        replacement = r.encode(dict(old, snapshot='f' * 64))
        write = r.write_at

        def replace_old_after_temp(parent, name, data, mode=0o600):
            write(parent, name, data, mode)
            if name.startswith('.db-pin-'):
                path.write_bytes(replacement)

        with patch.object(r, 'write_at', side_effect=replace_old_after_temp):
            with self.assertRaisesRegex(s.Blocked, 'DB pin changed during update'):
                self.refresh(candidate)
        self.assertEqual(path.read_bytes(), replacement)
        self.assertFalse(list(self.private_home.glob('.db-pin-*')))

    def test_committed_pin_does_not_unlink_consumed_temporary_name(self):
        self.snapshot(age=25, activate=True)
        candidate = self.snapshot(age=1, fill=b'y', digest=CHANGED_DIGEST)
        runner = self.update_engine(candidate)
        update_db = r.update_db
        unlink = os.unlink
        attempted = []

        def unlink_unconsumed(path, *args, **kwargs):
            if os.fsdecode(path).startswith('.db-pin-'):
                attempted.append(path)
                raise OSError('fixture unlink failure after pin switch')
            return unlink(path, *args, **kwargs)

        with patch.object(r.s, 'load_manifest', return_value=self.manifest), patch.object(
                r, 'update_db', side_effect=lambda private, manifest: update_db(
                    private, manifest, registry=Mock(return_value=candidate['digest']),
                    runner=runner, runtime=self.runtime, now=self.now)), patch.object(
                r.os, 'unlink', side_effect=unlink_unconsumed), redirect_stderr(io.StringIO()):
            code = r.main(['update-db'])
        self.assertEqual(s.read_json(self.private_home / 'db-pin.json'), candidate)
        self.assertEqual((code, attempted), (0, []))

    def test_failed_pin_switch_keeps_primary_if_temp_cleanup_fails(self):
        old = self.snapshot(age=25, activate=True)
        replacement = OSError('fixture replace failed')
        with ExitStack() as stack:
            private = r.Private(stack, self.private_home)
            path = self.private_home / 'db-pin.json'
            before = path.read_bytes()
            with patch.object(r.os, 'replace', side_effect=replacement), patch.object(
                    r.os, 'unlink', side_effect=OSError('fixture cleanup failed')):
                with self.assertRaises(OSError) as failure:
                    r.atomic_pin(private, before, dict(old, snapshot='f' * 64))
            self.assertIs(failure.exception, replacement)
            self.assertEqual(path.read_bytes(), before)

    def test_committed_pin_survives_control_handle_close_failure(self):
        self.snapshot(age=25, activate=True)
        candidate = self.snapshot(age=1, fill=b'y', digest=CHANGED_DIGEST)
        path = self.private_home / 'db-pin.json'
        replace = os.replace
        close = os.close
        committed = False
        closed = []

        def switch(source, target, **kwargs):
            nonlocal committed
            replace(source, target, **kwargs)
            if target == 'db-pin.json':
                committed = True

        def fail_after_close(fd):
            info = os.fstat(fd)
            is_control = committed and (stat.S_ISDIR(info.st_mode)
                                        or info.st_ino == (self.private_home / 'update.lock').stat().st_ino)
            close(fd)
            if is_control:
                closed.append(fd)
                raise OSError('fixture control handle close failure')

        with patch.object(r.os, 'replace', side_effect=switch), patch.object(
                r.os, 'close', side_effect=fail_after_close):
            self.assertEqual(self.refresh(candidate), candidate)
        self.assertGreaterEqual(len(closed), 2)
        self.assertEqual(s.read_json(path), candidate)

    def test_future_corrupt_wrong_source_and_rejected_snapshot(self):
        old = self.snapshot(age=1, activate=True)
        candidate = self.snapshot(age=0, size=1, fill=b'y', digest=CHANGED_DIGEST)
        with self.assertRaisesRegex(s.Blocked, 'size dropped'):
            self.refresh(candidate)
        with ExitStack() as stack:
            private = r.Private(stack, self.private_home)
            run, fd = r.create_run(private)
            private.mkdir(('work', run, 'projection'))
            parent = self.private_home / 'work' / run
            work = parent / 'scan'
            r.write_at(fd, 'config.json', r.encode({
                'root': str(parent / 'projection'), 'reports': str(work / 'reports'), 'db_store': str(self.store),
                'db_pin': str(self.private_home / 'db-pin.json'), 'rules_root': str(self.rules),
                'db_snapshot': candidate['snapshot'], 'db_source': s.DB_REPOSITORIES[0] + '@' + CHANGED_DIGEST}))
            with self.assertRaisesRegex(s.Blocked, 'accepted DB pin'):
                r.guard(private, 'scan', parent / 'config.json', work, self.manifest, now=self.now)
            config = s.read_json(parent / 'config.json')
            files = {'a.py': 'a' * 64}
            config.update(schema_version=1, sanitized_inputs_reviewed=True, files=files,
                          map_digest=s.map_digest(files))
            helper_work = self.root / 'helper-work'
            helper_work.mkdir()
            compose = self.root / 'compose-bin'
            compose.write_bytes(b'fixture binary')
            mounts = {'/work': helper_work, '/config': parent / 'config.json',
                      '/pin': self.private_home / 'db-pin.json', '/compose-bin': compose}
            args = ['plan', '--host-work', str(work), '--compose-sha', s.sha(compose)]
            with patch.object(h, 'Path', side_effect=lambda value: mounts.get(value, Path(value))), \
                    patch.object(s, 'load_manifest', return_value=self.manifest):
                for changes in ({}, {'db_snapshot': old['snapshot'], 'db_source': s.DB_REPOSITORIES[1] + '@' + DIGEST}):
                    self.put(mounts['/config'], dict(config, **changes))
                    with self.assertRaisesRegex(s.Blocked, 'accepted DB pin'):
                        h.cli(args)
                    self.assertFalse((helper_work / 'plan.json').exists())
                self.put(mounts['/config'], dict(config, db_snapshot=old['snapshot'],
                                                db_source=s.DB_REPOSITORIES[0] + '@' + DIGEST))
                self.assertEqual(h.cli(args), 0)
                self.assertEqual(s.read_json(helper_work / 'plan.json')['config']['db_snapshot'], old['snapshot'])
            changed = s.read_json(parent / 'config.json')
            changed.update(db_snapshot=old['snapshot'], db_source=s.DB_REPOSITORIES[1] + '@' + DIGEST)
            self.put(parent / 'config.json', changed)
            with self.assertRaisesRegex(s.Blocked, 'accepted DB pin'):
                r.guard(private, 'scan', parent / 'config.json', work, self.manifest, now=self.now)
        future = self.snapshot(age=-1, digest=CHANGED_DIGEST)
        with self.assertRaisesRegex(s.Blocked, 'future'):
            self.refresh(future)
        retained, = (self.private_home / 'work').glob('*/update-db')
        self.assertEqual((retained / 'cleanup-state').read_bytes(), b'UNKNOWN\n')
        retained.parent.rename(self.private_home / ('reconciled-' + retained.parent.name))
        self.put(self.private_home / 'db-pin.json', {})
        with self.assertRaises((s.Blocked, TypeError)):
            self.refresh(old)


class OutputTests(Fixture):
    def test_failed_post_publication_diagnostic_keeps_blocked_result(self):
        with patch.object(s, 'rule_selection', side_effect=s.Blocked('external rules not acquired')), patch.object(
                r.os, 'write', side_effect=OSError('fixture diagnostic failure')) as diagnostic:
            self.assertEqual(self.scan(Mock()), 3)
        diagnostic.assert_called_once_with(2, b'BLOCKED: external rules not acquired\n')
        self.assertEqual(self.latest()['code'], 3)
        self.assertEqual(self.latest()['reason'], 'external rules not acquired')

    def check_args(self, name):
        out = self.project / '.ai-factory/runs' / RUN / 'checks' / name
        return out, dict(zip(r.CHANNEL, (str(out), RUN, name)))

    def test_retained_marker_foreign_wrong_name_nonempty_and_linked_outputs(self):
        repo = r.checkout(self.project)
        out, env = self.check_args('first')
        out.mkdir(parents=True, mode=0o700)
        runs = out.parents[2]
        marker = runs / '.inflight'
        self.put(marker, {'run_id': RUN, 'check': 'first', 'runner_pid': 2**31-1})
        (runs / '.lock').touch(mode=0o600)
        with ExitStack() as stack, self.assertRaises(OSError):
            r.Outputs(stack, repo, RUN, env)
        with ExitStack() as stack, self.assertRaisesRegex(s.Blocked, 'foreign'):
            r.Outputs(stack, repo, RUN, dict(env, AI_FACTORY_CHECK_OUT=str(self.root)))
        other, other_env = self.check_args('other')
        other.mkdir(mode=0o700)
        with ExitStack() as stack, self.assertRaisesRegex(s.Blocked, 'marker mismatch'):
            r.Outputs(stack, repo, RUN, other_env)
        with ExitStack() as stack, self.assertRaisesRegex(s.Blocked, 'partial'):
            r.Outputs(stack, repo, RUN, {'AI_FACTORY_CHECK_OUT': str(out)})
        (out / 'sentinel').write_text('previous output')
        with patch.object(r.Outputs, 'runner_liveness'):
            with ExitStack() as stack, self.assertRaisesRegex(s.Blocked, 'empty'):
                r.Outputs(stack, repo, RUN, env)
            renamed = runs.with_name('old-runs')
            runs.rename(renamed)
            runs.symlink_to(renamed)
            with ExitStack() as stack, self.assertRaises((OSError, ValueError)):
                r.Outputs(stack, repo, RUN, env)
        self.assertEqual((renamed / RUN / 'checks/first/sentinel').read_text(), 'previous output')

    def test_tracked_sentinel_refused(self):
        out, env = self.check_args('tracked')
        out.mkdir(parents=True, mode=0o700)
        sentinel = out / 'result.json'
        sentinel.write_text('tracked sentinel')
        self.git('add', '-f', str(sentinel))
        self.git('commit', '-qm', 'tracked sentinel')
        with ExitStack() as stack, self.assertRaisesRegex(s.Blocked, 'tracked'):
            r.Outputs(stack, r.checkout(self.project), RUN, env)
        self.assertEqual(sentinel.read_text(), 'tracked sentinel')

    def test_result_last_on_second_copy_failure_or_moved_parent(self):
        reports = self.root / 'reports'
        reports.mkdir()
        for name in r.REPORTS:
            self.put(reports / name, {'fixture': PRIVATE_REPORT})
        with ExitStack() as stack:
            out = r.Outputs(stack, r.checkout(self.project), RUN, {})
            directory = self.project / out.relative
            original = r.write_at

            def fail_second(parent, name, data, mode=0o600):
                if name == 'trivy.json':
                    raise OSError('second copy failed')
                return original(parent, name, data, mode)

            with patch.object(r, 'write_at', side_effect=fail_second), self.assertRaisesRegex(OSError, 'second copy'):
                out.copy_reports(reports)
            self.assertTrue((directory / 'semgrep.json').is_file())
            self.assertFalse((directory / 'result.json').exists())
            directory.parent.rename(directory.parent.with_name('moved'))
            with self.assertRaises(OSError):
                out.publish({'code': 0})

    def test_ignore_exception_at_publication_refuses_result(self):
        with ExitStack() as stack:
            out = r.Outputs(stack, r.checkout(self.project), RUN, {})
            (self.project / '.git/info/exclude').write_text('')
            with self.assertRaisesRegex(s.Blocked, 'not ignored'):
                out.publish({'code': 0})
        self.assertFalse((self.project / out.relative / 'result.json').exists())

    def test_git_marker_added_to_held_output_blocks_copy_and_publication(self):
        reports = self.root / 'reports'
        reports.mkdir()
        for name in r.REPORTS:
            self.put(reports / name, {'fixture': PRIVATE_REPORT})
        with ExitStack() as stack:
            out = r.Outputs(stack, r.checkout(self.project), RUN, {})
            directory = self.project / out.relative
            marker = directory / '.git'
            marker.symlink_to('missing')
            with self.assertRaisesRegex(s.Blocked, 'nested Git'):
                out.copy_reports(reports)
            self.assertEqual(list(directory.iterdir()), [marker])
            marker.unlink()
            out.copy_reports(reports)

            write_file = r.write_file

            def add_marker(fd, data, mode):
                write_file(fd, data, mode)
                marker.touch()

            with patch.object(r, 'write_file', side_effect=add_marker):
                with self.assertRaisesRegex(s.Blocked, 'nested Git'):
                    out.publish({'code': 0})
            self.assertEqual({path.name for path in directory.iterdir()}, {*r.REPORTS, '.git'})

    def test_publication_rechecks_held_git_directory_after_temp_write(self):
        with ExitStack() as stack:
            out = r.Outputs(stack, r.checkout(self.project), RUN, {})
            directory = self.project / out.relative
            response = subprocess.CompletedProcess([], 0, b'/other/git-directory\n', b'')
            with self.mock_git_directory(directory, response):
                with self.assertRaisesRegex(s.Blocked, 'nested Git directory'):
                    out.copy_reports(self.root / 'unused')
            write_file = r.write_file

            def change_discovery_after_write(fd, data, mode):
                write_file(fd, data, mode)
                stack.enter_context(self.mock_git_directory(directory, response))

            with patch.object(r, 'write_file', side_effect=change_discovery_after_write):
                with self.assertRaisesRegex(s.Blocked, 'nested Git directory'):
                    out.publish({'code': 0})
            self.assertEqual(list(directory.iterdir()), [])

    def test_publication_failures_leave_no_success_result(self):
        self.snapshot(activate=True)
        write_file = r.write_file
        fdopen = os.fdopen

        for code in (0, 1):
            for phase in ('flush', 'sync', 'close'):
                with self.subTest(code=code, phase=phase):
                    def fail():
                        raise OSError('fixture final ' + phase)

                    def faulty_fdopen(*args):
                        stream = fdopen(*args)
                        wrapped = MagicMock(wraps=stream)
                        wrapped.__enter__.return_value = wrapped

                        def flush():
                            stream.flush()
                            if phase == 'flush':
                                fail()

                        def close(*exc):
                            stream.__exit__(*exc)
                            if phase == 'close':
                                fail()

                        wrapped.flush.side_effect = flush
                        wrapped.__exit__.side_effect = close
                        return wrapped

                    def write(fd, data, mode):
                        if not data.startswith(f'{{"code":{code},'.encode()):
                            return write_file(fd, data, mode)
                        with ExitStack() as faults:
                            if phase == 'sync':
                                faults.enter_context(patch.object(r.os, 'fsync', side_effect=lambda fd: fail()))
                            else:
                                faults.enter_context(patch.object(r.os, 'fdopen', side_effect=faulty_fdopen))
                            return write_file(fd, data, mode)

                    scans = self.project / '.ai-factory/scans'
                    before = set(scans.glob('*'))
                    with patch.object(r, 'write_file', side_effect=write):
                        self.assertEqual(self.scan_command(self.scan_engine(code)), 3)
                    output, = set(scans.iterdir()) - before
                    self.assertEqual({path.name for path in output.iterdir()}, set(r.REPORTS))

    def test_publication_rechecks_names_and_keeps_existing_result(self):
        with ExitStack() as stack:
            out = r.Outputs(stack, r.checkout(self.project), RUN, {})
            directory = self.project / out.relative
            write_file = r.write_file

            def unignore(fd, data, mode):
                write_file(fd, data, mode)
                (self.project / '.git/info/exclude').write_text('')

            with patch.object(r, 'write_file', side_effect=unignore):
                with self.assertRaisesRegex(s.Blocked, 'not ignored'):
                    out.publish({'code': 0})
            self.assertEqual(list(directory.iterdir()), [])
            (self.project / '.git/info/exclude').write_text('/.ai-factory/\n')
            sentinel = directory / 'result.json'

            def create_result(fd, data, mode):
                write_file(fd, data, mode)
                sentinel.write_bytes(b'existing result')

            with patch.object(r, 'write_file', side_effect=create_result):
                with self.assertRaises(FileExistsError):
                    out.publish({'code': 0})
            self.assertEqual(sentinel.read_bytes(), b'existing result')
            self.assertEqual(list(directory.iterdir()), [sentinel])

    def test_failed_report_copy_removes_run_and_withholds_result(self):
        self.snapshot(activate=True)
        write_at = r.write_at

        def fail_second(parent, name, data, mode=0o600):
            if name == 'trivy.json':
                raise OSError('fixture second copy failure')
            write_at(parent, name, data, mode)

        with patch.object(r, 'write_at', side_effect=fail_second):
            self.assertEqual(self.scan_command(self.scan_engine()), 3)
        output, = (self.project / '.ai-factory/scans').iterdir()
        self.assertEqual({path.name for path in output.iterdir()}, {'semgrep.json'})
        self.assertEqual(list((self.private_home / 'work').iterdir()), [])

    def test_run_removal_failure_prevents_success_result(self):
        self.snapshot(activate=True)
        for code in (0, 1):
            with self.subTest(code=code):
                def fail_cleanup(private, run):
                    output = self.project / '.ai-factory/scans' / run
                    self.assertTrue(all((output / name).is_file() for name in r.REPORTS))
                    self.assertFalse((output / 'result.json').exists())
                    self.assertTrue((private.path / 'work' / run / 'projection').is_dir())
                    raise OSError('private fixture detail')

                with patch.object(r, 'cleanup_run', side_effect=fail_cleanup) as removal:
                    self.assertEqual(self.scan(self.scan_engine(code)), 2)
                    removal.assert_called_once()
                self.assertEqual(self.latest()['code'], 2)
                self.assertEqual(self.latest()['reason'], 'private run removal failed')
                retained, = (self.private_home / 'work').iterdir()
                retained.rename(self.private_home / ('reconciled-' + retained.name))

    def test_checkout_and_exclusions_rechecked_after_cleanup(self):
        self.snapshot(activate=True)
        head = self.git('rev-parse', 'HEAD').decode()
        cleanup = r.cleanup_run
        for scenario, expected, reason in (
                ('unchanged', 0, None), ('exclusions', 3, 'scan exclusions changed'),
                ('probe', 3, 'fixture failed checkout probe'), ('commit', 3, 'HEAD changed')):
            with self.subTest(scenario=scenario), ExitStack() as faults:
                exclusion = self.project / '.ai-factory/scan-exclude.json'

                def finish_cleanup(private, run):
                    if scenario == 'exclusions':
                        self.put(exclusion, {'schema': 1, 'paths': {'a.py': 'new approval'}})
                        faults.callback(exclusion.unlink)
                    elif scenario == 'commit':
                        (self.project / 'a.py').write_text('x = 2\n')
                        self.commit()
                    cleanup(private, run)
                    if scenario == 'probe':
                        faults.enter_context(patch.object(r, 'clean_head',
                                             side_effect=OSError('fixture failed checkout probe')))

                with patch.object(r, 'cleanup_run', side_effect=finish_cleanup) as removal:
                    self.assertEqual(self.scan_command(self.scan_engine()), expected)
                removal.assert_called_once()
                result = self.latest()
                self.assertEqual(result['code'], expected)
                self.assertEqual(result['head'], head)
                self.assertEqual(result.get('reason'), reason)
                self.assertEqual(self.git('status', '--porcelain'), b'')
                self.assertEqual(self.git('rev-parse', 'HEAD').decode() == head, scenario != 'commit')

    def test_native_result_publication_has_no_link_or_unlink(self):
        with ExitStack() as stack:
            out = r.Outputs(stack, r.checkout(self.project), RUN, {})
            directory = self.project / out.relative
            probe = directory / 'probe'
            probe.touch()
            if not r.rename_noreplace(out.fd, 'probe', 'renamed-probe'):
                self.skipTest('exclusive rename is unsupported on the temporary project volume')
            (directory / 'renamed-probe').unlink()
            with patch.object(r.os, 'link') as link, patch.object(r.os, 'unlink') as unlink:
                out.publish({'code': 0})
            link.assert_not_called()
            unlink.assert_not_called()
            result = directory / 'result.json'
            self.assertEqual(list(directory.iterdir()), [result])
            self.assertEqual(s.read_json(result), {'code': 0})

    def test_fallback_result_publication_is_exclusive_and_single_link(self):
        with ExitStack() as stack:
            out = r.Outputs(stack, r.checkout(self.project), RUN, {})
            directory = self.project / out.relative
            with patch.object(r, 'rename_noreplace', return_value=False):
                out.publish({'code': 0})
                with self.assertRaises(FileExistsError):
                    out.publish({'code': 1})
            result = directory / 'result.json'
            self.assertEqual(list(directory.iterdir()), [result])
            self.assertEqual(s.read_json(result), {'code': 0})

    def test_strict_result_reader_rejects_two_links(self):
        with ExitStack() as stack:
            out = r.Outputs(stack, r.checkout(self.project), RUN, {})
            directory = self.project / out.relative
            result = directory / 'result.json'
            self.put(result, {'code': 0})
            self.assertEqual(s.read_json(result), {'code': 0})
            result_alias = directory / '.result-fixture'
            os.link(result, result_alias)
            self.assertEqual(result.stat().st_nlink, 2)
            with self.assertRaisesRegex(s.Blocked, 'regular non-hardlinked file required'):
                s.read_json(result)
            result_alias.unlink()
            self.assertEqual(s.read_json(result), {'code': 0})

    def test_recovery_refuses_bad_runner_pid_and_accepts_legacy_marker(self):
        out, _ = self.check_args('first')
        out.mkdir(parents=True)
        marker = out.parents[2] / '.inflight'
        legacy = {'run_id': RUN, 'check': 'first', 'pgid': 2**31 - 1}
        command = [sys.executable, '-I', '-B', str(ROOT / 'tools/check_run.py'),
                   '--project', str(self.project), '--resolve-inflight']
        for pid in (False, 0, -1, 2**31, '123'):
            with self.subTest(pid=pid):
                self.put(marker, dict(legacy, runner_pid=pid))
                completed = subprocess.run(command, capture_output=True, timeout=10)
                self.assertEqual(completed.returncode, 2, completed)
                self.assertTrue(marker.is_file())
        for valid in (legacy, dict(legacy, runner_pid=os.getpid())):
            self.put(marker, valid)
            completed = subprocess.run(command, capture_output=True, timeout=10)
            self.assertEqual(completed.returncode, 0, completed)
            self.assertFalse(marker.exists())

    def test_c4b_refuses_nested_git_control_and_runs_before_handoff(self):
        control = self.project / '.ai-factory'
        runs = control / 'runs'
        runs.mkdir(parents=True)
        child_marker = self.root / 'launched'
        self.put(control / 'checks.json', {'schema': 1, 'checks': [{
            'name': 'clean', 'argv': [sys.executable, '-I', '-B', '-c',
                                     'import pathlib,sys; pathlib.Path(sys.argv[1]).touch()',
                                     str(child_marker)],
        }]})
        command = [sys.executable, '-I', '-B', str(ROOT / 'tools/check_run.py'),
                   '--project', str(self.project), '--json']
        for nested in (control, runs):
            with self.subTest(nested=nested):
                self.git('init', '-q', project=nested)
                before = self.inventory(control)
                try:
                    completed = subprocess.run(command, capture_output=True, timeout=20)
                    self.assertEqual(completed.returncode, 2, completed.stdout.decode())
                    record = json.loads(completed.stdout)
                    self.assertIn('nested Git', record['reasons'][0])
                    self.assertFalse(child_marker.exists())
                    self.assertEqual(self.inventory(control), before)
                finally:
                    shutil.rmtree(nested / '.git')

    def test_c4b_refuses_markerless_git_control_and_runs_before_handoff(self):
        control = self.project / '.ai-factory'
        runs = control / 'runs'
        control.mkdir()
        child_marker = self.root / 'launched'
        (self.project / 'tokenize.ts').write_text('const fixture = 1;\n')
        self.commit()
        self.put(control / 'scan-exclude.json',
                 {'schema': 1, 'paths': {'tokenize.ts': 'owner fixture approval'}})
        self.put(control / 'checks.json', {'schema': 1, 'checks': [{
            'name': 'clean', 'argv': [sys.executable, '-I', '-B', '-c',
                                     'import pathlib,sys; pathlib.Path(sys.argv[1]).touch()',
                                     str(child_marker)],
        }]})
        command = [sys.executable, '-I', '-B', str(ROOT / 'tools/check_run.py'),
                   '--project', str(self.project), '--json']
        for directory, tracked in ((runs, ()), (control, ('checks.json', 'scan-exclude.json'))):
            with self.subTest(directory=directory.relative_to(self.project)):
                self.markerless_checkout(directory, *tracked)
                before = self.inventory(control)
                try:
                    completed = subprocess.run(command, capture_output=True, timeout=20)
                    self.assertEqual(completed.returncode, 2, completed.stdout.decode())
                    self.assertIn('nested Git directory', json.loads(completed.stdout)['reasons'][0])
                    self.assertFalse(child_marker.exists())
                    self.assertEqual(list(control.rglob('result.json')), [])
                    self.assertEqual(self.inventory(control), before)
                finally:
                    child_marker.unlink(missing_ok=True)
                    if directory == runs:
                        shutil.rmtree(runs)

    def test_c4b_requires_project_git_identity_before_handoff(self):
        control = self.project / '.ai-factory'
        runs = control / 'runs'
        runs.mkdir(parents=True)
        self.put(control / 'checks.json', {'schema': 1, 'checks': [{
            'name': 'clean', 'argv': [sys.executable, '-I', '-B', '-c', 'pass'],
        }]})
        main = runpy.run_path(str(ROOT / 'tools/check_run.py'))['main']
        for boundary in (control, runs):
            for code in (0, 128):
                with self.subTest(boundary=boundary, probe_exit=code):
                    before = self.inventory(control)
                    response = subprocess.CompletedProcess(
                        [], code, b'/other/git-directory\n' if code == 0 else b'', b'')
                    with self.mock_git_directory(boundary, response), redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(main(['--project', str(self.project), '--json']), 2)
                    reason = json.loads(output.getvalue())['reasons'][0]
                    self.assertIn('nested Git directory' if code == 0 else 'git rev-parse failed', reason)
                    self.assertEqual(self.inventory(control), before)

    def test_c4b_two_checks_repeat_and_private_report_absent_from_evidence(self):
        control = self.project / '.ai-factory'
        control.mkdir()
        child = self.root / 'check.py'
        child.write_text('''
import os
from pathlib import Path
import sys
from contextlib import ExitStack
sys.path.insert(0, sys.argv[1])
import security_scan as scanner
with ExitStack() as stack:
    name = os.environ['AI_FACTORY_CHECK_NAME']
    output = scanner.Outputs(stack, scanner.checkout(str(Path.cwd())),
                             os.environ['AI_FACTORY_CHECK_RUN'], os.environ)
    output.copy_reports(Path(sys.argv[2]))
    output.publish({'code': int(name == 'finding')})
raise SystemExit(int(name == 'finding'))
''')
        reports = self.root / 'reports'
        reports.mkdir()
        for name in r.REPORTS:
            self.put(reports / name, {'fixture': PRIVATE_REPORT})
        checks = [{'name': name, 'argv': [sys.executable, '-I', '-B', str(child), str(RUNTIME), str(reports)]}
                  for name in ('clean', 'finding')]
        self.put(control / 'checks.json', {'schema': 1, 'checks': checks})
        runs = set()
        for _ in range(2):
            command = [sys.executable, '-I', '-B', str(ROOT / 'tools/check_run.py'),
                       '--project', str(self.project), '--json']
            completed = subprocess.run(command, capture_output=True, timeout=20)
            self.assertEqual(completed.returncode, 1, completed.stdout.decode())
            record = json.loads(completed.stdout)
            self.assertEqual([item['exit_code'] for item in record['checks']], [0, 1])
            self.assertNotIn(PRIVATE_REPORT, completed.stdout.decode())
            folder = self.project / record['run_directory']
            runs.add(folder)
            for name, code in (('clean', 0), ('finding', 1)):
                output = folder / 'checks' / name
                self.assertEqual(s.read_json(output / 'result.json')['code'], code)
                self.assertEqual(output.stat().st_mode & 0o777, 0o700)
                self.assertEqual((output / 'semgrep.json').stat().st_mode & 0o777, 0o600)
            for artifact in (folder / 'run.json', *folder.glob('*.log')):
                self.assertNotIn(PRIVATE_REPORT, artifact.read_text())
        self.assertEqual(len(runs), 2)
        self.assertEqual(self.git('status', '--porcelain'), b'')


class CodesTests(Fixture):
    def scanner_cli(self, args, expected, *, env=None, driver=None, unbuffered=False,
                    broken_stream=None, stdout_mode=None):
        command = [sys.executable, '-I', '-B', *(['-u'] if unbuffered else [])]
        command += ['-c', driver, str(RUNTIME)] if driver else [str(RUNTIME / 'security_scan.py')]
        streams = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if stdout_mode == 'absent':
            command = ['/bin/sh', '-c', 'exec 1>&-; exec "$@"', 'fixture', *command]
        with ExitStack() as stack:
            if broken_stream:
                reader, writer = os.pipe()
                os.close(reader)
                stack.callback(os.close, writer)
                streams[broken_stream] = writer
            if stdout_mode in ('full', 'empty-nonblocking'):
                reader, writer = os.pipe()
                incoming = stack.enter_context(os.fdopen(reader, 'rb'))
                filler = bytearray()
                try:
                    os.set_blocking(writer, False)
                    if stdout_mode == 'full':
                        for size in (4096, 1):
                            while True:
                                try:
                                    count = os.write(writer, b'x' * size)
                                except BlockingIOError:
                                    break
                                filler.extend(b'x' * count)
                        self.assertTrue(filler)
                    streams['stdout'] = writer
                    completed = subprocess.run(command + args, env=env, timeout=10, **streams)
                finally:
                    os.close(writer)
                self.assertEqual(incoming.read(), filler)
            else:
                completed = subprocess.run(command + args, env=env, timeout=10, **streams)
        self.assertEqual(completed.returncode, expected, (unbuffered, completed))
        output = (completed.stdout or b'') + (completed.stderr or b'')
        self.assertNotIn(b'Traceback', output)
        self.assertNotIn(PRIVATE_REPORT.encode(), output)
        return completed

    def test_nonblocking_stdout_refuses_before_clone_and_healthy_delivers_exact_bytes(self):
        approved = {'url': UPSTREAM, 'revision': REVISION}
        self.put(self.private_home / 'settings.json', {'rules_acquisition': {
            **approved, 'owner_confirmed': approved,
        }})
        marker = self.root / 'clone-called'
        driver = '''
from functools import partial
from pathlib import Path
import sys
sys.path.insert(0, sys.argv.pop(1))
import security_scan as scanner
marker = Path(sys.argv.pop(1))
def clone(url, revision, destination):
    destination.mkdir()
    marker.write_text(str(destination))
scanner.rules_fetch = partial(scanner.rules_fetch, clone=clone)
raise SystemExit(scanner.main())
'''
        for unbuffered in (False, True):
            for mode in ('full', 'empty-nonblocking', 'absent', None):
                with self.subTest(unbuffered=unbuffered, stdout_mode=mode):
                    marker.unlink(missing_ok=True)
                    result = self.scanner_cli([str(marker), 'rules-fetch'], 3 if mode else 0,
                                              driver=driver, unbuffered=unbuffered, stdout_mode=mode)
                    if mode:
                        self.assertFalse(marker.exists())
                    else:
                        self.assertEqual(result.stdout, r.encode({'upstream': UPSTREAM, 'revision': REVISION})
                                         + r.encode({'private_review': marker.read_text()}))

    def test_help_requires_blocking_stdout_present_at_startup(self):
        help_bytes = self.scanner_cli(['--help'], 0).stdout
        self.assertTrue(help_bytes.startswith(b'usage: security_scan.py '))
        for unbuffered in (False, True):
            with self.subTest(unbuffered=unbuffered):
                for mode in ('full', 'empty-nonblocking', 'absent'):
                    self.scanner_cli(['--help'], 3, unbuffered=unbuffered, stdout_mode=mode)
                result = self.scanner_cli(['--help'], 0, unbuffered=unbuffered)
                self.assertEqual(result.stdout, help_bytes)

    def test_byte_delivery_checks_short_zero_and_would_block_writes(self):
        driver = '''
import errno
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv.pop(1))
import security_scan as scanner
mode = sys.argv.pop(1)
scanner.guard = lambda *args, **kwargs: Path('/fixture/root')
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
raise SystemExit(scanner.main())
'''
        args = ['_guard', 'scan', 'config', 'work', 'socket', 'compose', 'sha256']
        for mode, code, output in (('short', 0, b'/fixture/root\n'), ('zero', 3, b'/fi'),
                                   ('would-block', 3, b'/fi')):
            with self.subTest(mode=mode):
                result = self.scanner_cli([mode, *args], code, driver=driver)
                self.assertEqual(result.stdout, output)

    def test_closed_stderr_partial_runner_channel_is_blocked_without_result(self):
        env = {name: value for name, value in os.environ.items() if name not in r.CHANNEL}
        env['AI_FACTORY_CHECK_NAME'] = 'one'
        for unbuffered in (False, True):
            with self.subTest(unbuffered=unbuffered):
                self.scanner_cli(['scan', '--project', str(self.project)], 3, env=env,
                                 broken_stream='stderr', unbuffered=unbuffered)
                self.assertFalse(list(self.project.rglob('result.json')))

    def test_closed_stderr_preserves_pending_rules_result(self):
        env = {name: value for name, value in os.environ.items() if name not in r.CHANNEL}
        scans = self.project / '.ai-factory/scans'
        for index, unbuffered in enumerate((False, True), start=1):
            with self.subTest(unbuffered=unbuffered):
                self.scanner_cli(['scan', '--project', str(self.project)], 3, env=env,
                                 broken_stream='stderr', unbuffered=unbuffered)
                results = list(scans.glob('*/result.json'))
                self.assertEqual(len(results), index)
                for path in results:
                    result = s.read_json(path)
                    self.assertEqual(result['code'], 3)
                    self.assertEqual(result['reason'], 'external rules not acquired')

    def test_closed_stderr_preserves_rules_fetch_refusal(self):
        self.put(self.private_home / 'settings.json', {})
        for unbuffered in (False, True):
            with self.subTest(unbuffered=unbuffered):
                self.scanner_cli(['rules-fetch'], 3, broken_stream='stderr', unbuffered=unbuffered)
                self.assertFalse((self.private_home / 'work').exists())

    def test_closed_stdout_refuses_required_output(self):
        self.put(self.private_home / 'settings.json', {'rules_acquisition': {
            'url': UPSTREAM, 'revision': REVISION,
        }})
        for args in (['--help'], ['rules-fetch']):
            for unbuffered in (False, True):
                with self.subTest(args=args, unbuffered=unbuffered):
                    self.scanner_cli(args, 3, broken_stream='stdout', unbuffered=unbuffered)
                    self.assertFalse((self.private_home / 'work').exists())

    def test_closed_stdout_cannot_deliver_guard_root(self):
        driver = '''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
import security_scan as scanner
scanner.guard = lambda *args, **kwargs: Path('/fixture/root')
raise SystemExit(scanner.main())
'''
        for unbuffered in (False, True):
            with self.subTest(unbuffered=unbuffered):
                args = ['_guard', 'scan', 'config', 'work', 'socket', 'compose', 'sha256']
                self.scanner_cli(args, 3, driver=driver, broken_stream='stdout', unbuffered=unbuffered)

    def test_lost_stdout_cannot_deliver_private_review_path(self):
        self.put(self.private_home / 'settings.json', {'rules_acquisition': {
            'url': UPSTREAM, 'revision': REVISION,
            'owner_confirmed': {'url': UPSTREAM, 'revision': REVISION},
        }})
        driver = '''
from functools import partial
import os
import sys
sys.path.insert(0, sys.argv.pop(1))
import security_scan as scanner
def clone(url, revision, destination):
    destination.mkdir()
    os.close(1)
scanner.rules_fetch = partial(scanner.rules_fetch, clone=clone)
raise SystemExit(scanner.main())
'''
        for unbuffered in (False, True):
            with self.subTest(unbuffered=unbuffered):
                result = self.scanner_cli(['rules-fetch'], 3, driver=driver, unbuffered=unbuffered)
                self.assertEqual(json.loads(result.stdout), {'upstream': UPSTREAM, 'revision': REVISION})

    def test_malformed_marker_and_settings_exit_three_without_traceback(self):
        output = self.project / '.ai-factory/runs' / RUN / 'checks/first'
        output.mkdir(parents=True, mode=0o700)
        self.put(output.parents[2] / '.inflight', [])
        self.scanner_cli(['scan', '--project', str(self.project)], 3,
                         env=dict(os.environ, **dict(zip(r.CHANNEL, (str(output), RUN, 'first')))))
        self.assertEqual(list(output.iterdir()), [])
        settings_path = self.private_home / 'settings.json'
        for settings in ([], {'rules_acquisition': []}):
            self.put(settings_path, settings)
            self.scanner_cli(['rules-fetch', '--verify'], 3)
        self.assertFalse((self.private_home / 'work').exists())

    def test_malformed_update_result_and_snapshot_metadata_exit_three(self):
        pin = self.snapshot(activate=True)
        driver = '''
import hashlib
import sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
import security_scan as scanner
from functools import partial
original = scanner.update_db
def runner(mode, store, work, runtime, home, source):
    work.mkdir()
    (work / 'result.json').write_text('{"exit_code":0,"status":"CLEAN","cleanup":"CONFIRMED"}')
    malformed = b'[]'
    (work / 'update-result.json').write_bytes(malformed)
    return 0, hashlib.sha256(malformed).hexdigest(), True
scanner.update_db = partial(original, registry=lambda *_: 'sha256:' + 'a' * 64,
                            runner=runner, runtime=('fixture',) * 3)
raise SystemExit(scanner.main())
'''
        pin_path = self.private_home / 'db-pin.json'
        pin_path.unlink()
        self.scanner_cli(['update-db'], 3, driver=driver)
        self.assertFalse(pin_path.exists())
        retained, = (self.private_home / 'work').glob('*/update-db')
        self.assertEqual((retained / 'cleanup-state').read_bytes(), b'UNKNOWN\n')
        retained.parent.rename(self.private_home / ('reconciled-' + retained.parent.name))
        self.put(pin_path, pin)
        snapshot = self.store / pin['snapshot']
        metadata = snapshot / 'snapshot.json'
        original = s.read_json(metadata)
        for invalid in ([], dict(original, files=['db/trivy.db', 'db/metadata.json'])):
            metadata.chmod(0o600)
            self.put(metadata, invalid)
            metadata.chmod(0o444)
            self.scanner_cli(['update-db'], 3)
            self.assertEqual(s.read_json(pin_path), pin)
        metadata.chmod(0o600)
        path = snapshot / 'db/metadata.json'
        snapshot.chmod(0o700)
        (snapshot / 'db').chmod(0o700)
        db_bytes = r.encode([])
        files = dict(original['files'], **{'db/metadata.json': self.hash(db_bytes)})
        self.put(metadata, dict(original, files=files))
        path.chmod(0o600)
        path.write_bytes(db_bytes)
        for entry in (metadata, path, snapshot / 'db', snapshot):
            entry.chmod(0o555 if entry.is_dir() else 0o444)
        identity = self.hash(json.dumps(files, sort_keys=True).encode())
        snapshot.rename(self.store / identity)
        self.put(pin_path, dict(pin, snapshot=identity))
        self.scanner_cli(['update-db'], 3)
        self.assertEqual(s.read_json(pin_path)['snapshot'], identity)

    def test_unexpected_command_failure_is_sanitized_exit_two(self):
        driver = '''
import sys
sys.path.insert(0, sys.argv.pop(1))
import security_scan as scanner
def fail(*args):
    raise RuntimeError('SYNTHETIC_PRIVATE_REPORT_975a1ce')
scanner.update_db = fail
raise SystemExit(scanner.main())
'''
        completed = self.scanner_cli(['update-db'], 2, driver=driver)
        self.assertEqual(completed.stderr, b'ERROR: scanner failed\n')
        for unbuffered in (False, True):
            with self.subTest(unbuffered=unbuffered):
                self.scanner_cli(['update-db'], 2, driver=driver,
                                 broken_stream='stderr', unbuffered=unbuffered)

    def test_child_codes_missing_receipt_and_uncertain_cleanup(self):
        self.snapshot(activate=True)
        for code in (0, 1, 2, 3):
            with self.subTest(code=code):
                self.assertEqual(self.scan(self.scan_engine(code)), code)
                self.assertEqual(self.latest()['code'], code)
        self.assertEqual(self.scan(self.scan_engine(0, receipt=False)), 2)
        self.assertEqual(self.scan(self.scan_engine(1, cleanup=False)), 2)
        self.assertTrue(list((self.private_home / 'work').glob('*/scan/container-intents')))
        runner = self.scan_engine()
        self.assertEqual(self.scan(runner), 3)
        runner.assert_not_called()
        self.assertIn('reconcile retained exact container names', self.latest()['reason'])
        retained = list((self.private_home / 'work').glob('*/scan/container-intents'))
        for intent in retained:
            # Resolve the normal lookup control before running the fault case.
            (intent.parent / 'cleanup-state').write_bytes(b'CONFIRMED\n')
            retry = self.scan_engine()
            self.assertEqual(self.scan(retry), 3)
            retry.assert_not_called()
            run = intent.parent.parent
            run.rename(self.private_home / ('reconciled-' + run.name))
        real_lstat = Path.lstat
        real_exists = Path.exists
        failed = []

        def fail_lookup(path, caller):
            if path.name == 'scan' and caller is r.scan.__code__ and not failed:
                failed.append(path)
                raise OSError(errno.EIO, 'scan work lookup')
            return real_lstat(path)

        def collapsed_lookup(path):
            if sys._getframe(1).f_code is r.scan.__code__:
                try:
                    return fail_lookup(path, r.scan.__code__) is not None
                except OSError:
                    return False
            return real_exists(path)

        failed_runner = self.scan_engine(2, cleanup=False)
        with patch.object(Path, 'lstat', lambda path: fail_lookup(path, sys._getframe(1).f_code)), \
                patch.object(Path, 'exists', collapsed_lookup):
            code = self.scan(failed_runner)
        self.assertEqual(len(failed), 1)
        failed_runner.assert_called_once()
        self.assertEqual((failed[0] / 'container-intents').read_text(),
                         'factory-scan-' + 'a' * 32 + '-semgrep\n')
        self.assertEqual(code, 3)
        runner = self.scan_engine()
        self.assertEqual(self.scan(runner), 3)
        runner.assert_not_called()
        self.assertIn('reconcile retained exact container names', self.latest()['reason'])

    def test_scan_refuses_non_integer_terminal_code(self):
        self.snapshot(activate=True)
        for code in (0, 1):
            for value in (bool(code), float(code)):
                with self.subTest(code=code, value=value), patch.object(
                        self, 'terminal', side_effect=lambda work, code: self.put(
                            work / 'result.json', {'exit_code': value, 'cleanup': 'CONFIRMED',
                                                   'status': ('CLEAN', 'FINDINGS')[code]})):
                    self.assertEqual(self.scan(self.scan_engine(code)), 2)
                    self.assertEqual(self.latest()['code'], 2)
                    retained, = (self.private_home / 'work').iterdir()
                    retained.rename(self.private_home / ('reconciled-' + retained.name))

    def test_reports_exact_limit_over_limit_and_malformed(self):
        work = self.root / 'work-fixture'
        (work / 'reports').mkdir(parents=True)
        self.put(work / 'semgrep-terminal.json', [{'Id': '3'*64, 'Config': {'Labels': {'ai-factory.run': TOKEN}}, 'State': ENGINE_STATE}])
        path = work / 'reports/semgrep.json'
        raw = r.encode({'results': [], 'errors': [], 'paths': {'scanned': ['a.py']}})
        for data, expected in ((raw.ljust(s.MAX_FILE), 'CLEAN'), (raw.ljust(s.MAX_FILE + 1), 'BLOCKED'),
                               (b'invalid JSON', 'ERROR'),
                               (b'{"results":[],"errors":[],"paths":{"scanned":["a.py"]},"bad":NaN}', 'ERROR')):
            path.write_bytes(data)
            status = h.runtime_result('semgrep', '3'*64, work, {'a.py': 'b'*64}, TOKEN)['status']
            self.assertEqual(status, expected)
        self.put(work / 'semgrep-terminal.json', [{'Id': '3'*64, 'Config': {'Labels': {'ai-factory.run': TOKEN}}, 'State': dict(ENGINE_STATE, ExitCode=1)}])
        path.write_bytes(raw.ljust(s.MAX_FILE + 1))
        self.assertEqual(h.runtime_result('semgrep', '3'*64, work, {'a.py': 'b'*64}, TOKEN)['status'], 'BLOCKED')
        path.unlink()
        self.assertEqual(h.runtime_result('semgrep', '3'*64, work, {'a.py': 'b'*64}, TOKEN)['status'], 'ERROR')

    def test_wrapper_keeps_work_when_child_cannot_confirm_cleanup(self):
        self.snapshot(activate=True)
        engine = self.scan_engine(3)

        def runner(mode, config, work, runtime, home):
            engine(mode, config, work, runtime, home)
            (work / 'cleanup-state').write_bytes(b'CONFIRMED\n')
            return 3, None, False

        self.assertEqual(self.scan(runner), 3)
        marker, = (self.private_home / 'work').glob('*/scan/cleanup-state')
        self.assertEqual(marker.read_bytes(), b'UNKNOWN\n')

    def test_wrapper_refuses_changed_report_before_copy(self):
        self.snapshot(activate=True)
        engine = self.scan_engine()

        def runner(mode, config, work, runtime, home):
            completed = engine(mode, config, work, runtime, home)
            path = work / 'reports/semgrep.json'
            path.write_bytes(r.encode({'results': [{'check_id': 'late-finding'}]}))
            return completed

        self.assertEqual(self.scan(runner), 3)
        paths = sorted((self.project / '.ai-factory/scans').iterdir())
        self.assertEqual({p.name for p in paths[-1].iterdir()}, {'result.json'})
        self.assertIn('classified report changed', self.latest()['reason'])
        marker, = (self.private_home / 'work').glob('*/scan/cleanup-state')
        self.assertEqual(marker.read_bytes(), b'UNKNOWN\n')

    def test_wrapper_timeout_and_term_never_pass(self):
        process = Mock()
        slots = {}
        def set_handler(number, callback):
            slots[number] = callback
            return None

        def interrupted(**kwargs):
            slots[r.signal.SIGTERM](r.signal.SIGTERM, None)
            return b'', b''

        with patch.object(r.subprocess, 'Popen') as popen, patch.object(r.signal, 'signal', side_effect=set_handler):
            popen.return_value.__enter__.return_value = process
            process.communicate.side_effect = interrupted
            process.returncode = 0
            self.assertEqual(r.run_container('scan', self.root / 'cfg', self.root / 'run',
                                             self.runtime, self.private_home), (2, None, False))
            process.send_signal.assert_called_once_with(r.signal.SIGTERM)
            process.communicate.side_effect = subprocess.TimeoutExpired('fixture', 0)
            process.wait.return_value = 0
            self.assertEqual(r.run_container('scan', self.root / 'cfg', self.root / 'run',
                                             self.runtime, self.private_home), (2, None, False))
            process.terminate.assert_called_once()

    def test_database_expiry_during_scan(self):
        self.snapshot(age=24, activate=True)
        actual = s.validate_pin
        def validate(store, pin, manifest, now=None, **kwargs):
            if validate.calls:
                now = self.now + dt.timedelta(seconds=1)
            if not kwargs.get('allow_expired') and validate.count_fresh == 2:
                validate.calls = True
                now = self.now + dt.timedelta(seconds=1)
            if not kwargs.get('allow_expired'):
                validate.count_fresh += 1
            return actual(store, pin, manifest, now, **kwargs)
        validate.calls = False
        validate.count_fresh = 0
        with patch.object(s, 'validate_pin', side_effect=validate):
            self.assertEqual(self.scan(self.scan_engine()), 3)
        self.assertIn('stale', self.latest()['reason'])
