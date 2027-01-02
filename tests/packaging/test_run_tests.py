"""The module map, the choice of modules for a change and the honest result of the test runner."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import run_tests as rt  # noqa: E402

GOOD = 'import unittest\nclass T(unittest.TestCase):\n    def test_one(self): pass\n    def test_two(self): pass\n'


class ModuleMap(unittest.TestCase):
    """tests/modules.json against the real tree."""

    def setUp(self):
        self.plan = rt.load_map(ROOT)
        self.modules = self.plan['modules']
        listed = {row['path'] for row in json.loads((ROOT / rt.MANIFEST).read_text())['files']} | {rt.MANIFEST, rt.CHECKSUMS}
        source = Path(os.environ.get('AI_FACTORY_SOURCE') or ROOT)
        self.source = source
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.views = {**rt.make_views(source, Path(os.path.realpath(tmp.name))), '': ROOT}
        if not (source / 'packages').is_dir():  # an exported core has no package folders
            for module in self.modules.values():
                for entries in module['paths'], module['suites']:
                    entries[:] = [e for e in entries if not rt.split_suite(e)[1].startswith('packages/')]
        for name in ('Makefile', '.env.example'):
            if not (source / '.git').exists():
                self.modules['release']['paths'].remove(name)
            elif (source / name).is_file():
                listed.add(name)
        tracked = rt.names(rt.git(source, 'ls-files', '-z')) if (source / '.git').exists() else set()
        self.paths = listed | {p for p in tracked if (source / p).is_file()}

    def suites_of(self, name):
        return rt.chosen_files(self.views, self.modules[name]['suites'])

    def test_every_path_has_exactly_one_module(self):
        self.assertEqual([], sorted(p for p in self.paths if rt.owner(self.modules, p) is None))
        entries = [p for module in self.modules.values() for p in module['paths']]
        self.assertEqual(len(entries), len(set(entries)), 'one entry in two modules')
        self.assertEqual([], [e for e in entries if not any(rt.covers(e, p) for p in self.paths)], 'entry without a file')

    def test_every_test_file_runs_with_its_own_module(self):
        for path in sorted(self.paths):
            name = Path(path).name
            if not (name.startswith('test_') and name.endswith('.py')) or path.startswith('work/research/'):
                continue  # work/research holds the retired scanner candidate, which is not runnable
            files = self.suites_of(rt.owner(self.modules, path))
            whole = [k for k in files if k[1] == path and files[k] is None]
            self.assertTrue(whole, f'{path} is not a suite of its module')
        if any(p.startswith('packages/') for p in self.modules['storage']['paths']):
            server, = [rt.split_suite(s)[1] for s in self.modules['storage']['suites'] if s.startswith('go:')]
            self.assertIn(Path(server).name, rt.GO_TIMEOUT)
            self.assertEqual(rt.owner(self.modules, server + '/go.mod'), 'storage')
        for suite in ('go:runtime/web-to-md', 'go:runtime/dashboard', 'node:runtime/dashboard'):
            self.assertIn(suite, self.modules[rt.owner(self.modules, suite.split(':')[1] + '/x')]['suites'])

    def test_separate_checks_cover_the_integration_tests(self):
        if not (self.source / 'packages').is_dir():
            self.skipTest('exported core has no packages')
        for name, module in self.modules.items():
            for check in module.get('separate', []):
                for path in check['paths']:
                    target = self.source / path
                    self.assertTrue(target.is_dir() if path.endswith('/') else target.is_file(), path)
                    self.assertEqual(name, rt.owner(self.modules, path), path)
                shell, script = check['command'].split()
                self.assertEqual('bash', shell)
                self.assertIn('-tags integration', (self.source / script).read_text())
        tagged = [p for p in (self.source / 'packages').rglob('*.go')
                  if '//go:build integration' in p.read_text().splitlines()]
        self.assertTrue(tagged)
        for file in tagged:
            path = file.relative_to(self.source).as_posix()
            owner = rt.owner(self.modules, path)
            self.assertIsNotNone(owner, path)
            checks = self.modules[owner].get('separate', [])
            self.assertTrue(any(rt.covers(pattern, path) for check in checks for pattern in check['paths']), path)

    def test_every_named_suite_exists(self):
        rt.chosen_files(self.views, self.plan['always'] + [s for m in self.modules.values() for s in m['suites']])
        for name in self.modules:
            for (_, path), selectors in self.suites_of(name).items():
                for selector in selectors or ():
                    group, _, test = selector.partition('.')
                    body = Path(*rt.locate(self.views, path)).read_text().split(f'\nclass {group}(', 1)[1].split('\nclass ', 1)[0]
                    self.assertIn(f'def {test}(' if test else 'def test_', body, f'{path}::{selector}')
        for pattern in self.plan['alone'] + [p for users in self.plan['needs'].values() for p in users]:
            self.assertTrue(any(rt.covers(pattern, p) for p in self.paths), pattern)

    def test_contract_tests_belong_to_both_sides(self):
        for path, both in {
                'runtime/storage/deploy/capture-bridge/test_sanitizer_parity.py': ('capture', 'storage'),
                'runtime/storage/deploy/codex-capture/test_codex_queue.py': ('capture', 'storage'),
                'tests/projects/test_project_archive.py': ('archive-access', 'storage', 'projects'),
                'tests/collection/test_storage_acceptance.py': ('storage', 'docs'),
                'tests/collection/test_dashboard_publish_rule.py': ('dashboard', 'docs'),
                'tests/collection/test_doc_validation.py': ('checks', 'skills', 'docs'),
                'tests/install/test_capture_update.py': ('installer', 'capture'),
                'tests/bootstrap/test_bootstrap_host.py': ('bootstrap', 'installer', 'release'),
                'tests/projects/test_dashboard_reminder.py': ('dashboard', 'capture'),
                'tests/bootstrap/test_removed_handoff.py': ('bootstrap', 'installer'),
                'tests/projects/test_check_run.py': ('checks', 'installer', 'projects', 'connect', 'capture', 'skills', 'docs'),
                'tests/install/test_packages.py': ('installer', 'release'),
                'tests/bootstrap/test_bootstrap_packages.py': ('bootstrap', 'installer'),
                'tests/packages/test_storage.py': ('storage', 'installer', 'release', 'bootstrap'),
                'tests/packages/test_scanners.py': ('scanners', 'checks', 'release', 'installer', 'bootstrap')}.items():
            for name in both:
                with self.subTest(path=path, module=name):
                    self.assertIn(path, {p for _, p in self.suites_of(name)})


class Tree(unittest.TestCase):
    """A small repository with its own map; the release checks of the real package are replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name)) / 'repo'
        self.logs = self.root.parent / 'logs'
        self.map = {'always': ['t/test_always.py'], 'alone': [], 'needs': {}, 'modules': {
            'one': {'about': 'x', 'paths': ['one/', 't/test_one.py'], 'suites': ['t/test_one.py', 't/test_both.py']},
            'two': {'about': 'x', 'paths': ['two/', 't/test_two.py', 't/test_both.py'], 'suites': ['t/test_two.py', 't/test_both.py']},
            'release': {'about': 'x', 'paths': [rt.MANIFEST, rt.CHECKSUMS, rt.MAP, 't/test_always.py'], 'suites': ['t/test_always.py']}}}
        for name in ('one/a.txt', 'two/b.txt', 'one/kept.txt'):
            self.put(name, name)
        for name in ('always', 'one', 'two', 'both'):
            self.put(f't/test_{name}.py', GOOD)
        self.save()
        self.git('init', '-q', '-b', 'main')
        self.commit()

    def put(self, name, text):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text)

    def save(self, **fields):
        """Write the map and a manifest with a row for every file."""
        self.put(rt.MAP, json.dumps(self.map))
        files = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob('*')
                       if p.is_file() and '.git' not in p.relative_to(self.root).parts)
        self.manifest = {'version': '1', 'files': [
            {'path': n, 'sha256': (self.root / n).read_text(), 'component': 'core'} for n in files
            if n not in (rt.MANIFEST, rt.CHECKSUMS, rt.MAP)] + [{'path': rt.MAP, 'sha256': '-', 'component': 'core'}], **fields}
        self.put(rt.MANIFEST, json.dumps(self.manifest))
        self.put(rt.CHECKSUMS, '-')

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args],
                       check=True, capture_output=True)

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'x')

    def picked(self, base='HEAD'):
        return rt.select(self.root, base)[0]

    def run_main(self, *argv, problems=()):
        out = io.StringIO()
        with patch.object(rt, 'package_problems', return_value=list(problems)), contextlib.redirect_stdout(out), \
                patch.dict(os.environ), patch.object(tempfile, 'tempdir', tempfile.tempdir):
            code = rt.main([*argv] + (['--logs', str(self.logs)] if argv else []), self.root)
        return code, out.getvalue()


class Selection(Tree):
    def test_uncommitted_staged_and_committed_changes(self):
        self.put('one/a.txt', 'edited')
        self.assertEqual(['one'], self.picked())
        self.git('add', '-A')
        self.put('one/a.txt', 'one/a.txt')  # staged, then reverted in the working tree
        self.assertEqual(['one'], self.picked())
        self.git('reset', '-q', '--hard')
        self.git('checkout', '-qb', 'task')
        self.put('two/b.txt', 'edited'); self.commit()
        self.assertEqual(['two'], self.picked('main'))
        self.git('checkout', '-q', 'main')
        self.put('one/a.txt', 'later on main'); self.commit()
        self.git('checkout', '-q', 'task')
        self.assertEqual(['two'], self.picked('main'), 'compared with the merge base, not with the tip')

    def test_untracked_file(self):
        self.put('two/new.txt', 'x')
        self.assertEqual(['two'], self.picked())

    def test_deleted_file(self):
        (self.root / 'one/kept.txt').unlink()
        self.assertEqual(['one'], self.picked())

    def test_deleted_together_with_its_entry(self):
        self.map['modules']['two']['paths'].append('extra.txt'); self.put('extra.txt', 'x'); self.save(); self.commit()
        self.map['modules']['two']['paths'].remove('extra.txt'); (self.root / 'extra.txt').unlink(); self.save()
        self.assertEqual(['release', 'two'], self.picked())

    def test_renamed_file_counts_for_both_modules(self):
        self.git('mv', 'one/kept.txt', 'two/kept.txt')
        self.assertEqual(['one', 'two'], self.picked())

    def test_manifest_rows_select_their_modules_only(self):
        self.manifest['files'][0]['component'] = 'other'
        self.assertEqual('one/a.txt', self.manifest['files'][0]['path'])
        self.put(rt.MANIFEST, json.dumps(self.manifest)); self.put(rt.CHECKSUMS, 'new')
        self.assertEqual(['one'], self.picked())
        self.git('checkout', '-q', '.')
        self.save(version='2')
        self.assertEqual(['release'], self.picked())
        self.git('checkout', '-q', '.')
        self.put(rt.CHECKSUMS, 'new')
        self.assertEqual([], self.picked())

    def test_an_added_or_a_removed_manifest_row_selects_its_module(self):
        rows = self.manifest['files']
        for files, module in ((rows + [{'path': 'two/listed-only.txt'}], 'two'),
                              ([r for r in rows if r['path'] != 'one/a.txt'], 'one')):
            with self.subTest(module=module):
                self.put(rt.MANIFEST, json.dumps({**self.manifest, 'files': files}))
                self.assertEqual([module], self.picked())

    def test_path_without_a_module_is_an_error(self):
        self.put('elsewhere/x.txt', 'x')
        code, out = self.run_main('--changed', 'HEAD')
        self.assertEqual(2, code)
        self.assertIn('no module owns: elsewhere/x.txt', out)
        self.assertIn(rt.MAP, out)

    def test_most_specific_entry_owns_a_path(self):
        modules = {'a': {'paths': ['x/']}, 'b': {'paths': ['x/y/', 'x/one.txt']}}
        self.assertEqual(['a', 'b', 'b', None], [rt.owner(modules, p) for p in ('x/z', 'x/y/z', 'x/one.txt', 'xy')])


class PackageSuites(Tree):
    """A package beside the core: its suites see its own files and tools, not the core's."""

    def setUp(self):
        super().setUp()
        self.folder = 'packages/extra/'
        self.map['modules']['extra'] = {'about': 'x', 'paths': [self.folder], 'suites': [self.folder + 't/']}
        self.save()
        self.put(self.folder + 'data.txt', 'x')
        self.put(self.folder + 't/test_extra.py', 'import os, unittest\nclass T(unittest.TestCase):\n    def test_view(self):\n'
                 '        self.assertEqual(["data.txt", "release-manifest.json", "t"], sorted(os.listdir()))\n')
        self.rows('data.txt', 't/test_extra.py')
        self.commit()

    def rows(self, *names):
        self.put(self.folder + rt.MANIFEST, json.dumps({'files': [{'path': n, 'sha256': '-', 'component': 'extra'} for n in names]}))

    def test_a_package_suite_runs_on_the_view_of_the_package(self):
        self.put(self.folder + 'data.txt', 'edited')
        code, out = self.run_main('--changed', 'HEAD')
        self.assertEqual(0, code, out)
        self.assertIn('Changed modules: extra\n', out)
        self.assertIn(' 1 tests  packages/extra/t/test_extra.py', out)

    def test_a_changed_package_manifest_selects_the_package_only(self):
        self.rows('data.txt')
        self.assertEqual(['extra'], self.picked())

    def test_an_unlisted_file_of_a_package_fails_a_change(self):
        self.put(self.folder + 'new.txt', 'x')
        code, out = self.run_main('--changed', 'HEAD')
        self.assertEqual(1, code)
        self.assertIn('so not tested: packages/extra/new.txt', out)
        self.assertNotIn('packages/extra/data.txt', out)


class Separate(Tree):
    reminder = 'STILL TO RUN before landing, not part of this result: bash check.sh (needs Docker)'

    def setUp(self):
        super().setUp()
        self.map['modules']['one']['separate'] = [
            {'command': 'bash check.sh', 'about': 'needs Docker', 'paths': ['one/a.txt']}]
        self.save()

    def test_changed_paths_include_the_old_name(self):
        self.put('one/kept.txt', 'edited')
        self.assertNotIn('STILL TO RUN', self.run_main('--changed', 'HEAD')[1])
        self.put('one/a.txt', 'edited')
        code, out = self.run_main('--changed', 'HEAD')
        self.assertEqual(0, code, out)
        self.assertEqual(self.reminder, out.splitlines()[-1])
        (self.root / 'one/a.txt').rename(self.root / 'two/moved.txt')
        self.save()
        code, out = self.run_main('--changed', 'HEAD')
        self.assertEqual(0, code, out)
        self.assertEqual(self.reminder, out.splitlines()[-1])

    def test_deleted_file(self):
        (self.root / 'one/a.txt').unlink()
        self.save()
        code, out = self.run_main('--changed', 'HEAD')
        self.assertEqual(0, code, out)
        self.assertEqual(self.reminder, out.splitlines()[-1])

    def test_named_module_preserves_each_result(self):
        for result, expected in (('PASS', 0), ('BLOCKED', 3), ('FAIL', 1)):
            if result == 'BLOCKED':
                self.map['needs'] = {'no-such-tool': ['t/test_one.py']}
                self.save()
            if result == 'FAIL':
                self.put('t/test_one.py', 'import no_such_module\n')
            code, out = self.run_main('--module', 'one', '--module', 'one')
            self.assertEqual(expected, code, out)
            self.assertTrue(out.splitlines()[-2].startswith(result), out)
            self.assertEqual(self.reminder, out.splitlines()[-1])
            self.assertEqual(1, out.count(self.reminder))

    def test_list_shows_the_command_under_its_module(self):
        code, out = self.run_main('--list')
        self.assertEqual(0, code, out)
        self.assertIn('bash check.sh', out.split('two ', 1)[0])


class Run(Tree):
    def test_contract_test_runs_for_either_module_and_once_for_both(self):
        for argv in (['--module', 'one'], ['--module', 'two'], ['--module', 'one', '--module', 'two']):
            code, out = self.run_main(*argv)
            self.assertEqual((0, 1), (code, out.count('  t/test_both.py')), out)
            self.assertIn('  t/test_always.py', out)
        self.assertNotIn('collected but not run', out)

    def test_change_runs_its_module_and_nothing_else(self):
        self.put('one/a.txt', 'edited')
        code, out = self.run_main('--changed', 'HEAD')
        self.assertEqual(0, code, out)
        self.assertIn('Changed modules: one\n', out)
        self.assertNotIn('t/test_two.py', out)
        self.assertIn('PASS: 4 parts, 6 tests', out)

    def test_no_change_and_no_selection_are_not_a_pass(self):
        code, out = self.run_main('--changed', 'HEAD')
        self.assertEqual(2, code)
        self.assertIn('This is not a pass', out)
        for argv in ([], ['--module', 'nope'], ['--changed', 'HEAD', '--module', 'one'], ['--changed', 'no-such-branch']):
            code, out = self.run_main(*argv)
            self.assertEqual(2, code, out)
            self.assertIn('NOT RUN', out)

    def test_untracked_unlisted_file_fails_a_change(self):
        self.put('one/new.txt', 'x')
        code, out = self.run_main('--changed', 'HEAD')
        self.assertEqual(1, code)
        self.assertIn(f'not listed in {rt.MANIFEST}, so not tested: one/new.txt', out)
        self.assertEqual(0, self.run_main('--module', 'one')[0])

    def test_package_problem_fails(self):
        code, out = self.run_main('--module', 'one', problems=['row is wrong'])
        self.assertEqual(1, code)
        self.assertIn('package checks: row is wrong', out)

    def test_failures_errors_and_crashes_fail(self):
        for text, reason in ((GOOD.replace('test_two(self): pass', 'test_two(self): self.fail()'), 'failed: test_one.T.test_two'),
                             (GOOD + '    def test_x(self): import os; os._exit(0)\n', 'ended without a report (exit 0)'),
                             ('import no_such_module\n', 'failed: unittest.loader._FailedTest.test_one'),
                             (GOOD + '    @unittest.expectedFailure\n    def test_x(self): pass\n', 'failed: test_one.T.test_x'),
                             ('x = 1\n', 'no tests found'),
                             (GOOD + '    @classmethod\n    def setUpClass(cls): 1 / 0\n', 'collected but not run: test_one.T.test_one')):
            with self.subTest(reason=reason):
                self.put('t/test_one.py', text)
                code, out = self.run_main('--module', 'one')
                self.assertEqual(1, code, out)
                self.assertIn(reason, out)

    def test_suite_killed_when_the_interpreter_ends_fails(self):
        for end, code in (('os._exit(7)', 7), ('os.kill(os.getpid(), signal.SIGKILL)', -9)):
            with self.subTest(end=end):
                self.put('t/test_one.py', f'import atexit, os, signal\natexit.register(lambda: {end})\n' + GOOD)
                result, out = self.run_main('--module', 'one')
                self.assertEqual(1, result, out)
                self.assertIn(f'FAIL: t/test_one.py: ended with exit code {code}', out)

    def test_blocked_report_with_a_failed_exit_is_a_failure(self):
        report = {'blocked': 'no tool'}
        self.assertEqual(('BLOCKED', ['no tool']), rt.judge(report, 0))
        self.assertEqual(('FAIL', ['ended with exit code 7 after its report', 'no tool']), rt.judge(report, 7))

    def test_failed_test_is_the_only_reason(self):
        self.put('t/test_one.py', GOOD.replace('test_two(self): pass', 'test_two(self): self.fail()'))
        self.assertIn('FAIL: t/test_one.py: failed: test_one.T.test_two\n', self.run_main('--module', 'one')[1])

    def test_failing_script_fails(self):
        self.map['modules']['one']['suites'] = ['script:one/check.py']
        for text, expected in (('', 0), ('raise SystemExit(1)\n', 1)):
            self.put('one/check.py', text); self.save()
            code, out = self.run_main('--module', 'one')
            self.assertEqual(expected, code, out)
            self.assertIn('  one/check.py', out)

    def test_suite_that_runs_alone_is_run(self):
        self.map['alone'] = ['t/test_one.py']
        self.put('t/test_one.py', GOOD.replace('test_two(self): pass', 'test_two(self): self.fail()')); self.save()
        code, out = self.run_main('--module', 'one')
        self.assertEqual(1, code, out)
        self.assertRegex(out, r'FAIL .* 2 tests  t/test_one\.py')

    def tool(self, name, body):
        """A stand-in for a tool, in a folder that is not on PATH."""
        path = self.root.parent / 'tools' / name
        path.parent.mkdir(exist_ok=True)
        path.write_text('#!/bin/sh\n' + body)
        path.chmod(0o755)
        return path

    def go(self, events='', code=0):
        """A stand-in Go toolchain whose test run prints these events and ends with this code."""
        self.put('one/go.mod', 'module x\n\ngo 1.20\n')
        self.map['modules']['one']['suites'] = ['go:one']; self.save()
        listed = json.dumps({'Action': 'output', 'Package': 'x', 'Output': 'TestA\n'})
        lines = '\n'.join(json.dumps({'Package': 'x', **e}) for e in events)
        return str(self.tool('go', f"""case "$*" in
"env GOVERSION") echo go1.30 ;;
"test "*"-list ."*) cat <<'END'
{listed}
END
;;
"test "*) cat <<'END'
{lines}
END
exit {code} ;;
esac
"""))

    def test_failing_go_suite_fails(self):
        started = {'Action': 'run', 'Test': 'TestA'}
        passed, failed = ({'Action': a, 'Test': 'TestA'} for a in ('pass', 'fail'))
        for events, code, reason in (([started, passed], 0, None),
                                     ([started, failed], 1, 'failed: x.TestA'),
                                     ([started, passed, {'Action': 'fail'}], 1, 'failed: package x'),
                                     ([started, passed], 1, 'ended with an error')):
            with self.subTest(reason=reason), patch.dict(os.environ, {'AI_FACTORY_GO': self.go(events, code)}):
                result, out = self.run_main('--module', 'one')
                self.assertEqual(1 if reason else 0, result, out)
                self.assertIn(f'FAIL: go:one: {reason}' if reason else '1 tests  go:one', out)

    def test_failing_node_suite_fails(self):
        self.put('one/ui/a.test.js', ''); self.put('one/node_modules/react/x', '')
        self.map['modules']['one']['suites'] = ['node:one']; self.save()
        for code in (0, 1):
            path = f'{self.tool("node", f"exit {code}").parent}{os.pathsep}{os.environ["PATH"]}'
            with self.subTest(code=code), patch.dict(os.environ, {'PATH': path}):
                result, out = self.run_main('--module', 'one')
                self.assertEqual(code, result, out)
                self.assertIn('1 tests  node:one', out)

    def test_suite_that_needs_go_finds_the_named_toolchain(self):
        self.put('t/test_one.py', 'import shutil, unittest\nclass T(unittest.TestCase):\n'
                 '    @unittest.skipUnless(shutil.which("go"), "Go toolchain unavailable")\n    def test_go(self): pass\n')
        self.map['needs'] = {'go': ['t/test_one.py']}; self.save()
        go = str(self.tool('go', 'exit 0'))
        for value, expected in ((go, 0), ('', 3), (go + '-absent', 3)):
            with self.subTest(value=value), patch.dict(os.environ, {'AI_FACTORY_GO': value, 'PATH': '/usr/bin:/bin'}):
                code, out = self.run_main('--module', 'one')
                self.assertEqual(expected, code, out)
                self.assertEqual(not expected, 'Skipped' not in out, out)

    def test_suite_that_skips_itself_for_its_declared_tool_is_blocked(self):
        self.map['needs'] = {'sh': ['t/test_one.py']}
        for reason, expected in (('Sh/server source absent', 3), ('needs a shell on Linux', 0)):
            self.put('t/test_one.py', GOOD.replace('test_two(self): pass', f'test_two(self): self.skipTest({reason!r})')); self.save()
            code, out = self.run_main('--module', 'one')
            self.assertEqual(expected, code, out)
            self.assertEqual(bool(expected), f'BLOCKED: t/test_one.py: skipped itself: {reason}' in out, out)

    def test_module_cache_of_the_account_is_used_when_home_is_fresh(self):
        account = self.root.parent / 'account'
        own = self.root.parent / 'own'
        own.mkdir()
        fresh = self.root.parent / 'fresh/go/pkg/mod'
        with patch.object(rt.pwd, 'getpwuid', return_value=Mock(pw_dir=str(account))):
            for cache, exists, expected in ((fresh, False, fresh), (fresh, True, account / 'go/pkg/mod'), (own, True, own)):
                if exists:
                    (account / 'go/pkg/mod').mkdir(parents=True, exist_ok=True)
                go = str(self.tool('go', f'[ "$2" = GOMODCACHE ] && echo "{cache}"; exit 0'))
                with self.subTest(cache=cache, exists=exists), patch.dict(os.environ, {'AI_FACTORY_GO': go, 'GOPROXY': 'direct'}):
                    env = rt.environment(self.root, None)
                    self.assertEqual(str(expected), env['GOMODCACHE'])
                    self.assertEqual('off' if str(account) in env['GOMODCACHE'] else 'direct', env['GOPROXY'])

    def test_blocked_part_never_hides_a_failure(self):
        self.map['needs'] = {'no-such-tool-anywhere': ['t/test_one.py']}
        self.put('t/test_both.py', GOOD.replace('test_two(self): pass', 'test_two(self): self.fail()')); self.save()
        code, out = self.run_main('--module', 'one')
        self.assertEqual(1, code, out)
        self.assertIn('BLOCKED: t/test_one.py', out)
        self.assertRegex(out, r'\nFAIL: \d+ parts, .* 1 failed, 1 blocked')

    def test_termination_removes_the_temporary_folders(self):
        temp, started = self.root.parent / 'temp', self.root.parent / 'started'
        temp.mkdir()
        self.put('t/test_one.py', GOOD.replace('test_two(self): pass', 'test_two(self):\n'
                 f'        import time; open({str(started)!r}, "w").close(); time.sleep(2)'))
        for name in ('run_tests', 'package_view'):
            self.put(f'tools/{name}.py', (ROOT / f'tools/{name}.py').read_text())
        self.put('tools/export_release.py', 'def collect(tree): pass\ndef package_names(tree): return []\n')
        self.put('tools/verify_release.py', 'def verify(tree): return {"issues": []}\n')
        self.save()
        run = subprocess.Popen([sys.executable, '-B', str(self.root / 'tools/run_tests.py'), '--module', 'one', '--logs', str(self.logs)],
                               env={**os.environ, 'TMPDIR': str(temp)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(run.kill)
        for _ in range(600):
            if started.exists() or run.poll() is not None:
                break
            time.sleep(0.05)
        self.assertTrue(started.exists())
        run.terminate()
        self.assertNotEqual(0, run.wait(60))
        self.assertEqual([], os.listdir(temp))

    def test_lost_test_id_fails(self):
        # The file defines one test fewer when it runs than when it was collected.
        self.put('t/test_one.py', GOOD + f'''import os
if os.path.exists({str(self.root.parent / "seen")!r}): del T.test_two
open({str(self.root.parent / "seen")!r}, 'w').close()
''')
        code, out = self.run_main('--module', 'one')
        self.assertEqual(1, code)
        self.assertIn('collected but not run: test_one.T.test_two', out)

    def test_selector_runs_part_of_a_file_and_must_match(self):
        self.map['modules']['two']['suites'] = ['t/test_one.py::T.test_two']
        self.save()
        code, out = self.run_main('--module', 'two')
        self.assertEqual(0, code, out)
        self.assertRegex(out, r' 1 tests  t/test_one\.py')
        self.map['modules']['two']['suites'] = ['t/test_one.py::T.test_tw', 't/test_one.py::T.test_one']
        self.save()
        code, out = self.run_main('--module', 'two')
        self.assertEqual(1, code)
        self.assertIn('selects a test that does not exist: T.test_tw', out)

    def test_large_file_is_split_without_losing_tests(self):
        body = ''.join(f'    def test_{i}(self): pass\n' for i in range(rt.PART * 2 + 1))
        self.put('t/test_one.py', 'import unittest\nclass T(unittest.TestCase):\n' + body)
        code, out = self.run_main('--module', 'one')
        self.assertEqual(0, code, out)
        self.assertIn('t/test_one.py#3', out)
        self.assertIn(f'{rt.PART * 2 + 1 + 4} tests', out)

    def test_missing_tool_is_blocked_and_a_failure_stays_a_failure(self):
        self.map['needs'] = {'no-such-tool-anywhere': ['t/test_one.py']}
        self.save()
        code, out = self.run_main('--module', 'one')
        self.assertEqual(3, code)
        self.assertIn('BLOCKED: t/test_one.py: not installed: no-such-tool-anywhere', out)
        self.assertIn('BLOCKED (not a pass)', out)
        self.put('t/test_one.py', GOOD.replace('test_two(self): pass', 'test_two(self): self.fail()'))
        self.assertEqual(1, self.run_main('--module', 'one')[0])

    def test_missing_go_blocks_the_go_suite(self):
        self.put('one/go.mod', 'module x\n\ngo 1.20\n')
        self.map['modules']['one']['suites'] = ['go:one']
        self.save()
        with patch.dict(os.environ, {'AI_FACTORY_GO': '', 'PATH': '/usr/bin:/bin'}):
            code, out = self.run_main('--module', 'one')
        self.assertEqual(3, code, out)
        self.assertIn('no Go toolchain', out)

    def test_skips_are_shown_with_their_reason(self):
        self.put('t/test_one.py', 'import unittest\n@unittest.skip("needs a robot")\n' + GOOD.split('\n', 1)[1]
                 + 'class S(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls): raise unittest.SkipTest("no arm")\n'
                   '    def test_s(self): pass\n')
        code, out = self.run_main('--module', 'one')
        self.assertEqual(0, code, out)
        self.assertIn('Skipped 2: needs a robot', out)
        self.assertIn('Skipped 1: no arm', out)

    def test_residue_of_one_part_is_not_seen_by_another(self):
        self.put('t/test_always.py', GOOD + '    def test_leave(self): open("residue", "w").close()\n')
        self.put('t/test_one.py', GOOD + '    def test_clean(self):\n        import os; self.assertFalse(os.path.exists("residue"))\n')
        code, out = self.run_main('--module', 'one', '--jobs', '1')
        self.assertEqual(0, code, out)
        self.assertFalse((self.root / 'residue').exists())

    def test_parts_get_their_own_home_and_the_logs_stay(self):
        self.put('t/test_one.py', GOOD + '    def test_home(self):\n        import os; print("HOME=" + os.environ["HOME"])\n')
        self.assertEqual(0, self.run_main('--module', 'one')[0])
        text = (self.logs / 't_test_one.py.log').read_text()
        self.assertIn('HOME=', text)
        self.assertNotIn('HOME=' + os.environ.get('HOME', '/') + '\n', text)


class PackageChecks(unittest.TestCase):
    def test_each_check_is_reported(self):
        import package_view
        import verify_release
        clean = {(package_view, 'stale_manifest'): [], (package_view, 'export_check'): None,
                 (verify_release, 'verify'): {'issues': []}}
        for broken, value, text in ((None, None, None),
                                    ('stale_manifest', ['a.txt'], 'manifest row is not current: a.txt'),
                                    ('export_check', 'undeclared', 'the exporter refuses the tracked files: undeclared'),
                                    ('verify', {'issues': ['bad']}, 'release check: "bad"')):
            with self.subTest(broken=broken), contextlib.ExitStack() as stack:
                for (module, name), good in clean.items():
                    stack.enter_context(patch.object(module, name, return_value=value if name == broken else good))
                problems = rt.package_problems(Path('source'), {'': Path('view')})
                self.assertEqual(1 if broken else 0, len(problems), problems)
                self.assertIn(text or '', ''.join(problems))


if __name__ == '__main__':
    unittest.main()
