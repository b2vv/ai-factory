"""Exercise the trace checker through isolated processes and temporary projects."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[2] / 'tools/trace_check.py'
HEADER = '| # | Scenario | Precondition | User action | Expected observable result | Verification method |'
DELIMITER = '| --- | --- | --- | --- | --- | --- |'


def table(*methods):
    rows = [f'| {number} | Search | Ready | Enter a term | Results shown | {method} |'
            for number, method in enumerate(methods, 1)]
    return '\n'.join((HEADER, DELIMITER, *rows)) + '\n'


def testcase(path, child=''):
    return f'<testcase file="{path}" name="search">{child}</testcase>'


def suite(*cases, attributes=''):
    return f'<testsuite {attributes}>{"".join(cases)}</testsuite>'


class TraceCheckTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.cwd = Path(holder.name).resolve()
        self.root = self.cwd / 'project'
        self.root.mkdir()

    def put(self, name, body=''):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode() if isinstance(body, str) else body)
        return path

    def plan(self, *methods):
        return self.put('plan.md', table(*methods))

    def report(self, body, name='junit.xml', base='.', labels=False):
        self.put(name, body)
        return ('--junit-labels' if labels else '--junit', base, name)

    def command(self, *args, root='project', plan='plan.md', tool=TOOL, audit=False, as_json=True):
        invocation = [str(tool), '--root', str(root), '--plan', plan, *args]
        if as_json:
            invocation.append('--json')
        if audit:
            invocation = ['-c', AUDIT, *invocation]
        return subprocess.run([sys.executable, '-I', '-B', *invocation], cwd=self.cwd,
                              capture_output=True, text=True, timeout=10)

    def check(self, expected, *args, as_json=True, **kwargs):
        run = self.command(*args, as_json=as_json, **kwargs)
        self.assertEqual(run.stderr, '')
        self.assertEqual(run.returncode, expected, run.stdout)
        if not as_json:
            return run.stdout
        result = json.loads(run.stdout)
        self.assertEqual(result['exit'], expected)
        return result

    def assert_path(self, result, path, status, row=0, exists=True, reason=None):
        item, = (item for item in result['rows'][row]['paths'] if item['path'] == path)
        self.assertEqual((item['status'], item['exists']), (status, exists))
        if reason:
            self.assertIn(reason, item['reasons'])

    def assert_finding(self, result, expected):
        self.assertTrue(any(expected in issue for issue in result['findings']), result)

    def test_unsafe_components_and_file_types(self):
        self.put('a.test.ts')
        self.put('src/child.test.ts')
        outside = self.cwd / 'outside'
        outside.mkdir()
        os.mkfifo(outside / 'outside.fifo')
        (self.root / 'link.test.ts').symlink_to(outside / 'outside.fifo')
        (self.root / 'reports').symlink_to(outside, target_is_directory=True)
        (self.cwd / 'alias').symlink_to(self.root, target_is_directory=True)
        os.mkfifo(self.root / 'plan.fifo')
        os.mkfifo(self.root / 'junit.fifo')
        paths = ('../x.py', './a.test.ts', 'src/../a.test.ts', 'link.test.ts', 'src',
                 'src//child.test.ts', 'src/child.test.ts/', 'src\\child.test.ts', 'C:/a.test.ts',
                 'src/Child.test.ts')
        for path in paths:
            with self.subTest(path=path):
                self.plan(f'unit `{path}`')
                self.assert_path(self.check(1, audit=True), path, 'not checked', exists=False)
        self.plan('unit `a.test.ts`')
        self.put('src/actual.xml', suite(testcase('a.test.ts')))
        self.put('unsafe.md', table('unit `link.test.ts`'))
        self.assert_finding(self.check(1, '--stage', 'plan', plan='unsafe.md', audit=True),
                            'unsafe test path')
        self.check(0, '--junit', '.', 'src/actual.xml', root='project/src/..', audit=True)
        for kwargs in ({'plan': 'plan.fifo'}, {'plan': './plan.md'}, {'root': 'alias'},
                       {'root': 'project/reports/..'}, {'root': 'project/a.test.ts'}):
            with self.subTest(kwargs=kwargs):
                self.check(2, audit=True, **kwargs)
        for base, path in (('.', 'reports/outside.fifo'), ('.', 'junit.fifo'),
                           ('reports', 'plan.md'), ('./src', 'plan.md'), ('src//', 'plan.md'),
                           ('a.test.ts', 'plan.md'), ('.', '../outside/outside.fifo')):
            with self.subTest(base=base, path=path):
                self.check(2, '--junit', base, path, audit=True)

    def test_repeatable_and_read_only_in_git_checkout(self):
        self.plan('unit `a.test.ts`')
        self.put('a.test.ts')
        report = self.report(suite(testcase('a.test.ts')))
        for args in (('init', '-q', '--template='), ('add', 'a.test.ts'),
                     ('commit', '-qm', 'Fixture')):
            subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false',
                            '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                            *args], cwd=self.root, check=True, capture_output=True)
        index = self.root / '.git/index'
        before = self.snapshot(self.root)
        index_before = index.read_bytes()
        installation = self.copy_tools()
        tools_before = self.snapshot(installation.parent)

        first = self.command(*report, tool=installation)
        second = self.command(*report, tool=installation)
        for run in (first, second):
            self.assertEqual((run.returncode, run.stderr), (0, ''))
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(self.check(0, *report, audit=True, tool=installation), json.loads(first.stdout))
        self.assertEqual(self.snapshot(self.root), before)
        self.assertEqual(index.read_bytes(), index_before)
        self.assertEqual(self.snapshot(installation.parent), tools_before)
        self.assertFalse(list(self.cwd.rglob('__pycache__')))

    @staticmethod
    def snapshot(root):
        return {str(path.relative_to(root)): (path.stat().st_mtime_ns, path.stat().st_size)
                for path in (root, *root.rglob('*'))}

    def copy_tools(self):
        target = self.cwd / 'kit' / 'tools'
        target.mkdir(parents=True)
        for name in ('trace_check.py', 'doc_checks.py', 'task_archive.py'):
            shutil.copyfile(TOOL.with_name(name), target / name)
        return target / TOOL.name

    def test_invalid_xml_is_exit_two_even_without_a_table_or_with_findings(self):
        self.put('a.test.ts')
        good = self.report(suite(testcase('a.test.ts')), 'good.xml')
        dtd = '<!DOCTYPE testsuite [<!ENTITY x "text">]><testsuite>&x;</testsuite>'
        for body in (dtd, dtd.encode('utf-16'), '<testsuite>', '<tests/>', b'\xff',
                     b'<testsuite>\0</testsuite>',
                     '<?xml version="1.0" encoding="ISO-8859-1"?><testsuite/>'):
            for plan in ('# No table\n', table('unit `missing.ts`')):
                with self.subTest(body=body, plan=plan):
                    self.put('plan.md', plan)
                    self.check(2, *good, *self.report(body), audit=True)

    def test_input_bounds_are_inclusive(self):
        limit = 2 * 1024 * 1024
        plan = table('manual').encode()
        self.put('plan.md', plan + b' ' * (limit - len(plan)))
        self.check(0)
        self.put('plan.md', plan + b' ' * (limit - len(plan) + 1))
        self.check(2)
        self.plan('manual')
        limit = 8 * 1024 * 1024
        xml = b'<testsuite/>'
        report = self.report(xml + b' ' * (limit - len(xml)))
        self.check(0, *report)
        self.check(2, *self.report(xml + b' ' * (limit - len(xml) + 1)))
        report = self.report(xml)
        self.check(0, *(report * 16))
        self.check(2, *(report * 17))

    def test_ship_without_reports_is_existence_only(self):
        self.plan('unit `a.test.ts`')
        self.put('a.test.ts')
        text = self.check(0, as_json=False)
        self.assertIn('exists, not checked', text)
        self.assertIn('Evidence summary: existence only', text)
        result = self.check(0)
        self.assertEqual(result['rows'][0]['evidence'], 'existence only')
        self.assertEqual(result['counts']['existence_only'], 1)
        self.assert_path(result, 'a.test.ts', 'not checked', reason='no evidence')

    def test_failure_or_error_wins_in_both_report_orders(self):
        self.plan('unit `a.test.ts`')
        self.put('a.test.ts')
        good = self.report(suite(testcase('a.test.ts')), 'good.xml')
        for tag in ('failure', 'error'):
            with self.subTest(tag=tag):
                bad = self.report(suite(testcase('a.test.ts', f'<{tag}/><{tag}/>'),
                                        attributes=f'tests="1" {tag}s="1"'))
                result = self.check(1, *bad, *good)
                self.assertEqual(result, self.check(1, *good, *bad))
                self.assert_path(result, 'a.test.ts', 'reported failed')
                self.assertTrue(all(item['usable'] for item in result['reports']))

    def test_all_paths_must_pass_and_skips_require_markers(self):
        self.put('a.test.ts')
        self.put('b.test.ts')
        report = self.report(suite(testcase('a.test.ts', '<skipped/>'), testcase('b.test.ts'),
                                   attributes='tests="2" skipped="1"'))
        for method in ('unit `a.test.ts` `b.test.ts`', 'unit `b.test.ts` `a.test.ts`'):
            self.plan(method)
            result = self.check(1, *report)
            self.assertEqual(result['rows'][0]['evidence'], 'deficient')
            self.assert_path(result, 'a.test.ts', 'reported skipped')
            self.assert_path(result, 'b.test.ts', 'reported passed')
        self.plan('unit `a.test.ts`')
        result = self.check(1, *self.report(suite(testcase('a.test.ts'),
                                                 attributes='tests="1" skipped="1"')))
        self.assert_finding(result, 'inconsistent counts')
        self.assert_path(result, 'a.test.ts', 'not checked')

    def test_identity_never_matches_by_basename_or_case(self):
        self.plan('unit `src/a.test.ts`')
        self.put('src/a.test.ts')
        for path in ('other/a.test.ts', 'src/A.test.ts', './src/a.test.ts', 'src/../src/a.test.ts'):
            with self.subTest(path=path):
                result = self.check(1, *self.report(suite(testcase(path))))
                self.assert_path(result, 'src/a.test.ts', 'not checked', reason='no file identity')

    def test_deleted_planned_file_cannot_pass_from_old_xml(self):
        self.plan('unit `a.test.ts` `b.test.ts`')
        self.put('a.test.ts')
        result = self.check(1, *self.report(suite(testcase('a.test.ts'), testcase('b.test.ts'))))
        self.assertEqual(result['rows'][0]['evidence'], 'missing')
        self.assert_finding(result, "missing test file 'b.test.ts'")
        self.assert_path(result, 'b.test.ts', 'reported passed', exists=False)
        result = self.check(1, *self.report(suite(testcase('a.test.ts'), testcase('b.test.ts', '<failure/>'))))
        self.assert_path(result, 'b.test.ts', 'reported failed', exists=False)

    def test_digests_hash_raw_bytes_and_record_declared_mode_and_base(self):
        self.put('a.test.ts')
        self.put('frontend/a.test.ts')
        raw_plan = table('unit `a.test.ts`').replace('\n', '\r\n').encode()
        self.put('plan.md', raw_plan)
        xml = b'<?xml version="1.0" encoding="UTF-8"?><testsuite name="a.test.ts"><testcase/></testsuite>'
        result = self.check(0, *self.report(xml, labels=True))
        self.assertEqual(result['plan'], dict(path='plan.md', sha256=hashlib.sha256(raw_plan).hexdigest()))
        self.assertEqual(result['reports'], [
            dict(path='junit.xml', sha256=hashlib.sha256(xml).hexdigest(), base='.', mode='labels',
                 usable=True, findings=[])])
        self.assertEqual(result['evidence_label'], 'author-supplied, freshness not proven')
        self.assertNotIn('head', json.dumps(result).casefold())
        alternate = self.check(1, *self.report(xml, base='frontend', labels=True))
        self.assertEqual(alternate['reports'][0]['sha256'], result['reports'][0]['sha256'])
        self.assertEqual(alternate['reports'][0]['base'], 'frontend')
        self.assert_path(alternate, 'a.test.ts', 'not checked')

    def test_unusable_reports_block_clean_credit_but_retries_still_fail(self):
        self.plan('unit `a.test.ts` `b.test.ts`')
        self.put('a.test.ts')
        self.put('b.test.ts')
        good = self.report(suite(testcase('a.test.ts'), testcase('b.test.ts')), 'good.xml')
        rstest = '<testcase classname="a.test.ts" name="search"/>'
        bad = self.report(suite(rstest, attributes='name="a.test.ts" tests="1" failures="1"'),
                          'rstest.xml', labels=True)
        for args in ((*bad, *good), (*good, *bad)):
            result = self.check(1, *args)
            self.assert_finding(result, 'inconsistent counts')
            self.assert_path(result, 'a.test.ts', 'not checked', reason='named by an unusable report')
            self.assertFalse(next(r for r in result['reports'] if r['path'] == 'rstest.xml')['usable'])
        merged = suite(testcase('a.test.ts'), testcase('b.test.ts', '<flakyFailure/>'),
                       attributes='tests="2" errors="1"')
        result = self.check(1, *self.report(merged))
        self.assert_finding(result, 'inconsistent counts')
        self.assert_path(result, 'a.test.ts', 'not checked')
        self.assert_path(result, 'b.test.ts', 'reported failed')

    def test_failure_and_error_counters_are_independent(self):
        self.plan('unit `a.test.ts` `b.test.ts`')
        self.put('a.test.ts')
        self.put('b.test.ts')
        good = self.report(suite(testcase('a.test.ts')), 'good.xml')
        for declared, actual in (('failures="1" errors="0"', 'error'),
                                 ('failures="0" errors="1"', 'failure')):
            bad = self.report(suite(testcase('a.test.ts'), testcase('b.test.ts', f'<{actual}/>'),
                                    attributes=f'tests="2" {declared}'))
            for args in ((*bad, *good), (*good, *bad)):
                with self.subTest(declared=declared, args=args):
                    result = self.check(1, *args)
                    self.assert_finding(result, 'inconsistent counts')
                    self.assert_path(result, 'a.test.ts', 'not checked')
                    self.assert_path(result, 'b.test.ts', 'reported failed')
        both = suite(testcase('a.test.ts'), testcase('b.test.ts', '<failure/><error/>'),
                     attributes='tests="2" failures="1" errors="1"')
        result = self.check(1, *self.report(both))
        self.assertTrue(result['reports'][0]['usable'])
        self.assert_path(result, 'a.test.ts', 'reported passed')
        self.assert_path(result, 'b.test.ts', 'reported failed')

    def test_retry_markers_are_adverse_even_with_zero_final_failures(self):
        self.plan('e2e `login.spec.ts`')
        self.put('login.spec.ts')
        for marker in ('flakyFailure', 'flakyError', 'rerunFailure', 'rerunError'):
            with self.subTest(marker=marker):
                case = f'<testcase classname="login.spec.ts"><{marker}/></testcase>'
                report = suite(case, attributes='name="login.spec.ts" tests="1" failures="0" errors="0"')
                result = self.check(1, *self.report(report, labels=True))
                self.assertTrue(result['reports'][0]['usable'])
                self.assert_path(result, 'login.spec.ts', 'reported failed')

    def vitest_report(self, error_file=''):
        passing = suite('<testcase classname="src/a.test.ts"/>', attributes='name="src/a.test.ts"')
        error_case = f'<testcase classname="vitest unhandled errors" {error_file}><error/></testcase>'
        unhandled = suite(error_case, attributes='name="vitest unhandled errors" tests="1" errors="1"')
        return self.report(f'<testsuites tests="2" failures="0" errors="1">{passing}{unhandled}</testsuites>',
                           'vitest.xml', base='frontend', labels=True)

    def test_unattributed_error_blocks_only_files_named_by_its_report(self):
        self.plan('unit `frontend/src/a.test.ts`')
        self.put('frontend/src/a.test.ts')
        good = self.report(suite(testcase('frontend/src/a.test.ts')), 'good.xml')
        vitest = self.vitest_report()
        for args in (vitest, (*good, *vitest), (*vitest, *good)):
            result = self.check(1, *args)
            self.assert_finding(result, 'unattributed failure')
            self.assert_path(result, 'frontend/src/a.test.ts', 'not checked')
        anonymous = self.report(suite('<testcase><error/></testcase>'))
        result = self.check(1, *good, *anonymous)
        self.assert_finding(result, 'unattributed failure')
        self.assert_path(result, 'frontend/src/a.test.ts', 'reported passed')

    def test_junit_namespace_metadata_does_not_change_file_outcomes(self):
        self.plan('unit `a.test.ts`')
        self.put('a.test.ts')
        xml = suite(testcase('a.test.ts'), attributes='xmlns:m="urn:metadata" m:version="1"')
        self.assert_path(self.check(0, *self.report(xml)), 'a.test.ts', 'reported passed')

    def test_namespaced_cases_and_suites_only_block_credit(self):
        self.plan('unit `a.py`', 'unit `other.py`')
        self.put('a.py')
        self.put('other.py')
        good = self.report(suite(testcase('a.py'), testcase('other.py')), 'ok.xml')
        cases = (
            ('<testsuite xmlns:n="urn:sample"><n:testcase file="a.py"><failure/>'
             '</n:testcase></testsuite>', False, ['unsupported outcome']),
            ('<testsuite><testcase xmlns="urn:sample" file="a.py"><error/>'
             '</testcase></testsuite>', False, ['unsupported outcome']),
            ('<testsuite xmlns:n="urn:sample"><n:testsuite name="a.py" tests="1"/>'
             '</testsuite>', True, ['unsupported outcome']),
            ('<testsuite xmlns:n="urn:sample"><n:testsuite name="a.py"><testcase><failure/>'
             '</testcase></n:testsuite></testsuite>', True, ['unattributed failure', 'unsupported outcome']),
        )
        for xml, labels, findings in cases:
            bad = self.report(xml, 'unit.xml', labels=labels)
            for reports in ((*good, *bad), (*bad, *good)):
                with self.subTest(xml=xml, reports=reports):
                    result = self.check(1, *reports)
                    self.assert_path(result, 'a.py', 'not checked', reason='named by an unusable report')
                    self.assert_path(result, 'other.py', 'reported passed', row=1)
                    self.assertEqual(result['counts']['evidence_passed'], 1)
                    _, unsupported = result['reports']
                    self.assertFalse(unsupported['usable'])
                    self.assertEqual(unsupported['findings'], findings)

    def test_vitest_error_label_cannot_claim_a_colliding_file(self):
        self.plan('unit `frontend/src/a.test.ts`')
        self.put('frontend/src/a.test.ts')
        self.put('frontend/vitest unhandled errors')
        good = self.report(suite(testcase('frontend/src/a.test.ts')), 'good.xml')
        vitest = self.vitest_report()
        for args in (vitest, (*good, *vitest), (*vitest, *good)):
            result = self.check(1, *args)
            self.assert_finding(result, 'unattributed failure')
            self.assert_path(result, 'frontend/src/a.test.ts', 'not checked')
        result = self.check(1, *self.vitest_report('file="src/a.test.ts"'), *good)
        self.assert_path(result, 'frontend/src/a.test.ts', 'reported failed')
        self.assertTrue(all(item['usable'] for item in result['reports']))

    def test_unknown_outcome_elements_and_attributes_cannot_pass(self):
        self.plan('unit `a.test.ts`')
        self.put('a.test.ts')
        cases = (testcase('a.test.ts', '<flaky/>'),
                 testcase('a.test.ts', '<failure xmlns="urn:fixture"/>'),
                 '<testcase file="a.test.ts" status="failed"/>',
                 '<testcase file="a.test.ts" result="notrun"/>')
        for case in cases:
            with self.subTest(case=case):
                result = self.check(1, *self.report(suite(case)))
                self.assert_finding(result, 'unsupported outcome')
                self.assertFalse(result['reports'][0]['usable'])
                self.assert_path(result, 'a.test.ts', 'not checked')

    def test_flattened_error_or_failure_cannot_pass(self):
        self.plan('unit `a.test.ts`')
        self.put('a.test.ts')
        good = self.report(suite(testcase('a.test.ts')), 'good.xml')
        for tag in ('error', 'failure'):
            result = self.check(1, *good, *self.report(suite(f'<testcase file="a.test.ts" {tag}="setup failed"/>')))
            self.assert_finding(result, 'unsupported outcome')
            self.assert_path(result, 'a.test.ts', 'not checked')

    def test_counts_and_aggregation_with_pass_skip_or_no_cases(self):
        self.plan('unit `a.test.ts`')
        self.put('a.test.ts')
        cases = suite(testcase('a.test.ts', '<skipped/>'), testcase('a.test.ts'),
                      attributes='tests="2" skipped="1"')
        report = self.report(f'<testsuites tests="2" skipped="1">{cases}</testsuites>')
        silent = self.report(suite(), 'silent.xml')
        self.assert_path(self.check(0, *report, *silent), 'a.test.ts', 'reported passed')
        self.assert_path(self.check(1, *silent), 'a.test.ts', 'not checked')
        for count in ('x', '-1', '1.0'):
            invalid = self.report(suite(testcase('a.test.ts'), attributes=f'tests="{count}"'))
            result = self.check(1, *invalid)
            self.assert_finding(result, 'unsupported outcome')
            self.assert_path(result, 'a.test.ts', 'not checked')
        result = self.check(1, *self.report(f'<testsuites tests="1">{cases}</testsuites>'))
        self.assert_finding(result, 'inconsistent counts')
        self.assert_path(result, 'a.test.ts', 'not checked')

    def test_manual_only_rows_never_get_automated_credit(self):
        self.plan(' MaNuAl ')
        self.put('unrelated.test.ts')
        for args in ((), self.report(suite(testcase('unrelated.test.ts')))):
            result = self.check(0, *args)
            self.assertEqual(result['rows'], [
                dict(id='1', level='manual', evidence='manual', paths=[], row_findings=[])])
            self.assertEqual(result['counts'], dict(rows=1, manual=1, automated=0,
                                                   evidence_passed=0, existence_only=0))

    def test_manual_word_in_path_is_distinct_from_a_mixed_method(self):
        self.put('tests/manual_test.py')
        self.plan('unit `tests/manual_test.py`', 'manual `tests/manual_test.py`')
        result = self.check(1)
        self.assertEqual(result['rows'][0]['level'], 'automated')
        self.assertEqual(result['rows'][1]['level'], 'invalid')
        self.assert_finding(result, 'mixed method')

    def test_escaped_pipe_and_second_method_path(self):
        self.put('a.test.ts')
        self.put('plan.md', table('unit `a.test.ts` / `b.test.ts`').replace('Search', r'Search \| filter'))
        result = self.check(1)
        self.assert_path(result, 'a.test.ts', 'not checked')
        self.assert_path(result, 'b.test.ts', 'not checked', exists=False)
        self.assert_finding(result, "missing test file 'b.test.ts'")

    def test_extra_columns_and_reordered_headers_are_supported(self):
        self.put('a.test.ts')
        self.put('plan.md', '| Actual result | Verification method | # | Scenario | User action |'
                 ' Expected observable result | Precondition | Verdict |\n'
                 '| --- | --- | --- | --- | --- | --- | --- | --- |\n'
                 r'| `absent.txt` \| report | unit `a.test.ts` | 1 | Search | Enter a term | Results |'
                 ' Ready | not checked |\n')
        result = self.check(0)
        item, = result['rows'][0]['paths']
        self.assertEqual(item['path'], 'a.test.ts')

    def test_fenced_example_does_not_hide_real_table(self):
        self.put('plan.md', f'````md\n{table("manual")}```\n{table("manual")}````\n\n'
                 f'~~~md\n{table("manual")}~~~\n\n{table("unit `missing.ts`")}')
        result = self.check(1)
        self.assert_finding(result, "missing test file 'missing.ts'")

    def test_bom_preserves_fence_selection_and_raw_digest(self):
        self.put('a.py')
        good = self.report(suite(testcase('a.py')), 'ok.xml')
        example = table('unit `a.py`')
        real = table('unit `lost.py`').replace('| 1 |', '| 2 |', 1)
        for stage, reports in (('plan', ()), ('ship', good)):
            for fence, body in (('~~~', ''), ('```', real)):
                with self.subTest(stage=stage, fence=fence):
                    data = b'\xef\xbb\xbf' + f'{fence}md\n{example}{fence}\n\n{body}'.encode()
                    self.put('plan.md', data)
                    expected = 3 if not body else int(stage == 'ship')
                    result = self.check(expected, '--stage', stage, *reports)
                    self.assertEqual(result['plan']['sha256'], hashlib.sha256(data).hexdigest())
                    self.assertEqual([row['id'] for row in result['rows']], ['2'] if body else [])
                    if body:
                        self.assert_path(result, 'lost.py', 'not checked', exists=False)
                        if stage == 'plan':
                            self.assertEqual(result['outstanding'], ["row 2: write test file 'lost.py'"])
                        else:
                            self.assert_finding(result, "missing test file 'lost.py'")

    def test_unicode_line_separators_fail_closed_in_table_cells(self):
        self.put('a.py')
        good = self.report(suite(testcase('a.py')), 'ok.xml')
        for separator in ('\u2028', '\u0085'):
            method = table(f'unit `a.py`{separator} + `lost.py`').removesuffix(' |\n') + '\n'
            scenario = table('unit `a.py`', 'unit `lost.py`').replace('Search', f'Sear{separator}ch', 1)
            for cell, body in (('method', method), ('scenario', scenario)):
                for stage, reports in (('plan', ()), ('ship', good)):
                    with self.subTest(separator=separator, cell=cell, stage=stage):
                        self.put('plan.md', body)
                        result = self.check(2, '--stage', stage, *reports)
                        self.assert_finding(result, 'unsupported line separator')
                        self.assertEqual(result['rows'], [])

    def test_no_acceptance_header_or_only_fenced_table(self):
        for text in ('# Change one line\n', f'```md\n{table("manual")}```\n',
                     f'- Example\n  ~~~md\n  {table("manual").strip().replace(chr(10), chr(10) + "  ")}\n  ~~~\n'):
            with self.subTest(text=text):
                self.put('plan.md', text)
                self.assertEqual(self.check(3)['rows'], [])
                self.assertIn('No acceptance table', self.check(3, as_json=False))

    def test_two_full_tables_are_ambiguous_with_or_without_heading(self):
        for heading in ('# Acceptance scenarios\n\n', ''):
            self.put('plan.md', heading + table('manual') + '\n' + table('unit `missing.ts`'))
            result = self.check(1)
            self.assert_finding(result, 'ambiguous table')
            self.assertEqual(result['rows'], [])

    def test_missing_method_path_is_outstanding_only_at_plan(self):
        self.put('plan.md', table('unit').replace('Results shown', 'Results in `a.test.ts`'))
        plan = self.check(0, '--stage', 'plan')
        self.assertEqual(plan['outstanding'], ['row 1: test path to fill'])
        self.assert_finding(self.check(1), 'automated row without a test path')

    def test_method_header_words_in_body_do_not_start_a_new_table(self):
        self.put('a.test.ts')
        self.put('plan.md', table('unit `a.test.ts`').replace('Search', 'Verification method'))
        result = self.check(0)
        self.assertEqual(result['counts']['rows'], 1)
        self.assert_path(result, 'a.test.ts', 'not checked')

    def test_malformed_tables_and_methods_are_findings(self):
        full = table('manual')
        variants = (full.replace('Precondition', 'Setup'),
                    full.replace('Precondition', 'Verification method'),
                    full.replace(DELIMITER + '\n', ''),
                    full.replace(DELIMITER, '| --- | --- |'),
                    full.replace(' | Ready', ''),
                    table('manual', 'manual').replace('| 2 |', '| 1 |'),
                    full.replace('| 1 |', '|   |'),
                    f'{HEADER}\n{DELIMITER}\n',
                    table('unit `a.test.ts` `b.test.ts'))
        for body in variants:
            with self.subTest(body=body):
                self.put('plan.md', body)
                self.assertTrue(self.check(1)['findings'])
                self.assertTrue(self.check(1, '--stage', 'plan')['findings'])

    def test_catalogue_with_method_header_is_malformed(self):
        self.put('plan.md', '| Item | Verification method |\n| --- | --- |\n| Value | manual |\n')
        self.assert_finding(self.check(1), 'malformed table')

    def test_rstest_labels_are_relative_to_declared_base(self):
        self.plan('unit `src/a.test.ts`', 'unit `frontend/src/a.test.ts`')
        self.put('src/a.test.ts')
        self.put('frontend/src/a.test.ts')
        xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<testsuites name="rstest tests" tests="1" failures="0" errors="0" skipped="0" time="0.01">'
               '<testsuite name="src/a.test.ts" tests="1" failures="0" errors="0" skipped="0" time="0.01">'
               '<testcase name="cart › adds a product" classname="src/a.test.ts" time="0.01"/>'
               '</testsuite></testsuites>')
        result = self.check(1, *self.report(xml, base='frontend', labels=True))
        self.assert_path(result, 'src/a.test.ts', 'not checked')
        self.assert_path(result, 'frontend/src/a.test.ts', 'reported passed', row=1)

    def test_playwright_label_credit_requires_declaration_and_full_base(self):
        self.plan('e2e `login.spec.ts`', 'e2e `e2e/login.spec.ts`')
        self.put('login.spec.ts')
        self.put('e2e/login.spec.ts')
        self.put('e2e/outer.spec.ts')
        xml = ('<testsuites name="outer.spec.ts" tests="1" errors="0">'
               '<testsuite name="login.spec.ts" tests="1"><testcase classname="login.spec.ts" name="opens"/>'
               '</testsuite></testsuites>')
        result = self.check(1, *self.report(xml, base='e2e', labels=True))
        self.assert_path(result, 'login.spec.ts', 'not checked')
        self.assert_path(result, 'e2e/login.spec.ts', 'reported passed', row=1)
        result = self.check(1, *self.report(xml, base='e2e'))
        self.assert_path(result, 'e2e/login.spec.ts', 'not checked', row=1, reason='no file identity')

    def test_explicit_file_and_vitest_labels_apply_base_once(self):
        self.plan('unit `src/a.test.ts`')
        self.put('src/a.test.ts')
        result = self.check(0, *self.report(suite(testcase('src/a.test.ts'), attributes='name="other"')))
        self.assert_path(result, 'src/a.test.ts', 'reported passed')
        self.plan('unit `src/a.test.ts`', 'unit `frontend/src/a.test.ts`')
        self.put('frontend/src/a.test.ts')
        for explicit in ('', 'file="src/a.test.ts"'):
            case = f'<testcase classname="src/a.test.ts" {explicit}/>'
            xml = suite(case, attributes='name="src/a.test.ts"')
            result = self.check(1, *self.report(xml, base='frontend', labels=True))
            self.assert_path(result, 'src/a.test.ts', 'not checked')
            self.assert_path(result, 'frontend/src/a.test.ts', 'reported passed', row=1)

    def test_undeclared_labels_and_package_directory_do_not_count(self):
        for label in ('tests.test_cart', 'pkg/cart', 'login page'):
            self.put(label)
            self.plan(f'unit `{label}`')
            xml = suite(f'<testcase classname="{label}"/>', attributes=f'name="{label}"')
            self.assert_path(self.check(1, *self.report(xml)), label, 'not checked')
        self.put('frontend/pkg/cart/a.test.ts')
        self.plan('unit `frontend/pkg/cart/a.test.ts`')
        xml = suite('<testcase classname="pkg/cart"/>', attributes='name="pkg/cart"')
        result = self.check(1, *self.report(xml, base='frontend', labels=True))
        self.assert_path(result, 'frontend/pkg/cart/a.test.ts', 'not checked')
        xml = suite('<testcase classname="pkg/cart" file="pkg/cart/a.test.ts"/>',
                    attributes='name="pkg/cart"')
        result = self.check(0, *self.report(xml, base='frontend', labels=True))
        self.assert_path(result, 'frontend/pkg/cart/a.test.ts', 'reported passed')

    def test_conflicting_identities_block_credit_but_assign_no_failure(self):
        self.plan('unit `a.test.ts`')
        self.put('a.test.ts')
        self.put('b.test.ts')
        clean = self.report(suite(testcase('a.test.ts'), testcase('b.test.ts')), 'clean.xml')
        conflict = suite(testcase('a.test.ts'), attributes='name="b.test.ts"')
        labels = self.report(conflict, labels=True)
        for args in ((*labels, *clean), (*clean, *labels)):
            result = self.check(1, *args)
            self.assert_finding(result, 'conflicting identity')
            self.assert_path(result, 'a.test.ts', 'not checked', reason='conflicting identity')
        result = self.check(0, *self.report(conflict), *clean)
        self.assert_path(result, 'a.test.ts', 'reported passed')

        self.plan('unit `a.test.ts` `b.test.ts`')
        conflict = suite(testcase('a.test.ts', '<failure/>'), attributes='name="b.test.ts"')
        result = self.check(1, *self.report(conflict, labels=True), *clean)
        self.assert_finding(result, 'unattributed failure')
        for name in ('a.test.ts', 'b.test.ts'):
            self.assert_path(result, name, 'not checked', reason='named by an unusable report')

    def test_explicit_identity_has_no_stem_or_title_fallback(self):
        self.put('tests/a.py')
        self.plan('unit `tests/a.py`')
        xml = '<testsuite><testcase file="tests/a_test.py" name="tests/a.py"/></testsuite>'
        self.assert_path(self.check(1, *self.report(xml)), 'tests/a.py', 'not checked')

    def test_one_credited_file_can_supply_multiple_rows(self):
        self.put('a.test.ts')
        self.plan('unit `a.test.ts`', 'e2e `a.test.ts`')
        result = self.check(0, *self.report(suite(testcase('a.test.ts'))))
        self.assertEqual([row['evidence'] for row in result['rows']], ['passed', 'passed'])
        self.assertEqual(result['counts']['evidence_passed'], 2)

    def test_plan_outstanding_file_can_be_filled_and_reports_are_refused(self):
        self.plan('unit `a.test.ts`')
        missing = self.check(0, '--stage', 'plan')
        self.assertEqual(missing['outstanding'], ["row 1: write test file 'a.test.ts'"])
        self.assertEqual(missing['rows'][0]['evidence'], 'missing')
        self.check(1)
        self.put('a.test.ts')
        filled = self.check(0, '--stage', 'plan')
        self.assertEqual(filled['outstanding'], [])
        self.assert_path(filled, 'a.test.ts', 'not checked')
        for labels in (False, True):
            report = self.report(suite(testcase('a.test.ts')), labels=labels)
            self.check(2, '--stage', 'plan', *report)

    def test_candidate_and_installed_copy_match_from_unrelated_cwd(self):
        self.plan('unit `a.test.ts`')
        self.put('a.test.ts')
        installation = self.copy_tools()
        for stage, reports in (('plan', ()), ('ship', self.report(suite(testcase('a.test.ts'))))):
            args = ('--stage', stage, *reports)
            candidate = self.command(*args, root=self.root)
            installed = self.command(*args, root=self.root, tool=installation)
            self.assertEqual((candidate.returncode, candidate.stderr), (0, ''))
            self.assertEqual((installed.returncode, installed.stderr), (0, ''))
            self.assertEqual(candidate.stdout, installed.stdout)

    def test_stray_delimiters_and_lone_pipe_keep_all_acceptance_rows(self):
        self.put('a.py')
        good = self.report(suite(testcase('a.py')), 'ok.xml')
        header, delimiter, first, missing = table('unit `a.py`', 'unit `lost.py`').splitlines()
        bodies = ((first, missing, '|---|'), (first, missing, DELIMITER),
                  (first, '|', missing), (first, missing, '|---|', first.replace('| 1 |', '| 3 |')))
        for body in bodies:
            self.put('plan.md', '\n'.join((header, delimiter, *body)) + '\n')
            for stage, reports in (('plan', ()), ('ship', ()), ('ship', good)):
                with self.subTest(body=body, stage=stage, reports=reports):
                    result = self.check(1, '--stage', stage, *reports)
                    self.assert_finding(result, 'malformed table')
                    rows = result['rows']
                    self.assertEqual([row['id'] for row in rows], ['1', '2', '3'] if len(body) == 4 else ['1', '2'])
                    self.assertEqual(rows[1]['evidence'], 'missing')
                    if stage == 'plan':
                        self.assertEqual(result['outstanding'], ["row 2: write test file 'lost.py'"])
                    else:
                        self.assert_finding(result, "row 2: missing test file 'lost.py'")
        self.put('plan.md', table('unit `a.py`') + table('manual'))
        self.assert_finding(self.check(1, *good), 'ambiguous table')

    def test_one_junit_path_cannot_have_conflicting_bases_or_modes(self):
        self.put('a.py')
        self.put('web/a.py')
        self.plan('unit `a.py`', 'unit `web/a.py`')
        xml = suite(testcase('a.py'))
        root = self.report(xml, 'ok.xml')
        control = self.check(1, *root, *root)
        self.assert_path(control, 'web/a.py', 'not checked', row=1)
        for other in (('--junit', 'web', 'ok.xml'), ('--junit-labels', '.', 'ok.xml')):
            for reports in ((*root, *other), (*other, *root)):
                with self.subTest(reports=reports):
                    result = self.check(2, *reports)
                    self.assert_finding(result, 'conflicting JUnit declaration')
                    self.assertEqual(result['rows'], [])
                    self.assertEqual(result['counts']['evidence_passed'], 0)
        distinct = self.report(xml, 'web.xml', base='web')
        self.assertEqual(self.check(0, *root, *distinct)['counts']['evidence_passed'], 2)

    def test_wrapped_failure_stays_adverse_and_counts_once(self):
        self.put('a.py')
        self.plan('unit `a.py`')
        good = self.report(suite(testcase('a.py')), 'ok.xml')
        wrapped = suite(f'<cases>{testcase("a.py", "<failure/>")}</cases>',
                        attributes='tests="1" failures="1"')
        for xml in (wrapped, f'<testsuites tests="1" failures="1"><group>{wrapped}</group></testsuites>'):
            bad = self.report(xml, 'bad.xml')
            for reports in ((*good, *bad), (*bad, *good)):
                with self.subTest(xml=xml, reports=reports):
                    result = self.check(1, *reports)
                    self.assert_path(result, 'a.py', 'reported failed')
                    self.assertEqual(result['rows'][0]['evidence'], 'deficient')
                    self.assertEqual(result['counts']['evidence_passed'], 0)
                    report = result['reports'][0]
                    self.assertEqual(report['path'], 'bad.xml')
                    self.assertFalse(report['usable'])
                    self.assertEqual(report['findings'], ['unsupported outcome'])

    def test_empty_suite_label_only_blocks_when_the_report_is_unusable(self):
        self.put('a.py')
        self.plan('unit `a.py`')
        good = self.report(suite(testcase('a.py')), 'ok.xml')
        empty = self.report('<testsuite name="a.py"/>', 'empty.xml', labels=True)
        self.assert_path(self.check(1, *empty), 'a.py', 'not checked', reason='no file identity')
        self.assert_path(self.check(0, *empty, *good), 'a.py', 'reported passed')
        for xml in ('<testsuite name="a.py" tests="1" failures="1"/>',
                    '<testsuites><testsuite name="a.py"/><testsuite><testcase><error/></testcase>'
                    '</testsuite></testsuites>'):
            bad = self.report(xml, 'bad.xml', labels=True)
            for reports in ((*good, *bad), (*bad, *good)):
                with self.subTest(xml=xml, reports=reports):
                    result = self.check(1, *reports)
                    self.assert_path(result, 'a.py', 'not checked', reason='named by an unusable report')
                    self.assertEqual(result['counts']['evidence_passed'], 0)
            file_mode = ('--junit', *bad[1:])
            self.assert_path(self.check(1, *good, *file_mode), 'a.py', 'reported passed')

    def test_escaped_opening_backtick_does_not_create_a_path(self):
        self.put('a.py')
        good = self.report(suite(testcase('a.py')), 'ok.xml')
        self.plan(r'unit \`a.py`')
        for stage, reports in (('plan', ()), ('ship', good)):
            result = self.check(1, '--stage', stage, *reports)
            self.assert_finding(result, 'malformed method')
            self.assertEqual(result['rows'][0]['paths'], [])
        self.plan(r'unit \\`a.py`')
        self.assert_path(self.check(0, *good), 'a.py', 'reported passed')
        self.plan(r'unit \``a.py`')
        self.assert_path(self.check(0, *good), 'a.py', 'reported passed')

    def test_json_usage_errors_are_written_as_json_on_stdout(self):
        result = self.command('--stage', 'unknown')
        self.assertEqual((result.returncode, result.stderr), (2, ''))
        try:
            error = json.loads(result.stdout)
        except json.JSONDecodeError:
            self.fail(f'expected JSON usage error on stdout, got {result.stdout!r}')
        self.assertEqual(error['exit'], 2)
        self.assertIn('invalid choice', error['error'])
        self.assertIn('usage:', self.check(2, '--stage', 'unknown', as_json=False))

    def test_report_operands_reject_known_switches_in_both_orders(self):
        self.put('a.py')
        self.plan('unit `a.py`')
        xml = suite(testcase('a.py'))
        self.put('ok.xml', xml)
        self.put('--json', xml)
        self.put('--stage/a.py')
        for switch in ('--junit', '--junit-labels'):
            for operands in (('--json', switch, '.'), (switch, '.', '--json'),
                             ('--json', switch, '--stage', 'ok.xml'),
                             (switch, '--stage', 'ok.xml', '--json')):
                with self.subTest(operands=operands):
                    result = self.command(*operands, as_json=False)
                    self.assertEqual((result.returncode, result.stderr), (2, ''))
                    error = json.loads(result.stdout)
                    self.assertEqual(error['exit'], 2)
                    self.assertIn('error', error)

    def test_empty_root_is_usage_error_and_explicit_dot_works(self):
        self.put('a.py')
        self.plan('unit `a.py`')
        good = self.report(suite(testcase('a.py')), 'ok.xml')
        self.cwd = self.root
        for stage, reports in (('plan', ()), ('ship', good)):
            with self.subTest(stage=stage):
                result = self.command('--stage', stage, *reports, root='')
                self.assertEqual((result.returncode, result.stderr), (2, ''))
                error = json.loads(result.stdout)
                self.assertEqual(error['exit'], 2)
                self.assertIn('--root', error['error'])
                self.check(0, '--stage', stage, *reports, root='.')


AUDIT = """
import os
import runpy
import sys

# Reject process creation, writes, and attempts to open the outside fixture.
sys.argv = sys.argv[1:]
def guard(event, args):
    if event in {'subprocess.Popen', 'os.system', 'os.exec', 'os.posix_spawn', 'os.fork'}:
        raise AssertionError(event)
    if event == 'open':
        path, _, flags = args
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            raise AssertionError(event)
        if isinstance(path, (str, bytes)) and 'outside' in os.fsdecode(path):
            raise AssertionError('opened outside fixture')
sys.addaudithook(guard)
runpy.run_path(sys.argv[0], run_name='__main__')
"""


if __name__ == '__main__':
    unittest.main()
