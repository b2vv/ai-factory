"""An archive install that stops is finished by the same command, as the same archive project (T52 phase 2, S5b).

The archive is the real local factory server of test_project_archive.py. The stops are real: the command line runs in its
own process, which kills itself before its n-th durable file operation, archive request or worker start.
"""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


AR = load('enrolment_archive_base', ROOT / 'tests/projects/test_project_archive.py')
T, P, A, k, git_init = AR.T, AR.P, AR.A, AR.k, AR.git_init

# argv: projects.py, launchctl, private log of archive writes, number of the event to die before (0: never), command line.
# Every request is an event, so dying before the event after it is a stop when the server accepted and nothing was kept.
DRIVER = """
import importlib.util, json, os, signal, sys
source, launchctl, log, stop = sys.argv[1:4] + [int(sys.argv[4])]
spec = importlib.util.spec_from_file_location('projects_killed', source)
P = importlib.util.module_from_spec(spec); spec.loader.exec_module(P)
P.A.LAUNCHCTL = launchctl
count = 0
def event(real, name):
    def call(*args, **kwargs):
        global count
        count += 1
        if count == stop:
            with open(log + '.stop', 'w') as f: f.write(name)
            os.kill(os.getpid(), signal.SIGKILL)
        if name == 'request' and args[1] == 'POST':
            with open(log, 'a') as f: f.write(json.dumps([args[2], args[3]]) + chr(10))
        result = real(*args, **kwargs)
        # The local server has no databases. Model a prepared archive after the real write.
        if name == 'request' and args[1:3] == ('POST', '/v1/projects') and result[0] == 201:
            return 201, dict(result[1], record_times=True)
        return result
    return call
for name in ('replace', 'unlink'): setattr(os, name, event(getattr(os, name), name))
P.k.rename_exclusive = event(P.k.rename_exclusive, 'rename')
P.A.Server.request = event(P.A.Server.request, 'request')
P.A.bootstrap = event(P.A.bootstrap, 'bootstrap')
sys.exit(P.main(sys.argv[5:]))
"""


@unittest.skipUnless(AR.GO, 'Go toolchain is not available')
class Retry(unittest.TestCase):
    def setUp(self):
        self.fx = AR.Archive(); self.fx.setUp(); self.addCleanup(self.fx.doCleanups)
        self.fx.configure()
        self.record = self.fx.kit / k.STATE / P.ENROLMENTS
        self.log = self.fx.base / 'sent.log'
        self.project = git_init(self.fx.base / 'alpha')

    def argv(self, *extra, project=None): return ('install', '--project', str(project or self.project), *extra)

    def process(self, stop, *argv):
        r = subprocess.run([sys.executable, '-B', '-c', DRIVER, str(ROOT / 'tools/projects.py'), A.LAUNCHCTL, str(self.log), str(stop),
                            argv[0], '--root', str(self.fx.kit), *argv[1:]], capture_output=True, text=True, timeout=120)
        if stop and r.returncode == -signal.SIGKILL: return None
        self.assertEqual('', r.stderr)
        return json.loads(r.stdout)

    def sent(self):
        """[(path, body)] of every archive write since the last call."""
        rows = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        self.log.unlink(missing_ok=True)
        return rows

    def rows(self): return json.loads(self.record.read_text())['enrolments'] if self.record.exists() else []

    def names(self): return [e['name'] for e in json.loads(self.fx.list_path.read_text())['projects']]

    def files(self):
        return self.fx.snapshot(self.record, self.fx.list_path, self.fx.mapping, self.fx.routes, self.project / 'AGENTS.local.md')

    def live(self, ident, sent):
        """The grants of these requests that the server still accepts: [(op, secret)]."""
        found = []
        for path, body in sent:
            if path != '/v1/grants': continue
            op, principal = body['ops'][0], body['principal_id']
            if any(self.fx.whoami(ident, op, principal, epoch, body['secret']) == 200 for epoch in range(1, 12)):
                found.append((op, body['secret']))
        return found

    def assert_finished(self, ident, sent, name='alpha'):
        """One archive project was ever asked for, only the grants in the credential files are live, no record is left."""
        self.assertEqual({ident}, {body['UUID'] for path, body in sent if path == '/v1/projects'})
        cap, (epoch, secret) = self.fx.creds(name)
        self.assertEqual([('capture', cap['secret']), ('search', secret)], sorted(self.live(ident, sent)))
        self.assertFalse(self.record.exists())
        listed = self.fx.ok('list')
        self.assertNotIn('unfinished_installs', listed)
        self.assertEqual([ident], [e['id'] for e in listed['projects'] if e['name'] == name])
        self.assertEqual('NOOP', self.fx.ok(*self.argv())['status'])

    def fail_at(self, step, *extra):
        P.FAULT = ('before-' + step, RuntimeError('injected'))
        try: return self.fx.blocked(*self.argv(*extra, '--apply'))
        finally: P.FAULT = None

    def test_kill_before_every_write_and_request_is_finished_by_the_same_command(self):
        stops, stop = [], 0
        while True:
            stop += 1
            with self.subTest(stop=stop):
                out = self.process(stop, *self.argv('--apply'))
                if out is None:
                    stops.append(Path(str(self.log) + '.stop').read_text())
                    recorded, sent = self.rows(), self.sent()
                    if any(path == '/v1/projects' for path, _ in sent) and 'alpha' not in self.names():
                        # The server knows a project: so does the kit, or the interrupted write brings its record back.
                        self.assertTrue(recorded or (self.fx.kit / k.STATE / P.MARKER).exists())
                    for _, body in sent:
                        for text in (self.fx.operator_secret, body.get('secret')):
                            if text and self.record.exists(): self.assertNotIn(text, self.record.read_text())
                    self.fx.ok('list')
                    again = self.process(0, *self.argv('--apply'))
                    self.assertIn(again['status'], ('APPLIED', 'NOOP'), again)
                    if recorded: self.assertEqual(recorded[0]['id'], again['project']['id'])
                    sent += self.sent()
                    self.fx.assert_no_secret(again, *(b['secret'] for _, b in sent if 'secret' in b))
                    self.assert_finished(again['project']['id'], sent)
                    self.assertTrue(A.worker_loaded('local.ai-factory.capture.alpha'))
                    self.fx.ok('remove', '--project', str(self.project), '--apply')
                    self.assertEqual([], self.live(again['project']['id'], sent))
            if out is not None: break
            self.assertLess(stop, 400)
        # The first run that was not killed: it must have reached its end. A failure here names the run and its full answer.
        with self.subTest(not_killed_at_stop=stop, answer=out, last_stops=stops[-3:]):
            self.assertEqual('APPLIED', out['status'], out)
            self.assert_finished(out['project']['id'], self.sent())
            self.assertEqual({'replace', 'unlink', 'rename', 'request', 'bootstrap'}, set(stops))
            self.assertGreaterEqual(stops.count('request'), 6)  # health, project, two consents, two grants

    def stopped_after(self, path, *argv):
        """Kill `argv` at the first event after the server accepted `path`; returns what was sent."""
        sent = []
        for stop in range(1, 400):
            self.assertIsNone(self.process(stop, *argv), 'finished before the wanted stop')
            new = self.sent(); sent += new
            if new and new[-1][0] == path: return sent
        self.fail('the wanted stop was not reached')

    def test_kill_twice_and_kill_while_dropping(self):
        sent = self.stopped_after('/v1/grants', *self.argv('--apply'))
        [row] = self.rows()
        self.assertEqual(['capture'], [op for op, _ in self.live(row['id'], sent)])  # live, and its secret is lost
        sent += self.stopped_after('/v1/grants', *self.argv('--apply'))
        drop = ('remove', '--id', row['id'], '--apply')
        sent += self.stopped_after('/v1/grants/revoke', *drop)
        self.assertEqual([row], self.rows())
        self.assertEqual('APPLIED', self.process(0, *drop)['status'])
        self.assertEqual({row['id']}, {b['UUID'] for p, b in sent if p == '/v1/projects'})
        self.assertEqual([], self.live(row['id'], sent)); self.assertFalse(self.record.exists())

    def test_remove_after_a_killed_capture_enable_revokes_its_lost_grant(self):
        capture = ('capture', '--project', str(self.project), '--enable')
        for killed in (True, False):
            with self.subTest(killed=killed):
                ident = self.fx.ok(*self.argv('--no-capture', '--apply'))['project']['id']
                names, sent = [f'p-{ident}-capture', f'p-{ident}-search'], []
                if killed:
                    sent = self.stopped_after('/v1/grants', *capture, '--apply', '--plan-id', self.fx.ok(*capture)['plan_id'])
                    self.assertEqual(['capture'], [op for op, _ in self.live(ident, sent)])
                plan = self.fx.ok('remove', '--project', str(self.project))['archive']
                self.assertEqual((names[1:], names[:1]), (plan['revoke'], plan['revoke_if_present']))
                done = self.fx.ok('remove', '--project', str(self.project), '--apply')['archive']
                self.assertEqual(names if killed else names[1:], done['revoke'])  # an absent grant is not reported as revoked
                self.assertNotIn('revoke_if_present', done)
                self.assertEqual([], self.live(ident, sent))

    def test_drop_keeps_the_record_when_a_revoke_is_refused(self):
        self.fail_at('list')
        before, real = self.files(), A.Server.request
        def request(server, method, path, body=None, headers=None):
            return (500, {'error': 'internal'}) if path == '/v1/grants/revoke' else real(server, method, path, body, headers)
        with patch.object(A.Server, 'request', request):
            self.assertIn('HTTP 500', self.fx.blocked('remove', '--project', str(self.project), '--apply')['reason'])
        self.assertEqual(before, self.files())

    def test_record_that_changes_after_the_plan_of_a_drop_is_refused_under_the_lock(self):
        self.fail_at('list')
        [row], real = self.rows(), P.operation
        changed = P.enrolment_bytes([{**row, 'name': 'renamed'}])
        @contextmanager
        def operation(*args):
            with real(*args) as restored:
                k.atomic(self.record, changed); yield restored
        with patch.object(P, 'operation', operation), patch.object(A.Server, 'revoke', side_effect=AssertionError('revoked')):
            self.assertIn('changed while planning', self.fx.blocked('remove', '--id', row['id'], '--apply')['reason'])
        self.assertEqual(changed, self.record.read_bytes())

    def test_lost_answer_after_the_server_accepted(self):
        real = A.Server.request
        for lost in ('/v1/projects', '/v1/consent', '/v1/grants', 'second /v1/grants'):
            with self.subTest(lost=lost):
                sent, dropped = [], []
                def request(server, method, path, body=None, headers=None):
                    answer = real(server, method, path, body, headers)
                    if method == 'POST': sent.append((path, body))
                    wanted = 2 if lost.startswith('second') else 1
                    if not dropped and [p for p, _ in sent].count(lost.split()[-1]) == wanted:
                        dropped.append(path); raise A.Blocked('archive server is not reachable (timed out)')
                    return answer
                before = self.files()
                with patch.object(A.Server, 'request', request):
                    out = self.fx.blocked(*self.argv('--apply'))
                    self.assertIn('repeat this command', out['reason'])
                    [row] = self.rows()
                    self.assertEqual({**before, str(self.record): self.record.read_bytes()}, self.files())
                    self.assertEqual([], self.live(row['id'], sent))  # a grant without an answer is revoked too
                    self.assertEqual('APPLIED', self.fx.ok(*self.argv('--apply'))['status'])
                self.assert_finished(row['id'], sent)
                self.fx.ok('remove', '--project', str(self.project), '--apply')

    def test_grant_that_cannot_be_revoked_is_named_and_replaced_by_the_repeat(self):
        real, sent = A.Server.request, []
        def request(server, method, path, body=None, headers=None):
            if path == '/v1/grants/revoke': raise A.Blocked('down')
            if method == 'POST': sent.append((path, body))
            return real(server, method, path, body, headers)
        with patch.object(A.Server, 'request', request): out = self.fail_at('list')
        [row] = self.rows()
        self.assertIn('MAY STILL BE LIVE', out['reason'])
        for principal in row['principals']: self.assertIn(principal, out['reason'])
        self.assertEqual(2, len(self.live(row['id'], sent)))
        with patch.object(A.Server, 'request', request):  # the repeat stops while they cannot be revoked
            self.assertIn('down', self.fx.blocked(*self.argv('--apply'))['reason'])
        self.assertEqual([row], self.rows())
        # A repeat that fails before it issues anything still leaves no lost grant alive.
        with patch.object(A.Server, 'consent', side_effect=A.Blocked('refused')): self.fx.blocked(*self.argv('--apply'))
        self.assertEqual([], self.live(row['id'], sent))
        self.assertEqual(row['id'], self.fx.ok(*self.argv('--apply'))['project']['id'])

    def test_repeat_with_other_inputs_is_refused_with_the_way_out(self):
        self.fail_at('list', '--name', 'first')
        [row] = self.rows()
        self.assertEqual({'id', 'name', 'root', 'endpoint', 'principals'}, set(row))
        self.assertEqual(0o600, self.record.stat().st_mode & 0o777)
        way, before = f"--id {row['id']} --apply", self.files()
        other = git_init(self.fx.base / 'other')
        credential = str(self.fx.credential('own'))
        for reason, argv in {
                'instead of ' + row['id']: self.argv('--id', str(uuid.uuid4())),
                '--name second instead of first': self.argv('--name', 'second'),
                'with --no-capture': self.argv('--no-capture'),
                'without the kit-managed archive access': self.argv('--capture-credential', credential),
                'belongs to the unfinished install': self.argv('--name', 'first', project=other),
                'this id or name': self.argv('--id', row['id'], project=other)}.items():
            for apply in ((), ('--apply',)):
                with self.subTest(reason=reason, apply=apply):
                    out = self.fx.blocked(*argv, *apply)
                    self.assertIn(reason, out['reason']); self.assertIn(way, out['reason'])
                    self.assertEqual(before, self.files())
        # Naming the recorded values is the same install; so is leaving the name out.
        plan = self.fx.ok(*self.argv('--id', row['id'], '--name', 'first'))
        self.assertIn('resumes', plan['archive'])
        self.assertEqual((row['id'], 'first'), (plan['project']['id'], plan['project']['name']))
        self.assertEqual(before, self.files())
        done = self.fx.ok(*self.argv('--apply'))
        self.assertEqual((row['id'], 'first'), (done['project']['id'], done['project']['name']))
        self.assertFalse(self.record.exists())

    def test_no_capture_choice_is_part_of_the_install(self):
        self.fail_at('list', '--no-capture')
        [row] = self.rows()
        self.assertEqual([f"p-{row['id']}-search"], row['principals'])
        self.assertIn('without --no-capture', self.fx.blocked(*self.argv('--apply'))['reason'])
        self.assertEqual(row['id'], self.fx.ok(*self.argv('--no-capture', '--apply'))['project']['id'])

    def test_dry_run_writes_nothing_and_list_names_the_unfinished_install(self):
        before = self.files()
        self.fx.ok(*self.argv())
        self.assertEqual(before, self.files())
        self.fail_at('list')
        [row], before = self.rows(), self.files()
        [shown] = self.fx.ok('list')['unfinished_installs']
        self.assertEqual({key: row[key] for key in ('id', 'name', 'root', 'principals')},
                         {key: shown[key] for key in ('id', 'name', 'root', 'principals')})
        self.assertIn(row['id'], shown['next'])
        self.fx.ok(*self.argv()); self.fx.ok('remove', '--project', str(self.project))
        self.assertEqual(before, self.files())

    def test_remove_drops_only_the_named_unfinished_install(self):
        self.fail_at('list')
        other = git_init(self.fx.base / 'other')
        P.FAULT = ('before-list', RuntimeError('injected'))
        self.fx.blocked(*self.argv('--apply', project=other)); P.FAULT = None
        first, second = self.rows()
        out = self.fx.ok('remove', '--project', str(self.project), '--apply')
        self.assertEqual((first['id'], first['principals']), (out['unfinished_install']['id'], out['archive']['revoke']))
        self.assertEqual([second], self.rows())
        # The dropped folder can be installed again under any name; the other install is still there to finish.
        self.fx.ok(*self.argv('--name', 'again', '--apply'))
        self.assertEqual([second], self.rows())
        self.fx.ok('remove', '--project', str(self.project), '--apply')
        self.assertEqual([second], self.rows())
        self.assertEqual(second['id'], self.fx.ok(*self.argv('--apply', project=other))['project']['id'])
        self.assertFalse(self.record.exists())

    def test_another_archive_endpoint(self):
        self.fail_at('list')
        [row] = self.rows()
        config = self.fx.kit / k.STATE / A.CONFIG
        raw = config.read_bytes()
        k.atomic(self.record, P.enrolment_bytes([{**row, 'endpoint': 'http://127.0.0.1:1'}]))
        out = self.fx.blocked(*self.argv('--apply'))
        self.assertIn('http://127.0.0.1:1', out['reason']); self.assertIn('project archive', out['reason'])
        self.assertIn('other_endpoint', self.fx.ok('remove', '--id', row['id'])['archive'])
        config.unlink()
        self.assertIn('kit-managed archive access', self.fx.blocked(*self.argv('--no-capture', '--apply'))['reason'])
        self.assertIn('configuration is absent', self.fx.blocked('remove', '--id', row['id'], '--apply')['reason'])
        k.atomic(config, raw)
        self.fx.ok('remove', '--id', row['id'], '--apply')
        self.assertFalse(self.record.exists())

    def test_record_that_changes_after_the_plan_is_refused_under_the_lock(self):
        self.fail_at('list')
        [row], real = self.rows(), P.A.Server.health
        def health(server):
            k.atomic(self.record, P.enrolment_bytes([{**row, 'name': 'renamed'}])); return real(server)
        with patch.object(A.Server, 'health', health):
            self.assertIn('unfinished installs changed', self.fx.blocked(*self.argv('--apply'))['reason'])

    def test_row_left_by_an_older_kit_never_revokes_the_listed_project(self):
        self.fail_at('list')
        raw = self.record.read_bytes(); [row] = self.rows()
        self.fx.ok(*self.argv('--apply'))
        k.atomic(self.record, raw)  # an older kit finished it with --id and does not know the record
        self.assertNotIn('unfinished_installs', self.fx.ok('list'))
        self.assertEqual('NOOP', self.fx.ok(*self.argv('--apply'))['status'])
        self.assertEqual('OK', P.check_projects(self.fx.kit)[-1]['status'])
        removed = self.fx.ok('remove', '--id', row['id'], '--apply')
        self.assertNotIn('unfinished_install', removed)
        self.assertFalse(self.record.exists())

    def test_unusable_record_stops_what_needs_it_but_not_the_list_or_a_finished_project(self):
        other = git_init(self.fx.base / 'other')
        self.fail_at('list')
        [row] = self.rows()
        for raw in (b'{', b'[]', k.encode({'schema': 2, 'enrolments': []}), k.encode({'schema': 1, 'enrolments': [{**row, 'root': 'alpha'}]}),
                    k.encode({'schema': 1, 'enrolments': [{**row, 'principals': ['p-foreign']}]}),
                    k.encode({'schema': 1, 'enrolments': [row, row]})):
            with self.subTest(raw=raw):
                k.atomic(self.record, raw)
                for argv in (self.argv('--apply'), ('remove', '--id', row['id'], '--apply'), ('remove', '--project', str(self.project))):
                    reason = self.fx.blocked(*argv)['reason']
                    for part in (str(self.record), 'may still be live', 'move it away'): self.assertIn(part, reason)
                self.assertEqual('NOT_READ', self.fx.ok('list')['unfinished_installs']['status'])
                self.assertEqual(raw, self.record.read_bytes())
                # A finished project can be removed; the record stays as it is and the answer says so.
                self.record.unlink(); self.fx.ok(*self.argv('--apply', project=other)); k.atomic(self.record, raw)
                removed = self.fx.ok('remove', '--project', str(other), '--apply')
                self.assertEqual('NOT_READ', removed['unfinished_installs']['status'])
                self.assertIn('may still be live', removed['unfinished_installs']['reason'])
                self.assertNotIn('other', self.names())
                self.assertEqual(raw, self.record.read_bytes())


if __name__ == '__main__':
    unittest.main()
