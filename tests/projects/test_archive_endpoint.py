"""The archive endpoint has one source, archive.json: hooks, port change and queue identity (T52 S2).

Both capture hooks run as real processes from a disposable kit tree against a fake loopback archive.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = Path('runtime', 'storage', 'deploy')
IDENT = '11111111-1111-4111-8111-111111111111'
DEFAULT = 'http://127.0.0.1:8780'
INVALID = {
    'not json': b'{', 'empty': b'', 'list': b'[]', 'no endpoint': b'{"schema":1}', 'no schema': b'{"endpoint":"http://127.0.0.1:18777"}',
    'other schema': b'{"schema":2,"endpoint":"http://127.0.0.1:18777"}',
    'duplicate key': b'{"schema":1,"endpoint":"http://127.0.0.1:1","endpoint":"http://127.0.0.1:18777"}',
    **{f'endpoint {value}': json.dumps({'schema': 1, 'endpoint': value}).encode() for value in (
        None, 18777, '', 'https://127.0.0.1:18777', 'http://localhost:18777', 'http://127.0.0.1', 'http://127.0.0.1:0',
        'http://127.0.0.1:65536', 'http://127.0.0.1:018777', 'http://127.0.0.1:18777/', 'http://127.0.0.1:18777\n',
        'http://127.0.0.1:18777@example.com', 'http://example.com:18777')}}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


T = load('archive_endpoint_base', ROOT / 'tests/projects/test_projects.py')
P, k, A = T.P, T.k, T.P.A
bridge = load('archive_endpoint_bridge', ROOT / DEPLOY / 'capture-bridge/capture_bridge.py')
Queue = bridge.Queue


class FakeArchive:
    """Acknowledges both capture routes the way the server does and records every request."""

    def __init__(self, port):
        self.requests, self.scopes = requests, scopes = [], []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                url = urlsplit(self.path); q = parse_qs(url.query)
                scope = [q['project'][0], q['source_instance'][0]]
                requests.append((url.path, self.headers['X-Principal-Id'], raw)); scopes.append(tuple(scope))
                if url.path.endswith('codex-event-v2'):
                    body = json.loads(raw)
                    end = 'prompt' if 'prompt' in body else 'assistant/' + hashlib.sha256(body['last_assistant_message'].encode()).hexdigest()
                    ids = [[*scope, body['session_id'], f"v2/{body['turn_id']}/{end}"]]
                else:
                    ids = [[*scope, r['sessionId'], r['uuid']] for r in map(json.loads, raw.splitlines())]
                self.send_response(200); self.send_header('X-AF-Codex-Contract', '2'); self.end_headers()
                self.wfile.write(json.dumps({'accepted': len(ids), 'committed': len(ids), 'redactions': None,
                                             'receipts': [json.dumps(i) for i in ids]}).encode())
        try:
            self.http = ThreadingHTTPServer(('127.0.0.1', port), Handler)
        except OSError:  # another process owns the port: any free one proves the same path
            self.http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.endpoint = f'http://127.0.0.1:{self.http.server_port}'
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown(); self.http.server_close()


class Hooks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve(); self.kit = self.base / 'kit'
        for name in ('capture-bridge', 'codex-capture'):
            shutil.copytree(ROOT / DEPLOY / name, self.kit / DEPLOY / name, ignore=shutil.ignore_patterns('__pycache__'))
        self.config = self.kit / k.STATE / 'archive.json'
        self.config.parent.mkdir(mode=0o700)
        self.private = self.base / 'private'; self.private.mkdir(mode=0o700)
        self.project = T.git_init(self.base / 'project')
        cred = self.private / 'agent.json'
        k.atomic(cred, json.dumps({'principal_id': 'fixture', 'epoch': 1, 'secret': 'SECRET_CANARY'}).encode())
        self.row = {'root': str(self.project), 'project': IDENT, 'source_instance': 'fixture', 'credential_file': str(cred)}
        self.queue = self.private / 'capture-queue'; self.status = self.private / 'status.log'
        self.claude_map = self.private / 'claude.json'; self.codex_map = self.private / 'codex.json'
        k.atomic(self.claude_map, k.encode({'schema': 1, 'projects': [
            {**self.row, 'queue_dir': str(self.queue), 'status_file': str(self.status)}]}))
        k.atomic(self.codex_map, k.encode({'projects': [self.row]}))
        self.transcript = self.private / 'transcript.jsonl'
        self.transcript.write_text('\n'.join(json.dumps(
            {'type': role, 'uuid': uid, 'parentUuid': parent, 'sessionId': 'session', 'message': {'role': role, 'content': text}})
            for role, uid, parent, text in (('user', 'u1', '', 'question'), ('assistant', 'a1', 'u1', 'answer'))) + '\n')

    def write(self, raw, mode=0o600):
        if not isinstance(raw, bytes): raw = json.dumps({'schema': 1, 'endpoint': raw}).encode()
        k.atomic(self.config, raw, mode)

    def run_hook(self, script, args, event, **env):
        clean = {key: value for key, value in os.environ.items() if not key.startswith(('AF_CAPTURE_', 'AF_CODEX_'))}
        r = subprocess.run([sys.executable, '-I', '-B', str(self.kit / DEPLOY / script), *args], env={**clean, **env},
                           input=json.dumps({'cwd': str(self.project), 'session_id': 'session', **event}),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual((0, ''), (r.returncode, r.stdout), r.stderr)  # the host session is never blocked
        for private in ('SECRET_CANARY', 'answer', 'question'): self.assertNotIn(private, r.stderr)
        return r.stderr

    def claude(self):
        return self.run_hook('capture-bridge/claude_capture_dispatcher.py', ['--mapping', str(self.claude_map)],
                             {'hook_event_name': 'Stop', 'transcript_path': str(self.transcript)})

    def codex(self, **env):
        err = self.run_hook('codex-capture/codex_capture_catcher.py', [], {
            'hook_event_name': 'Stop', 'turn_id': 'turn', 'stop_hook_active': False, 'last_assistant_message': 'answer'},
            AF_CODEX_CATCHER_MAP=str(self.codex_map), **env)
        return json.loads(err.split('af-codex-capture ')[-1])

    def queue_names(self):
        return {p.name for p in self.queue.glob('*.sqlite3')} if self.queue.exists() else set()

    def scopes(self, endpoint):
        base = {'endpoint': endpoint, 'project': IDENT, 'source': 'fixture', 'principal': 'agent:fixture'}
        return {hashlib.sha256(json.dumps(s, sort_keys=True).encode()).hexdigest() + '.sqlite3'
                for s in (base, {'provider': 'codex-hook-v2', **base})}

    def test_both_hooks_deliver_to_the_recorded_port(self):
        server = FakeArchive(18777); self.addCleanup(server.close)
        self.write(server.endpoint)
        self.claude()
        self.assertTrue(json.loads(self.status.read_text().splitlines()[-1])['delivered'])
        self.assertTrue(self.codex()['delivered'])
        self.assertEqual([('/v1/capture/claude-code', 'fixture'), ('/v1/capture/codex-event-v2', 'fixture')],
                         [r[:2] for r in server.requests])
        # The recorded string itself keys the queues, so a worker given the same string shares them.
        self.assertEqual(self.scopes(server.endpoint), self.queue_names())
        self.assertTrue(self.codex(AF_CODEX_ENDPOINT=server.endpoint)['deduplicated'])
        self.assertEqual('endpoint refused', self.codex(AF_CODEX_ENDPOINT=DEFAULT)['error'])
        self.assertEqual(2, len(server.requests))

    def test_invalid_configuration_delivers_nothing_and_says_so(self):
        server = FakeArchive(18777); self.addCleanup(server.close)
        good = json.dumps({'schema': 1, 'endpoint': server.endpoint}).encode()
        def refused(name):
            with self.subTest(name):
                self.assertIn('"error": "ArchiveConfigError"', self.claude())
                self.assertEqual('invalid archive configuration', json.loads(self.status.read_text().splitlines()[-1])['error'])
                self.assertEqual('invalid archive configuration', self.codex()['error'])
        self.write(b'{'); refused('not json')
        self.write(good, 0o644); refused('readable by others')
        self.write(b'{"schema":1,"endpoint":"http://localhost:%d"}' % server.http.server_port); refused('other host')
        self.config.unlink(); self.config.symlink_to(self.base / 'absent'); refused('dangling link')
        self.assertEqual([], server.requests); self.assertEqual(set(), self.queue_names())

    def test_unenrolled_directory_never_reads_the_configuration(self):
        self.write(b'{'); self.project = T.git_init(self.base / 'other')
        self.assertIn('"status": "unenrolled"', self.claude())
        self.assertEqual('cwd not mapped', self.codex()['skipped'])

    def test_kit_without_configuration_keeps_todays_endpoint_and_queues(self):
        # Observed through the arguments the dispatcher hands to the bridge and the catcher's queue: port 8780 is never contacted.
        copy = load('endpoint_dispatcher_copy', self.kit / DEPLOY / 'capture-bridge/claude_capture_dispatcher.py')
        event = json.dumps({'hook_event_name': 'Stop', 'cwd': str(self.project)}).encode()
        for recorded in (None, DEFAULT):
            if recorded: self.write(recorded)
            with patch.object(copy.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
                copy.dispatch(event, str(self.claude_map))
            self.assertEqual(DEFAULT, run.call_args.kwargs['env']['AF_CAPTURE_ENDPOINT'])
            probe = ('import sys,os;sys.path.insert(0,sys.argv[1]);import codex_capture_catcher as c;'
                     'c.post_bytes=lambda endpoint,*a:print(endpoint) or {"error":"fixture"};'
                     'c.deliver(c.load_mapping(sys.argv[2])[0],{},{"schema_version":2,"hook_event_name":"Stop","session_id":"s",'
                     '"turn_id":sys.argv[3],"last_assistant_message":"x","stop_hook_active":False})')
            r = subprocess.run([sys.executable, '-B', '-c', probe, str(self.kit / DEPLOY / 'codex-capture'),
                                str(self.codex_map), 'recorded' if recorded else 'absent'], capture_output=True, text=True, timeout=30)
            self.assertEqual(DEFAULT + '\n', r.stdout, r.stderr)
        self.assertTrue(self.queue_names() < self.scopes(DEFAULT)); self.assertEqual(1, len(self.queue_names()))


class Reader(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / 'archive.json'

    def test_only_an_absent_file_means_the_default(self):
        self.assertEqual('fallback', bridge.archive_endpoint('fallback', self.path))
        for name, raw in INVALID.items():
            with self.subTest(name):
                k.atomic(self.path, raw)
                with self.assertRaises(bridge.ArchiveConfigError): bridge.archive_endpoint(path=self.path)
        self.path.unlink(); os.mkfifo(self.path, 0o600)
        with self.assertRaises(bridge.ArchiveConfigError): bridge.archive_endpoint(path=self.path)

    def test_outside_a_kit_layout_the_default_applies(self):
        with patch.object(bridge, '__file__', '/x/capture_bridge.py'):
            self.assertEqual(DEFAULT, bridge.archive_endpoint())

    def test_the_writer_and_the_hooks_accept_the_same_form(self):
        self.assertEqual(bridge.ENDPOINT_FORM.pattern, A.ENDPOINT_FORM.pattern)
        self.assertEqual(bridge.DEFAULT_ENDPOINT, A.ENDPOINT)


class PortChange(T.Base):
    """`project archive` refuses an endpoint change while a recorded route has undelivered rows."""
    NEW = 'http://127.0.0.1:18777'

    def setUp(self):
        super().setUp()
        self.ok('migrate', '--apply')
        self.config = self.kit / k.STATE / A.CONFIG
        self.route = next(iter(P.load(self.kit)['routes'].values()))
        self.dirs = {name: self.cf.private / name for name in ('capture', 'search')}
        for d in self.dirs.values(): d.mkdir(mode=0o700)
        self.token = self.cf.private / 'operator.json'; k.atomic(self.token, b'{}')
        k.atomic(Path(self.route['credential_file']), json.dumps({'principal_id': 'fixture', 'epoch': 1, 'secret': 'SECRET_CANARY'}).encode())
        self.ident = next(iter(P.load(self.kit)['routes']))

    def keyed(self, endpoint, key='row', codex=False, directory=None):
        """A row in the queue a real hook of the recorded route uses for this endpoint."""
        scope = {'endpoint': endpoint, 'project': self.ident, 'source': self.route['source_instance'], 'principal': 'agent:fixture'}
        q = Queue(directory or self.route['queue_dir'], {'provider': 'codex-hook-v2', **scope} if codex else scope); self.addCleanup(q.close)
        q.enqueue(key, b'{}', 1)
        return q

    def record(self, endpoint):
        k.atomic(self.config, k.encode({'schema': 1, 'endpoint': endpoint}))

    def endpoint(self):
        return json.loads(self.config.read_text())['endpoint']

    def rows(self):
        return sum(q[0] + q[1] for q in A.undelivered([self.route['queue_dir']], {}).values())

    def args(self, endpoint):
        return ('archive', '--endpoint', endpoint, '--operator-secret-file', str(self.token), '--worker', 'none',
                '--capture-dir', str(self.dirs['capture']), '--search-dir', str(self.dirs['search']),
                '--search-routes', str(self.kit / A.SEARCH_CLIENT.replace('archive_search.py', 'search-routes.json')))

    def enqueue(self, directory, key='row', endpoint=DEFAULT):
        q = Queue(directory, {'endpoint': endpoint, 'project': 'p'}); self.addCleanup(q.close)
        q.enqueue(key, b'{}', 1)
        return q

    def test_waiting_and_blocked_rows_refuse_the_change_until_delivered(self):
        beside = Path(self.route['credential_file']).parent / 'capture-queue'  # the Codex default
        for directory in (self.route['queue_dir'], beside):
            with self.subTest(directory):
                q = self.enqueue(directory)
                before = self.snapshot(self.config)
                for apply in ((), ('--apply',)):
                    self.assertIn('1 undelivered', self.blocked(*self.args(self.NEW), *apply)['reason'])
                item = q.claim(); self.assertEqual('blocked', q.finish(item, {'http_status': 403}))
                reason = self.blocked(*self.args(self.NEW), '--apply')['reason']
                self.assertIn('--retry-blocked', reason); self.assertIn(DEFAULT, reason)
                self.assertEqual(before, self.snapshot(self.config))
                q.retry_blocked(); self.assertEqual('done', q.finish(q.claim(), {'delivered': True}))
        out = self.ok(*self.args(self.NEW), '--apply')
        self.assertIn('endpoint_change', out)
        self.assertEqual(self.NEW, json.loads(self.config.read_text())['endpoint'])

    def test_same_endpoint_is_not_a_change(self):
        self.enqueue(self.route['queue_dir'])
        out = self.ok(*self.args(DEFAULT), '--apply')  # no archive.json yet: the hooks already use 8780
        self.assertEqual('APPLIED', out['status']); self.assertNotIn('endpoint_change', out)
        self.assertEqual('NOOP', self.ok(*self.args(DEFAULT), '--apply')['status'])
        self.assertIn('undelivered', self.blocked(*self.args(self.NEW), '--apply')['reason'])

    def test_rows_that_arrive_after_the_plan_are_seen_under_the_lock(self):
        real = P.operation
        def late(*a):
            self.enqueue(self.route['queue_dir'])
            return real(*a)
        with patch.object(P, 'operation', side_effect=late):
            self.assertIn('undelivered', self.blocked(*self.args(self.NEW), '--apply')['reason'])
        self.assertFalse(self.config.exists())

    def test_unreadable_endpoint_or_queue_is_not_guessed(self):
        k.atomic(self.config, b'{')
        self.ok(*self.args(self.NEW))  # nothing queued: the file can simply be rewritten
        self.enqueue(self.route['queue_dir'], endpoint=self.NEW)
        self.assertIn('correct "endpoint" in archive.json', self.blocked(*self.args(self.NEW), '--apply')['reason'])
        k.atomic(self.config, k.encode({'schema': 1, 'endpoint': self.NEW}))  # the way out the message names
        self.assertEqual('APPLIED', self.ok(*self.args(self.NEW), '--apply')['status'])
        (Path(self.route['queue_dir']) / 'broken.sqlite3').write_bytes(b'not a database' * 100)
        self.assertIn('cannot be read', self.blocked(*self.args(DEFAULT), '--apply')['reason'])

    def test_rows_keyed_to_the_new_endpoint_do_not_refuse_the_change(self):
        # What a release that always posted to 8780 leaves on a host whose archive uses another port.
        self.record(self.NEW)
        self.keyed(DEFAULT); self.keyed(DEFAULT, codex=True)
        self.assertEqual({'endpoint_in_use': self.NEW, 'rows': [{'endpoint': DEFAULT, 'waiting': 2, 'blocked': 0}]},
                         self.ok('list')['undelivered_elsewhere'])
        out = self.ok(*self.args(DEFAULT), '--apply')
        self.assertIn('endpoint_change', out); self.assertNotIn('left_undelivered', out)
        self.assertEqual((DEFAULT, 2), (self.endpoint(), self.rows()))
        self.assertNotIn('undelivered_elsewhere', self.ok('list'))

    def test_refusal_names_the_endpoint_of_each_row(self):
        self.record(self.NEW)
        self.keyed(self.NEW); self.keyed(DEFAULT); self.keyed('http://127.0.0.1:18888')
        reason = self.blocked(*self.args('http://127.0.0.1:19999'))['reason']
        for part in ('3 undelivered', f'1 waiting and 0 blocked for {self.NEW};', f'1 waiting and 0 blocked for {DEFAULT};',
                     '1 waiting and 0 blocked for ' + P.UNIDENTIFIED, '--leave-undelivered 3'):
            self.assertIn(part, reason)
        self.assertNotIn('18888', reason); self.assertNotIn('SECRET_CANARY', reason)

    def test_permanently_blocked_row_is_left_only_by_its_exact_count(self):
        q = self.keyed(DEFAULT); q.finish(q.claim(), {'http_status': 403})
        self.keyed(DEFAULT, 'second')
        queues = {p: p.read_bytes() for p in Path(self.route['queue_dir']).glob('*.sqlite3')}
        reason = self.blocked(*self.args(self.NEW), '--apply')['reason']
        self.assertIn(f'1 waiting and 1 blocked for {DEFAULT}', reason); self.assertIn('--leave-undelivered 2', reason)
        for wrong in ('-1', '0', '1', '3'):
            with self.subTest(wrong):
                self.assertIn('2 undelivered', self.blocked(*self.args(self.NEW), '--leave-undelivered', wrong, '--apply')['reason'])
        self.assertFalse(self.config.exists())
        left = [{'endpoint': DEFAULT, 'waiting': 1, 'blocked': 1}]
        accept = (*self.args(self.NEW), '--leave-undelivered', '2')
        plan = self.ok(*accept)
        self.assertEqual(left, plan['left_undelivered']); self.assertTrue(plan['status'].startswith('PLANNED'))
        self.assertFalse(self.config.exists())
        out = self.ok(*accept, '--apply')
        self.assertEqual(('APPLIED', left), (out['status'], out['left_undelivered']))
        self.assertEqual(queues, {p: p.read_bytes() for p in queues})  # nothing deleted or changed
        self.assertEqual({'endpoint_in_use': self.NEW, 'rows': left}, self.ok('list')['undelivered_elsewhere'])
        self.assertEqual('NOOP', self.ok(*accept, '--apply')['status'])
        self.assertEqual('APPLIED', self.ok(*self.args(DEFAULT), '--apply')['status'])  # and back: the rows are served again

    def test_count_without_rows_left_behind_is_refused(self):
        self.keyed(self.NEW)
        self.assertIn('no row would stay behind', self.blocked(*self.args(self.NEW), '--leave-undelivered', '1', '--apply')['reason'])
        self.assertFalse(self.config.exists())

    def test_accepted_count_is_checked_again_under_the_lock(self):
        q = self.keyed(DEFAULT); real = P.operation
        def late(*a):
            self.keyed(DEFAULT, 'late')
            return real(*a)
        with patch.object(P, 'operation', side_effect=late):
            reason = self.blocked(*self.args(self.NEW), '--leave-undelivered', '1', '--apply')['reason']
        self.assertIn('--leave-undelivered 1 does not match: 2 undelivered', reason)
        self.assertFalse(self.config.exists())
        def delivered(*a):
            while True:
                item = q.claim()
                if item is None: return real(*a)
                q.finish(item, {'delivered': True})
        with patch.object(P, 'operation', side_effect=delivered):
            self.assertIn('no row would stay behind',
                          self.blocked(*self.args(self.NEW), '--leave-undelivered', '2', '--apply')['reason'])
        self.assertFalse(self.config.exists())

    def test_host_on_8780_sees_no_new_report(self):
        self.keyed(DEFAULT); self.keyed(DEFAULT, codex=True)
        for recorded in (None, DEFAULT):
            if recorded: self.record(recorded)
            self.assertNotIn('undelivered_elsewhere', self.ok('list'))
        plan = self.ok(*self.args(DEFAULT))
        self.assertNotIn('left_undelivered', plan); self.assertNotIn('endpoint_change', plan)

    def test_waiting_codex_row_of_an_unknown_source_is_not_reported_as_stranded(self):
        q = Queue(self.route['queue_dir'], {'provider': 'codex-hook-v2', 'endpoint': DEFAULT, 'project': self.ident,
                                            'source': 'codex-own-name', 'principal': 'agent:fixture'}); self.addCleanup(q.close)
        q.enqueue('row', b'{}', 1)
        out = self.ok('list')
        self.assertEqual({'waiting': 1, 'blocked': 0}, out['undelivered_unidentified'])
        self.assertNotIn('undelivered_elsewhere', out)

    def test_list_survives_an_unreadable_queue(self):
        self.keyed(DEFAULT)
        (Path(self.route['queue_dir']) / 'broken.sqlite3').write_bytes(b'not a database' * 100)
        out = self.ok('list')
        self.assertEqual('NOT_READ', out['undelivered_elsewhere']['status']); self.assertEqual(1, len(out['projects']))

    def test_reinstall_with_old_id_retries_the_blocked_turn(self):
        entry = P.find(P.load(self.kit), ident=self.ident)
        q = self.keyed(DEFAULT)
        self.assertEqual('blocked', q.finish(q.claim(), {'http_status': 403}))
        self.ok('remove', '--project', entry['root'], '--apply')
        self.ok('install', '--project', entry['root'], '--id', entry['id'], '--name', entry['name'],
                '--capture-credential', self.route['credential_file'], '--source-instance', self.route['source_instance'],
                '--capture-queue', self.route['queue_dir'], '--apply')
        doc = P.load(self.kit)
        self.ident = P.find(doc, root=Path(entry['root']))['id']
        self.route = doc['routes'][self.ident]
        reopened = self.keyed(DEFAULT, 'later')
        self.assertEqual(1, reopened.retry_blocked())
        self.assertEqual(0, q.status()['blocked'])

    def test_rows_of_a_removed_project_still_count(self):
        self.keyed(DEFAULT)
        for e in P.load(self.kit)['projects']: self.ok('remove', '--project', e['root'], '--apply')
        self.assertEqual({}, P.load(self.kit)['routes'])
        self.assertIn(f'1 waiting and 0 blocked for {DEFAULT}', self.blocked(*self.args(self.NEW), '--apply')['reason'])
        Queue(self.dirs['capture'] / 'capture-queue', {'endpoint': 'gone'}).close()
        self.record(DEFAULT)
        k.atomic(self.config, k.encode({**json.loads(self.config.read_text()), 'capture_dir': str(self.dirs['capture'])}))
        self.enqueue(self.dirs['capture'] / 'capture-queue')  # the default queue of kit-managed access
        self.assertIn('2 undelivered', self.blocked(*self.args(self.NEW), '--apply')['reason'])

    def test_configuration_accepts_only_the_form_the_hooks_accept(self):
        for value in ('http://127.0.0.1:08780', 'HTTP://127.0.0.1:8780', 'http://127.0.0.1:8780?', 'http://127.0.0.1:0', 'http://127.0.0.1:65536'):
            with self.subTest(value):
                self.assertIn('must be http://127.0.0.1:<port>', self.blocked(*self.args(value))['reason'])


class PortChangeWithoutProjectList(T.Base):
    """Capture registered, `project migrate` not run yet: the registration rows name the queues."""

    def test_registration_rows_are_checked(self):
        self.assertFalse(self.list_path.exists())
        q = Queue(self.cf.spec['projects'][0]['queue_dir'], {'endpoint': DEFAULT}); self.addCleanup(q.close)
        q.enqueue('row', b'{}', 1)
        with self.assertRaisesRegex(P.Blocked, '1 undelivered'):
            P.check_endpoint_change(self.kit, self.kit / k.STATE / A.CONFIG, 'http://127.0.0.1:18777', None)
        self.assertEqual({'waiting': 1, 'blocked': 0}, self.ok('list')['undelivered_unidentified'])


class RollbackWayOut(T.Base):
    """The way out named by the refused rollback works through the real commands."""
    capture = False

    def test_turning_capture_off_unblocks_the_rollback(self):
        self.cf.release('2', reads_endpoint=False); self.assertEqual('APPLIED', self.cf.apply()['status'])
        self.ok('migrate', '--apply')
        self.cf.release('3'); tx = self.cf.apply(False)['transaction']
        k.atomic(self.kit / k.STATE / A.CONFIG, k.encode({'schema': 1, 'endpoint': 'http://127.0.0.1:18777'}))

        def rollback(*extra):
            r = subprocess.run([sys.executable, '-B', str(ROOT / 'tools/kit.py'), 'rollback', '--root', str(self.kit),
                                '--transaction', tx, *extra], capture_output=True, text=True, timeout=60)
            return json.loads(r.stdout)
        self.assertIn('ARCHIVE_ENDPOINT_BLOCKS_ROLLBACK', rollback()['reason'])
        for entry in P.load(self.kit)['projects']: self.ok('remove', '--project', entry['root'], '--apply')
        plan = rollback()
        self.assertEqual('PLANNED', plan['status'], plan)
        self.assertEqual('ROLLED_BACK', rollback('--execute', '--exclusive-window', '--plan-id', plan['plan_id'])['status'])


if __name__ == '__main__':
    unittest.main()
