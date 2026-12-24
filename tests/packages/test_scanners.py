"""The scanner package in the repository: with the core's check runner, in both exports, and in place of the old component.

The package's own tests live inside it. These need the core as well, so they stay in the core and are not shipped with
the package. An exported core has no package folder and skips them.
"""
from contextlib import ExitStack, redirect_stdout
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

Fixture = unittest.TestCase
if PRESENT:
    _holder = tempfile.TemporaryDirectory(prefix='af-scanner-package-')
    PACKAGE = package_view(SOURCE, Path(os.path.realpath(_holder.name)), 'scanners')  # as exported
    sys.path.insert(0, str(PACKAGE / 'tests/scanners'))
    import test_security_scan as base  # noqa: E402
    Fixture = base.Fixture
needs_package = unittest.skipUnless(PRESENT, 'the scanner package is not in this tree')


@needs_package
class CheckRunner(Fixture):
    """The core's check runner starts the packaged scanner and keeps its output private."""

    def test_recovery_refuses_bad_runner_pid_and_accepts_legacy_marker(self):
        out = self.project / '.ai-factory/runs' / base.RUN / 'checks/first'
        out.mkdir(parents=True)
        marker = out.parents[2] / '.inflight'
        legacy = {'run_id': base.RUN, 'check': 'first', 'pgid': 2**31 - 1}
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
        for name in base.r.REPORTS:
            self.put(reports / name, {'fixture': base.PRIVATE_REPORT})
        checks = [{'name': name, 'argv': [sys.executable, '-I', '-B', str(child), str(base.RUNTIME), str(reports)]}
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
            self.assertNotIn(base.PRIVATE_REPORT, completed.stdout.decode())
            folder = self.project / record['run_directory']
            runs.add(folder)
            for name, code in (('clean', 0), ('finding', 1)):
                output = folder / 'checks' / name
                self.assertEqual(base.s.read_json(output / 'result.json')['code'], code)
                self.assertEqual(output.stat().st_mode & 0o777, 0o700)
                self.assertEqual((output / 'semgrep.json').stat().st_mode & 0o777, 0o600)
            for artifact in (folder / 'run.json', *folder.glob('*.log')):
                self.assertNotIn(base.PRIVATE_REPORT, artifact.read_text())
        self.assertEqual(len(runs), 2)
        self.assertEqual(self.git('status', '--porcelain'), b'')


@needs_package
class WholeTree(Fixture):
    def test_selected_external_content_absent_from_tracked_tree_and_clean_exports(self):
        digest = self.manifest['rules']['files']['semgrep-rules/fixture.yaml']

        def clean(paths):
            for path in paths:
                if path.is_file() and not path.is_symlink():
                    self.assertNotEqual(base.s.sha(path), digest, f'selected bytes in {path.name}')
        source = self.root / 'source-export'
        tracked = subprocess.run(['git', 'ls-files', '-z'], cwd=SOURCE, env=base.r.git_env(),
                                 capture_output=True, check=True).stdout.split(b'\0')
        for name in map(os.fsdecode, filter(None, tracked)):
            if (SOURCE / name).is_file():
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SOURCE / name, source / name)
        clean(source.rglob('*'))
        for package in (None, 'scanners'):
            output = self.root / f'clean-export-{package}'
            exported = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'tools/export_release.py'), '--root', str(source), '--destination',
                 str(output), *(['--package', package] if package else [])], capture_output=True, timeout=60)
            self.assertEqual(exported.returncode, 0, exported.stderr.decode() + exported.stdout.decode())
            clean(output.rglob('*'))
            self.assertEqual((output / 'runtime/scanners').exists(), package == 'scanners')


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
        self.moved = [row['path'] for row in json.loads((PACKAGE / 'release-manifest.json').read_text())['files']
                      if row['path'].startswith(('runtime/', 'examples/'))]
        for name in self.moved:
            (self.old / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(PACKAGE / name, self.old / name)
            manifest['files'].append({'path': name, 'component': 'scanners', 'sha256': kit.digest((PACKAGE / name).read_bytes())})
        (self.old / 'release-manifest.json').write_bytes(kit.encode(manifest))
        (self.old / 'checksums.sha256').write_text(''.join(
            f'{kit.digest((self.old / n).read_bytes())}  {n}\n' for n in [*(r['path'] for r in manifest['files']), 'release-manifest.json']))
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
        self.assertEqual(installed[export_release.SHARED], (ROOT / export_release.SHARED).read_bytes())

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

    def test_installed_package_protects_both_roots_and_works_beside_them(self):
        self.run_cli('install', self.package, '--package', PACKAGE)
        # A plain folder in place of the kit: only the package's own place can tell what it is.
        for path in (self.kit, self.kit / 'inner', self.home / 'factory-packages/other', self.home / 'work'):
            path.mkdir(mode=0o700)
        self.package.parent.chmod(0o700); self.package.chmod(0o700)

        def init(home):
            before = sorted(self.home.rglob('*'))
            done = subprocess.run([sys.executable, '-I', '-B', str(self.package / 'runtime/scanners/update_db.py'), 'init-store',
                                   '--execute', '--store', str(home / 'store')], capture_output=True, timeout=30,
                                  env={**os.environ, 'SCANNER_HOME': str(home)})
            return done.returncode, sorted(self.home.rglob('*')) != before
        for refused in (self.kit, self.kit / 'inner', self.package.parent, self.package, self.package.parent / 'other'):
            with self.subTest(refused.name):
                self.assertEqual(init(refused), (3, False))
        for home in (self.home / 'work', self.private):
            with self.subTest(home.name):
                self.assertEqual(init(home), (0, True))
        # The installed copy reads an ordinary project beside the kit with its own copy of the snapshot code.
        project = self.home / 'project'; project.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        for args in (['init', '-q'], ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'x', '--allow-empty']):
            subprocess.run(['git', *args], cwd=project, env=env, check=True, capture_output=True)
        probe = ('import sys; sys.path.insert(0, sys.argv[1]); import security_scan as r; repo = r.checkout(sys.argv[2]); '
                 'print(r.clean_head(repo)); print(type(repo).snapshot.__code__.co_filename)')
        done = subprocess.run([sys.executable, '-I', '-B', '-c', probe, str(self.package / 'runtime/scanners'), str(project)],
                              env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines()[1], str(self.package / 'tools/checkout.py'))


if __name__ == '__main__':
    unittest.main()
