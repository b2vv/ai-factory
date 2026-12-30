"""The scanner package in the repository: with the core's check runner, in both exports, and in place of the old component.

The package's own tests live inside it. These need the core as well, so they stay in the core and are not shipped with
the package. An exported core has no package folder and skips them.
"""
from contextlib import redirect_stdout
import re
import signal
import time
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(os.environ.get('AI_FACTORY_SOURCE') or ROOT)  # the checkout; ROOT may be the runner's view of the core
PRESENT = (SOURCE / 'packages/scanners/release-manifest.json').is_file()
sys.path.insert(0, str(ROOT / 'tools'))
import bootstrap_host as host  # noqa: E402
import export_release  # noqa: E402
import host_detect  # noqa: E402
from package_view import package_view  # noqa: E402
kit = host.kit

RUN = '20261214T000000000000Z-0123456789abcdef'
PRIVATE_REPORT = 'PRIVATE_REPORT_975a1ce'
if PRESENT:
    _holder = tempfile.TemporaryDirectory(prefix='af-scanner-package-')
    PACKAGE = package_view(SOURCE, Path(os.path.realpath(_holder.name)), 'scanners')
    GO = PACKAGE / 'runtime/factory-scan'


sys.path.insert(0, str(Path(__file__).resolve().parent))
from scanner_lab import Fixture, git_env, invoke, launcher, prepare  # noqa: E402


needs_package = unittest.skipUnless(PRESENT, 'the scanner package is not in this tree')


@needs_package
class CheckRunner(Fixture):
    """The core's check runner starts the packaged scanner and keeps its output private."""

    def test_recovery_refuses_bad_runner_pid_and_accepts_legacy_marker(self):
        out = self.project / '.ai-factory/runs' / RUN / 'checks/first'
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
        child = """
import json, os, re, sys
from pathlib import Path
if sys.argv[1] in ("rules", "update-db"): raise SystemExit(0)
run, name, out = [os.environ['AI_FACTORY_CHECK_' + k] for k in ('RUN','NAME','OUT')]
assert re.fullmatch(sys.argv[1], run) and re.fullmatch(sys.argv[2], name)
folder = Path(out)
assert folder == Path.cwd() / '.ai-factory/runs' / run / 'checks' / name and not list(folder.iterdir())
code = int(name == 'finding')
os.umask(0o077)
(folder / 'semgrep.json').write_text(json.dumps({'private': SENTINEL}))
(folder / 'result.json').write_text(json.dumps({'schema': 2, 'code': code}))
raise SystemExit(code)
""".replace("SENTINEL", repr(PRIVATE_REPORT)).encode()
        patterns = re.findall(r'MustCompile\("([^"]+)"\).MatchString\((?:id|name)\)', (GO / 'project.go').read_text())
        self.assertEqual(len(patterns), 2)
        package = shutil.copytree(PACKAGE, self.root / 'scanners')
        home = self.root / 'private'
        env = patch.dict(os.environ, SCANNER_HOME=str(home))
        env.start()
        self.addCleanup(env.stop)
        prepare(self, package, home, child)
        checks = [{'name': name, 'argv': [*launcher(package), *patterns]}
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
                self.assertEqual(kit.read_json(output / 'result.json')['code'], code)
                self.assertEqual(output.stat().st_mode & 0o777, 0o700)
                self.assertEqual((output / 'semgrep.json').stat().st_mode & 0o777, 0o600)
            for artifact in (folder / 'run.json', *folder.glob('*.log')):
                self.assertNotIn(PRIVATE_REPORT, artifact.read_text())
        self.assertEqual(len(runs), 2)
        self.assertEqual(self.git('status', '--porcelain'), b'')


@needs_package
class WholeTree(Fixture):
    def test_selected_external_content_absent_from_tracked_tree_and_clean_exports(self):
        pins = kit.read_json(GO / "inputs.json")
        forbidden = set(pins["files"].values()) | set(pins["notices"].values())
        forbidden.remove(pins["files"]["baseline.yaml"])
        self.assertEqual(len(pins["files"]), 543)

        def clean(paths):
            for path in paths:
                if path.is_file() and not path.is_symlink():
                    self.assertNotIn(kit.digest(path.read_bytes()), forbidden, f'selected bytes in {path.name}')
        source = self.root / 'source-export'
        forbidden.add(kit.digest(b"synthetic"))
        probe = self.root / "probe"
        probe.write_bytes(b"synthetic")
        with self.assertRaises(AssertionError):
            clean([probe])
        forbidden.remove(kit.digest(b"synthetic"))
        tracked = subprocess.run(['git', 'ls-files', '-z'], cwd=SOURCE, env=git_env(),
                                 capture_output=True, check=True).stdout.split(b'\0')
        for name in map(os.fsdecode, filter(None, tracked)):
            if (SOURCE / name).is_file():
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SOURCE / name, source / name)

        entries = kit.read_json(PACKAGE / 'release-manifest.json')['files']
        for path in [SOURCE / 'Makefile', SOURCE / '.env.example', SOURCE / 'tests/packages/scanner_lab.py',
                     SOURCE / 'tests/packaging/test_make.py', *(SOURCE / 'packages/scanners' / e['path'] for e in entries)]:
            copy = source / path.relative_to(SOURCE)
            if path.is_file() and not copy.exists():
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, copy)
        (source / '.env').write_text('KIT=/local/only\n')
        clean(source.rglob('*'))
        for package in (None, 'scanners'):
            output = self.root / f'clean-export-{package}'
            exported = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'tools/export_release.py'), '--root', str(source), '--destination',
                 str(output), *(['--package', package] if package else [])], capture_output=True, timeout=60)
            self.assertEqual(exported.returncode, 0, exported.stderr.decode() + exported.stdout.decode())
            clean(output.rglob('*'))
            self.assertFalse((output / 'Makefile').exists())
            self.assertFalse((output / '.env.example').exists())
            self.assertFalse((output / '.env').exists())
            self.assertFalse((output / 'runtime/scanners').exists())
            self.assertEqual((output / 'factory-scan').exists(), package == 'scanners')
            self.assertEqual((output / 'runtime/factory-scan').exists(), package == 'scanners')
            self.assertEqual((output / export_release.SHARED).exists(), package is None)
        manifest = source / 'release-manifest.json'
        data = kit.read_json(manifest)
        data['files'].append({'path': 'Makefile'})
        original = manifest.read_bytes()
        manifest.write_bytes(kit.encode(data))
        with self.assertRaisesRegex(ValueError, 'Makefile'):
            export_release.inventory(source)
        manifest.write_bytes(original)
        (source / 'sub').mkdir()
        (source / 'sub/Makefile').touch()
        with self.assertRaises(ValueError):
            export_release.inventory(source)


def synthetic(folder, manifest, path, component):
    file = folder / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b'{}')
    manifest['files'].append({'path': path, 'component': component, 'sha256': kit.digest(file.read_bytes())})
    (folder / 'release-manifest.json').write_bytes(kit.encode(manifest))
    (folder / 'checksums.sha256').write_text(''.join(
        f'{kit.digest((folder / n).read_bytes())}  {n}\n' for n in [*(r['path'] for r in manifest['files']), 'release-manifest.json']))


@needs_package
class Migration(unittest.TestCase):
    """A kit that still has the `scanners` component moves to the package, in a temporary home."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.kit, self.package = self.home / 'factory', self.home / 'factory-packages/scanners'
        self.new = package_view(SOURCE, self.home / 'release-new')
        self.old = shutil.copytree(self.new, self.home / 'release-old')
        manifest = json.loads((self.old / 'release-manifest.json').read_text())
        manifest['components']['scanners'] = {'required': False, 'dependencies': ['core']}
        self.moved = ['runtime/scanners/config.example.json']
        synthetic(self.old, manifest, self.moved[0], 'scanners')
        self.private = self.home / 'scanner-home'; self.private.mkdir(mode=0o700)
        (self.private / 'settings.json').write_text('{"kept": true}')

    def cli(self, action, root, *args):
        done = subprocess.run([sys.executable, '-I', '-B', str(self.new / 'tools/kit.py'), action, '--root', str(root),
                               *map(str, args)], capture_output=True, text=True, timeout=120)
        return done.returncode, json.loads(done.stdout)

    def run_cli(self, action, root, *args):
        code, plan = self.cli(action, root, *args)
        self.assertEqual((code, plan['status']), (0, 'PLANNED'), plan)
        code, out = self.cli(action, root, *args, '--execute', '--exclusive-window', '--plan-id', plan['plan_id'])
        self.assertEqual(code, 0, out)
        return out['transaction']

    def files(self, root):
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*')
                if p.is_file() and kit.STATE not in p.relative_to(root).parts}

    def test_old_kit_moves_to_the_package_and_can_go_back(self):
        self.run_cli('install', self.kit, '--package', self.old, '--component', 'scanners')
        before = self.files(self.kit)
        self.assertTrue(set(self.moved) <= set(before))
        step = kit.package_step('scanners')
        self.assertIn('--package scanners', step)
        # Bootstrap and the setup table name the step; the plain command does not know the component any more.
        self.assertNotIn('scanners', host.selection(self.kit))
        args = SimpleNamespace(home=self.home, kit=self.kit, source=self.new, agents=None, apply=False, preview_id=None,
                               exclusive_window=False, python=sys.executable)
        with patch.object(host, 'preflight', lambda a: ([], 'installed')), patch.object(host, 'collect_inputs', lambda a: {}), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(host.phase1(args), 0)
        self.assertEqual(json.loads(output.getvalue())['packages'], [step])
        survey = host_detect.Survey(self.home, self.kit, [], None)
        survey.kit()
        self.assertIn(step, survey.rows[0]['reason'])
        code, refused = self.cli('update', self.kit, '--package', self.new, '--component', 'scanners')
        self.assertEqual((code, refused['reason'].split(':')[0]), (1, 'COMPONENT_IS_A_PACKAGE'))
        # An edited scanner file stops the update that would remove it.
        edited = self.kit / 'runtime/scanners/config.example.json'
        original = edited.read_bytes(); edited.write_bytes(original + b' ')
        code, refused = self.cli('update', self.kit, '--package', self.new)
        self.assertEqual((code, refused['status']), (1, 'BLOCKED'), refused)
        self.assertEqual(edited.read_bytes(), original + b' ')
        edited.write_bytes(original)

        first = self.run_cli('install', self.package, '--package', PACKAGE)
        self.assertEqual(self.files(self.kit), before)
        installed = self.files(self.package)
        self.assertEqual(installed, self.files(PACKAGE))
        self.assertNotIn(export_release.SHARED, installed)

        updated = self.run_cli('update', self.kit, '--package', self.new)
        self.assertEqual(self.files(self.kit).keys() & set(self.moved), set())
        self.assertEqual(kit.current(self.kit)['components'], ['core'])
        self.assertEqual(host.package_steps(self.kit), {})
        self.assertEqual(self.files(self.package), installed)

        self.run_cli('rollback', self.kit, '--transaction', updated)
        self.assertEqual(self.files(self.kit), before)
        self.assertEqual(self.files(self.package), installed)
        self.run_cli('rollback', self.package, '--transaction', first)
        self.assertEqual(self.files(self.package), {})
        self.assertEqual(self.files(self.private), {'settings.json': b'{"kept": true}'})

    def test_package_rollback(self):
        old = self.home / 'old-scanners'
        old.mkdir()
        manifest = kit.read_json(PACKAGE / 'release-manifest.json')
        manifest.update(version='1.0.0', files=[])
        synthetic(old, manifest, self.moved[0], 'scanners')
        self.run_cli('install', self.package, '--package', old)
        before = self.files(self.package)
        tx = self.run_cli('update', self.package, '--package', PACKAGE)
        self.assertEqual(self.files(self.package), self.files(PACKAGE))
        self.run_cli('rollback', self.package, '--transaction', tx)
        self.assertEqual(self.files(self.package), before)
        self.assertEqual(self.files(self.private), {'settings.json': b'{"kept": true}'})

    def test_protect_both_roots(self):
        self.run_cli('install', self.package, '--package', PACKAGE)
        self.kit.mkdir(mode=0o700)
        alias = self.home / 'alias'
        alias.symlink_to(self.kit)
        for path in (self.kit, self.kit / 'inside', alias / 'inner', self.package.parent,
                     self.package, self.package.parent / 'storage', self.home):
            before = Fixture.inventory(self.home)
            result = invoke(self.package, path, 'install', '--socket', '/sock', '--compose', '/compose')
            self.assertEqual(result.returncode, 3, result)
            self.assertEqual(Fixture.inventory(self.home), before)
        self.kit.rmdir()
        project = self.home / 'project'
        project.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=project, env=git_env(), check=True)
        prepare(self, self.package, self.home / 'private', b'''
if sys.argv[1] == 'scan':
    import subprocess
    print(subprocess.check_output(['git','-C',sys.argv[3],'rev-parse','--show-toplevel']).decode().strip())
''')
        result = invoke(self.package, self.home / 'private', 'scan', '--project', project)
        self.assertEqual(result.stdout.strip(), str(project), result)


@needs_package
class Launcher(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.package = shutil.copytree(PACKAGE, self.root / 'copy')
        self.home = self.root / 'private'
        self.binary = self.home / 'bin/factory-scan'
        self.record = self.home / 'bin/build.json'
        self.settings = self.home / 'settings.json'
        self.started = self.root / 'started'

    def call(self, code, *args):
        result = invoke(self.package, self.home, *args)
        self.assertEqual(result.returncode, code, result)
        self.assertNotIn('Traceback', result.stderr)
        if code == 3:
            self.assertTrue('install' in result.stderr or 'repeat without --' in result.stderr, result.stderr)
            self.assertFalse(self.started.exists())
        return result

    def prepare(self):
        prepare(self, self.package, self.home, b'''
from pathlib import Path
root = Path(os.environ['SCANNER_HOME']).parent
if sys.argv[1] in ('rules', 'update-db'):
    print('running', sys.argv[1])
    with (root / 'steps').open('a') as log:
        print(*sys.argv[1:], file=log)
    if (root / 'wait').exists():
        import signal,time
        def stop(*args):
            time.sleep(2)
            (root / 'clean').touch()
            sys.exit(2)
        signal.signal(signal.SIGINT, stop)
        (root / 'ready').touch()
        time.sleep(15)
    raise SystemExit(int((root / sys.argv[1]).exists()))
if sys.argv[1]=='scan':
    Path(os.environ['SCANNER_HOME']).parent.joinpath('started').touch()
    raise SystemExit(1)
''')

    def test_install_twice_and_failed_rebuild(self):
        for args in (('--wrong',), ('--socket',)):
            message = self.call(3, 'install', *args).stderr
            self.assertRegex(message, r'\ABLOCKED .*' + args[0] + r'.*\n\Z')
        self.assertIn('--socket', self.call(3, 'install').stderr)
        self.assertFalse(self.home.exists())
        self.prepare()
        calls = self.root / 'calls'
        rows = [json.loads(row) for row in calls.read_text().splitlines()]
        self.assertEqual([row[0] for row in rows].count('pull'), 4)
        self.assertTrue(any(row[0] == 'pull' and 'osv-scanner:' in row[-1] for row in rows))
        self.assertEqual(self.home.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.binary.stat().st_mode & 0o777, 0o700)
        settings = self.settings.read_bytes()+b'  '
        self.settings.write_bytes(settings)
        before = self.binary.read_bytes(), self.record.read_bytes()
        calls.write_text('')
        output = self.call(0, 'install').stdout
        self.assertLess(output.index('build already done'), output.index('running rules'))
        self.assertLess(output.index('rules done'), output.index('running update-db'))
        self.assertEqual([json.loads(line)[0] for line in calls.read_text().splitlines()], ['info','image','image','image'])
        src = self.package / 'runtime/factory-scan'
        (src / '.DS_Store').touch()
        (src / 'rules/.DS_Store').touch()
        self.assertIn('build already done', self.call(0, 'install').stdout)
        self.assertEqual((self.root / 'steps').read_text().splitlines(), ['rules', 'update-db --if-needed'] * 3)
        with (src / 'main.go').open('a') as out:
            out.write('// change')
        self.call(3, 'scan')
        for problem in ('fail','empty','link'):
            marker = self.root/problem
            marker.touch()
            self.call(3, 'install')
            marker.unlink()
            self.assertEqual(before, (self.binary.read_bytes(), self.record.read_bytes()))
            self.assertEqual(self.settings.read_bytes(), settings)

    def test_install_guards(self):
        self.assertIn('SCANNER_HOME', invoke(self.package, self.package / 'sub', 'install').stderr)
        self.home.mkdir(mode=0o755)
        self.home.chmod(0o755)
        self.assertIn('private home', self.call(3, 'install').stderr)
        self.home.rmdir()
        self.home.symlink_to(self.root)
        self.assertIn('invalid home', self.call(3, 'install').stderr)
        self.home.unlink()
        (self.root / '.git').mkdir()
        reason = invoke(self.package, self.home, 'install').stderr
        self.assertIn('SCANNER_HOME', reason)
        self.assertNotIn('repeat', reason)
        (self.root / '.git').rmdir()
        self.home.mkdir(mode=0o700)
        (self.home / 'bin').symlink_to(self.root)
        self.assertIn('unsafe bin', self.call(3, 'install').stderr)
        (self.home / 'bin').unlink()
        self.prepare()
        for key in ('socket', 'compose', 'docker'):
            reason = self.call(3, 'install', '--'+key, '/wrong').stderr
            self.assertIn(str(self.settings), reason)
            self.assertIn('move ' + str(self.settings) + ' aside', reason)
            self.assertIn('without --' + key, reason)
        original = self.settings.read_bytes()
        for key in ('compose', 'socket'):
            cfg = json.loads(original)
            del cfg[key]
            self.settings.write_bytes(kit.encode(cfg))
            self.assertIn(key, self.call(3, 'install').stderr)
        self.settings.write_text('[]')
        self.assertIn('JSON object', self.call(3, 'install').stderr)
        self.settings.write_bytes(original)
        for step in ('rules', 'update-db'):
            marker = self.root / step
            marker.touch()
            (self.root / 'steps').write_text('')
            self.call(3, 'install')
            self.assertEqual((self.root / 'steps').read_text().splitlines()[-1].split()[0], step)
            marker.unlink()

    def test_install_cleanup_and_info(self):
        self.prepare()
        old = self.binary.parent / 'tmpOld'
        old.mkdir()
        (old / 'nested').mkdir()
        (old / 'nested' / 'partial').touch()
        os.utime(old, (1, 1))
        new = self.binary.parent / 'tmpNew'
        new.mkdir()
        for value in (None, ''):
            self.settings.write_bytes(kit.encode(dict(json.loads(self.settings.read_bytes()), docker=value)))
            self.call(0, 'install')
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.settings.write_bytes(kit.encode(dict(json.loads(self.settings.read_bytes()), docker=str(self.root / 'docker'))))
        for problem in ('daemon', 'arch'):
            (self.root / problem).touch()
            self.assertIn(problem, self.call(3, 'install').stderr)
            (self.root / problem).unlink()

    def test_child_cleanup(self):
        self.prepare()
        (self.root / 'wait').touch()
        with subprocess.Popen([*launcher(self.package), 'install'], env=dict(git_env(), SCANNER_HOME=str(self.home)),
                              start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            for _ in range(200):
                if (self.root / 'ready').exists():
                    break
                time.sleep(.025)
            self.assertTrue((self.root / 'ready').exists())
            os.killpg(child.pid, signal.SIGINT)
            self.assertEqual(child.wait(timeout=8), 2)
            self.assertTrue((self.root / 'clean').exists())

    def test_refusals(self):
        self.call(3, 'scan')
        self.prepare()
        data = self.record.read_bytes()
        receipt = json.loads(data)
        for damaged in (b'{', b'null', kit.encode(dict(receipt, target='wrong')), kit.encode(dict(receipt, binary=''))):
            self.record.write_bytes(damaged)
            self.call(3, 'scan')
        self.record.write_bytes(data)
        self.binary.chmod(0o600)
        self.call(3, 'scan')
        self.binary.chmod(0o700)
        pending = self.package/kit.STATE / 'pending.json'
        pending.parent.mkdir()
        pending.touch()
        self.assertIn('rollback',self.call(3, 'scan').stderr)
        pending.unlink()
        src = self.package / 'runtime/factory-scan/go.mod'
        src.rename(self.root / 'saved')
        src.mkdir()
        self.call(3, 'scan')
        src.rmdir()
        (self.root / 'saved').rename(src)
        self.binary.write_bytes(b'invalid')
        self.call(3, 'scan')
        self.record.write_bytes(kit.encode(dict(receipt, binary=kit.digest(b'invalid'))))
        self.call(3, 'scan')
        self.record.unlink()
        self.call(3, 'scan')

    def test_handoff_and_receipt_inputs(self):
        self.prepare()
        self.call(1, 'scan')
        self.assertTrue(self.started.exists())
        self.started.unlink()
        src = self.package / 'runtime/factory-scan'
        for name in ('.DS_Store.old', '.hidden', 'rules/extra', 'extra.txt'):
            path = src / name
            path.touch()
            self.call(3, 'scan')
            path.unlink()
        script = self.package / 'factory-scan'
        script.write_text(script.read_text().replace('golang@sha256:2', 'golang@sha256:3'))
        self.call(3, 'scan')

    def test_interrupt(self):
        path = self.package / 'factory-scan'
        with patch.object(sys, 'argv', [str(path), 'scan']), patch('platform.machine', side_effect=KeyboardInterrupt), \
                patch.dict(os.environ, SCANNER_HOME=str(self.home)), self.assertRaises(SystemExit) as caught:
            runpy.run_path(str(path))
        self.assertEqual(caught.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
