"""The one capture worker of a kit (T52 S6 step 2): the process, `project worker`, and the guard in kit.py.

The worker runs as a real process from a disposable kit tree against a fake loopback archive. launchctl and systemctl are recording
fakes that can refuse each call; no real supervisor, home or kit is used, so what a real systemd or launchd does with these
calls is not proven here. Every wait has a limit and every process is ended.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = Path('runtime/storage/deploy')
sys.path.insert(0, str(ROOT / 'tests'))
from native_trust import native_trust, trust_link  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


T = load('capture_worker_base', ROOT / 'tests/projects/test_projects.py')
P, k, A = T.P, T.k, T.P.A
bridge = load('capture_worker_bridge', ROOT / DEPLOY / 'capture-bridge/capture_bridge.py')
catcher = load('capture_worker_catcher', ROOT / k.CODEX_CATCHER)
W = load('capture_worker_module', ROOT / k.CAPTURE_WORKER)
LIMIT = 30  # seconds for anything a test waits for

# Shorter times, set before the real main(): the interval, the POST limits and the limit of one row.
RUNNER = """
import sys
sys.path.insert(0, sys.argv[1])
import capture_worker as w
w.INTERVAL, w.LIMITS, w.ROW_DEADLINE = 0, (float(sys.argv[3]), float(sys.argv[3])), float(sys.argv[4])
sys.exit(w.main(['--kit', sys.argv[2]]))
"""

FAKE_SYSTEMCTL = """#!/bin/sh
d='{d}'; units="$HOME/.config/systemd/user"; unit="$units/ai-factory-capture.service"; link="$units/default.target.wants/ai-factory-capture.service"
[ "$1" = --user ] && [ -n "$XDG_RUNTIME_DIR" ] || exit 98
shift
echo "$@" >> "$d/calls"
[ "$1" = restart ] && echo "$XDG_RUNTIME_DIR" > "$d/restarted-by"
[ -e "$d/refuse-$1" ] && exit 1
case "$1" in
  show) echo Version=255 ;;
  daemon-reload) if [ -e "$unit" ]; then cp "$unit" "$d/known"; else rm -f "$d/known"; fi ;;
  enable) [ -e "$unit" ] || exit 1; mkdir -p "$units/default.target.wants"; ln -sf "$unit" "$link" ;;
  disable) [ -e "$unit" ] || exit 1; rm -f "$link" ;;
  restart) [ -e "$d/known" ] || exit 5; cp "$d/known" "$d/running" ;;
  stop) [ -e "$d/running" ] || exit 5; rm "$d/running" ;;
  is-active) [ -e "$d/word" ] && {{ cat "$d/word"; exit 3; }}; [ -e "$d/running" ] && {{ echo active; exit 0; }}; echo inactive; exit 3 ;;
  is-enabled) [ -L "$link" ] && {{ echo enabled; exit 0; }}; echo disabled; exit 1 ;;
  *) exit 99 ;;
esac
"""
FAKE_LAUNCHCTL = """#!/bin/sh
d='{d}'
echo "$@" >> "$d/calls"
[ -e "$d/refuse-$1" ] && exit 1
case "$1" in
  print) [ "${{2##*/}}" = local.ai-factory.capture-worker ] && [ -e "$d/running" ] ;;
  bootstrap) [ -e "$d/running" ] && exit 5; cp "$3" "$d/running" ;;
  bootout) rm "$d/running" ;;
  *) exit 99 ;;
esac
"""


class Archive:
    """Acknowledges both capture routes; `how[source]` is 'ok', an HTTP error code, or seconds to wait before the answer."""

    def __init__(self):
        self.how, self.seen, self.lock = how, seen, lock = {}, [], threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length'])); q = parse_qs(urlsplit(self.path).query)
                project, source = q['project'][0], q['source_instance'][0]; answer = how.get(source, 'ok')
                with lock: seen.append((source, project, self.headers['X-Principal-Id'], time.monotonic()))
                if isinstance(answer, float): time.sleep(answer)
                if 'codex' in self.path:
                    body = json.loads(raw)
                    ids = [[project, source, body['session_id'], 'v2/%s/assistant/%s' % (
                        body['turn_id'], hashlib.sha256(body['last_assistant_message'].encode()).hexdigest())]]
                else:
                    ids = [[project, source, r['sessionId'], r['uuid']] for r in map(json.loads, raw.splitlines())]
                try:
                    self.send_response(answer if isinstance(answer, int) else 200); self.send_header('X-AF-Codex-Contract', '2'); self.end_headers()
                    self.wfile.write(json.dumps({'accepted': len(ids), 'committed': len(ids), 'redactions': None, 'receipts': [json.dumps(i) for i in ids]}).encode())
                except OSError: pass
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), Handler); self.http.daemon_threads = True
        self.endpoint = f'http://127.0.0.1:{self.http.server_port}'
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self): self.http.shutdown(); self.http.server_close()


class Process(unittest.TestCase):
    """The worker itself: two projects, both providers."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve(); self.kit = self.base / 'kit with space'
        for name in ('capture-bridge', 'codex-capture'):
            shutil.copytree(ROOT / DEPLOY / name, self.kit / DEPLOY / name, ignore=shutil.ignore_patterns('__pycache__'))
        self.state = self.kit / k.STATE; self.state.mkdir(mode=0o700)
        self.archive = Archive(); self.addCleanup(self.archive.close)
        self.private = self.base / 'private'; self.private.mkdir(mode=0o700)
        self.map, self.codex_map = self.private / 'map.json', self.state / 'codex-capture.json'
        self.rows = {name: self.row(name, n) for n, name in enumerate(('alpha', 'beta'), 1)}
        self.config(); k.atomic(self.state / 'capture-registration.json', k.encode({'spec': {'mapping_path': str(self.map)}}))
        self.write_maps('alpha', 'beta')
        self.log = self.base / 'log'

    def row(self, name, n):
        folder = self.private / name; folder.mkdir(mode=0o700); (self.base / name).mkdir()
        k.atomic(folder / 'c.json', json.dumps({'principal_id': 'p-' + name, 'epoch': 1, 'secret': 'SECRET_CANARY'}).encode())
        return {'root': str(self.base / name), 'project': f'{n}1111111-1111-4111-8111-111111111111', 'credential_file': str(folder / 'c.json')}

    def config(self, kind='none', endpoint=None):
        k.atomic(self.state / 'archive.json', k.encode({'schema': 1, 'endpoint': endpoint or self.archive.endpoint, 'worker': {'kind': kind}}))

    def write_maps(self, *names):
        k.atomic(self.map, self.claude(*names)); k.atomic(self.codex_map, self.codex(*names))

    def claude(self, *names):
        return k.encode({'schema': 1, 'projects': [{**self.rows[n], 'source_instance': 'claude-' + n, 'queue_dir': str(self.private / n / 'capture-queue'),
                                                    'status_file': str(self.private / n / 'status')} for n in names]})

    def codex(self, *names):
        return k.encode({'schema': 1, 'routing': 'git-root', 'hook': {}, 'projects': [{**self.rows[n], 'source_instance': 'codex-' + n} for n in names]})

    def queue(self, source):
        name = source.split('-', 1)[1]; row = self.rows[name]
        scope = {'endpoint': self.archive.endpoint, 'project': row['project'], 'source': source, 'principal': 'agent:p-' + name}
        return bridge.Queue(self.private / name / 'capture-queue', {**scope, 'provider': 'codex-hook-v2'} if source.startswith('codex') else scope)

    def put(self, source, turn='t1'):
        queue = self.queue(source)
        if source.startswith('codex'):
            key, raw, _ = catcher.freeze_event({'hook_event_name': 'Stop', 'session_id': 's', 'turn_id': turn, 'stop_hook_active': False,
                                                'last_assistant_message': 'TEXT_CANARY'})
        else:
            key, raw = bridge.canonical_body([{'type': 'user', 'uuid': turn, 'parentUuid': '', 'sessionId': 's', 'message': {
                'role': 'user', 'content': [{'type': 'text', 'text': 'TEXT_CANARY'}]}}])
        queue.enqueue(key, raw, 1); queue.close()

    def items(self, source):
        queue = self.queue(source)
        try: return [(r['state'], r['attempts'], r['reason'], r['lease']) for r in queue.db.execute('SELECT * FROM items ORDER BY created')]
        finally: queue.close()

    def start(self, limit=5, row=30, **env):
        out = open(self.log, 'ab'); self.addCleanup(out.close)
        clean = {key: value for key, value in os.environ.items() if not key.startswith('AF_')}
        self.process = subprocess.Popen([sys.executable, '-I', '-B', '-c', RUNNER, str(self.kit / DEPLOY / 'capture-bridge'), str(self.kit), str(limit), str(row)],
                                        env={**clean, **env}, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        self.addCleanup(self.end, self.process)
        return self.process

    @staticmethod
    def end(process):
        if process.poll() is None: process.kill()
        process.wait(10)

    def until(self, check, what):
        end = time.monotonic() + LIMIT
        while time.monotonic() < end:
            if check(): return
            self.assertIsNone(self.process.poll(), self.log.read_text())
            time.sleep(.05)
        self.fail(what + '\n' + self.log.read_text())

    def done(self, *sources):
        self.until(lambda: all({i[0] for i in self.items(s)} == {'done'} for s in sources), 'not delivered: %s' % (sources,))

    def finish(self):
        """SIGTERM ends it with 0; nothing private is in its output."""
        self.process.send_signal(signal.SIGTERM)
        self.assertEqual(0, self.process.wait(LIMIT), self.log.read_text())
        text = self.log.read_text()
        for word in ('SECRET_CANARY', 'TEXT_CANARY', str(self.base)): self.assertNotIn(word, text)
        return text

    ALL = ('claude-alpha', 'claude-beta', 'codex-alpha', 'codex-beta')

    def test_both_providers_of_two_projects(self):
        for source in self.ALL: self.put(source)
        self.start(AF_CAPTURE_ENDPOINT='http://127.0.0.1:1', AF_CAPTURE_OPERATOR_SECRET_FILE='/x', AF_CODEX_QUEUE_DIR='/x', AF_CAPTURE_STATUS_FILE=str(self.base / 'no'))
        self.done(*self.ALL)
        self.assertEqual({(s, self.rows[s.split('-')[1]]['project'], 'p-' + s.split('-')[1]) for s in self.ALL}, {x[:3] for x in self.archive.seen})
        row = json.loads(self.claude('alpha'))['projects'][0]
        self.assertTrue(A.worker_serves(self.archive.endpoint, row['project'], row))  # so the Claude hook only enqueues
        self.assertIn('"stopped"', self.finish()); self.assertFalse((self.base / 'no').exists())
        self.assertEqual([], [p.name for p in self.state.glob('codex-hooks-*')])  # those lines prove the hooks, not the worker

    def test_one_item_per_row_and_cycle(self):
        for turn in ('t1', 't2', 't3'): self.put('claude-alpha', turn); self.put('codex-beta', turn)
        self.start(); self.done('claude-alpha', 'codex-beta'); self.finish()
        order = [x[0] for x in self.archive.seen]
        self.assertEqual(['claude-alpha', 'codex-beta'] * 3, order)

    def test_a_failing_or_silent_row_does_not_stop_the_others(self):
        """Refused, slower than the POST limit, no credential: each item ends with a reason and without a lease."""
        self.archive.how.update({'claude-alpha': 503, 'codex-alpha': 6.0})
        for source in self.ALL: self.put(source)
        self.start(limit=1)
        self.done('claude-beta', 'codex-beta')
        for source, reason in (('claude-alpha', 'http_503'), ('codex-alpha', 'transport_or_invalid_ack')):
            self.until(lambda: self.items(source)[0][::2] == ('pending', reason) and self.items(source)[0][3] is None, 'left leased: ' + source)
        self.archive.how.clear(); (self.private / 'alpha/c.json').unlink()
        for source in ('claude-beta', 'codex-beta'): self.put(source, 't2')
        self.done('claude-beta', 'codex-beta')
        self.finish()

    def test_a_row_whose_folder_or_credential_is_gone(self):
        """Missing, or a symbolic link now: that row of both providers is skipped and named once, the others go out, and it returns by itself."""
        self.start(); turn = 0; moved = self.base / 'moved'
        for path, what in ((self.base / 'alpha', 'root'), (self.private / 'alpha/c.json', 'credential_file')):
            for link in (False, True):
                with self.subTest(path=what, link=link):
                    turn += 1; before = self.log.read_text().count('"skipped: its ' + what); path.rename(moved)
                    if link: path.symlink_to(moved)
                    count = lambda: self.log.read_text().count('"skipped: its ' + what) - before
                    self.until(lambda: count() == 2, 'not named')  # one line per provider
                    if what == 'root':
                        for source in ('claude-alpha', 'codex-alpha'): self.put(source, 'x%d' % turn)
                    for source in ('claude-beta', 'codex-beta'): self.put(source, 'x%d' % turn); self.done(source); self.put(source, 'y%d' % turn); self.done(source)
                    self.assertEqual(2, count())
                    if what == 'root':
                        for source in ('claude-alpha', 'codex-alpha'): self.assertIn('pending', {i[0] for i in self.items(source)})
                    if link: path.unlink()
                    moved.rename(path); self.put('claude-alpha', 'z%d' % turn); self.put('codex-alpha', 'z%d' % turn); self.done(*self.ALL)
        text = self.finish()
        for source in ('claude-alpha', 'codex-alpha'): self.assertIn('"part": "row %s"' % source, text)
        self.assertNotIn('"part": "row claude-beta"', text); self.assertNotIn('cannot be used', text)

    def test_what_refuses_a_whole_mapping(self):
        """A bad row still counts for the checks over all rows, so skipping it never lets another row take its place."""
        worker = W.Worker(self.kit); (self.base / 'alpha').rmdir()  # alpha is a row that will be skipped
        good, codex = json.loads(self.claude('alpha', 'beta')), json.loads(self.codex('alpha', 'beta'))
        def rows(load, path, doc, mode=0o600):
            k.atomic(path, k.encode(doc)); path.chmod(mode)
            with patch.object(W.bridge, 'emit_status') as said: found = worker.read('m', load); worker.said.clear()
            return [r['source_instance'] for r in found], len(said.call_args_list)
        self.assertEqual((['claude-alpha', 'claude-beta'], 0), rows(worker.claude_rows, self.map, good))
        self.assertEqual((['codex-alpha', 'codex-beta'], 0), rows(worker.codex_rows, self.codex_map, codex))
        def with_beta(doc, **change): return {**doc, 'projects': [doc['projects'][0], {**doc['projects'][1], **change}]}
        first = good['projects'][0]
        bad = [with_beta(good, **{key: first[key]}) for key in ('root', 'project', 'source_instance', 'status_file')]
        bad += [with_beta(good, **change) for change in ({'project': 'X'}, {'project': good['projects'][1]['project'].replace('-', '')}, {'source_instance': 'a b'}, {'root': 3}, {'extra': 'x'})]
        bad += [{**good, 'schema': 2}, {**good, 'more': 1}, {**good, 'projects': {}}, {**good, 'projects': [3]}, {'schema': 1}]
        bad += [{**good, 'projects': [{**first, 'root': '/r%d' % n, 'project': '%08d-1111-4111-8111-111111111111' % n, 'source_instance': 's%d' % n, 'status_file': '/s%d' % n}
                                      for n in range(129)]}]
        for doc in bad:
            with self.subTest(claude=str(doc)[:300]): self.assertEqual(([], 1), rows(worker.claude_rows, self.map, doc))
        for doc in (with_beta(codex, root=codex['projects'][0]['root']), with_beta(codex, credential_file=''), {**codex, 'projects': {}}, {**codex, 'projects': [3]}):
            with self.subTest(codex=str(doc)[:300]): self.assertEqual(([], 1), rows(worker.codex_rows, self.codex_map, doc))
        for args in ((worker.claude_rows, self.map, good), (worker.codex_rows, self.codex_map, codex)): self.assertEqual(([], 1), rows(*args, mode=0o644))
        self.map.chmod(0o600); self.private.chmod(0o755); self.assertEqual(([], 1), rows(worker.claude_rows, self.map, good)); self.private.chmod(0o700)

    def test_the_hooks_still_refuse_a_mapping_with_one_bad_row(self):
        (self.base / 'alpha').rename(self.base / 'moved'); (self.base / 'alpha').symlink_to(self.base / 'moved')
        with self.assertRaises(ValueError): W.dispatcher.load_mapping(str(self.map))
        with self.assertRaises(ValueError): catcher.load_mapping(str(self.codex_map))

    def test_a_blocked_queue_is_said_when_its_numbers_change(self):
        self.archive.how.update({'claude-alpha': 409, 'codex-alpha': 409})
        lines = lambda source: [x for x in self.log.read_text().splitlines() if '"source": "%s"' % source in x]
        for source in self.archive.how: self.put(source)
        self.start()
        for source in self.archive.how: self.until(lambda: self.items(source)[0][0] == 'blocked', 'not blocked')
        self.put('codex-beta'); self.done('codex-beta'); before = {s: len(lines(s)) for s in self.archive.how}
        for turn in ('t2', 't3', 't4'): self.put('codex-beta', turn); self.done('codex-beta')  # some cycles
        self.assertEqual(before, {s: len(lines(s)) for s in self.archive.how}); self.assertEqual({s: 1 for s in before}, before)
        for source in self.archive.how: self.put(source, 'other'); self.until(lambda: [i[0] for i in self.items(source)] == ['blocked'] * 2, 'not blocked')
        self.put('codex-beta', 't5'); self.done('codex-beta')
        for source in before: self.assertEqual(2, len(lines(source))); self.assertIn('"blocked": 2', lines(source)[-1])
        self.finish()

    def test_what_is_worth_a_line(self):
        worker, said = W.Worker(self.kit), []
        def report(source='s', **status): said.clear(); worker.report(source, status, lambda *a: said.append(a)); return len(said)
        blocked = lambda n, pending=0, age=0: {'blocked': n, 'pending': pending, 'oldest_pending_seconds': age}
        self.assertEqual(0, report(queue=blocked(0, 3)))
        self.assertEqual([1, 0, 1, 1], [report(queue=q) for q in (blocked(1), blocked(1, age=30), blocked(2), blocked(1))])
        self.assertEqual(1, report('other', queue=blocked(1)))
        self.assertEqual([1, 1, 0], [report(attempted=True, queue=blocked(1)), report(attempted=True, queue=blocked(1)), report(queue=blocked(1))])
        self.assertEqual([1, 0, 1], [report(error='a'), report(error='a'), report(error='b')])
        self.assertEqual([0, 1], [report(queue=blocked(0)), report(error='b')])  # it was well in between

    def test_the_sign_of_life(self):
        """Touched at the start of a cycle and before every row, also without anything to send; private, empty, no link followed."""
        sign = self.state / 'capture.worker'; worker = W.Worker(self.kit); ages = []
        def send(row, endpoint): ages.append(time.time() - sign.stat().st_mtime); os.utime(sign, (1, 1))
        with patch.object(W.bridge, 'archive_endpoint', return_value='http://127.0.0.1:1'), patch.object(worker, 'send_claude', send), patch.object(worker, 'send_codex', send):
            worker.cycle()
        self.assertEqual(4, len(ages)); self.assertLess(max(ages), 60)
        self.assertEqual((0, 0o600), (sign.stat().st_size, sign.stat().st_mode & 0o777)); self.assertFalse(A.worker_sign(self.state))
        self.write_maps(); (self.state / 'archive.json').unlink(); worker.cycle(); self.assertTrue(A.worker_sign(self.state))
        other = self.base / 'other'; other.write_text(''); other.chmod(0o600); os.utime(other, (1, 1)); sign.unlink(); sign.symlink_to(other)
        with patch.object(W.bridge, 'emit_status') as said: worker.cycle(); worker.cycle()
        self.assertEqual(['cannot be written: OSError'], [c.args[0]['error'] for c in said.call_args_list]); self.assertEqual(1, other.stat().st_mtime)
        os.utime(other); self.assertFalse(A.worker_sign(self.state))  # the sign of another kit does not count here
        sign.unlink(); self.start(); self.until(lambda: A.worker_sign(self.state), 'no sign'); self.finish()

    def test_a_slow_archive_gets_more_time_than_a_hook_gives_it(self):
        self.archive.how.update({'claude-alpha': 6.0, 'codex-alpha': 3.0})
        for source in self.archive.how: self.put(source)
        self.start(limit=20, row=40); self.done(*self.archive.how); self.finish()
        for source in self.archive.how: self.assertEqual(('done', 1, None, None), self.items(source)[0])

    def test_a_row_that_runs_out_of_its_time_or_breaks(self):
        """Not one of the errors that the bridge and the catcher answer themselves."""
        worker = W.Worker(self.kit); calls = []
        def send(row, endpoint):
            calls.append(row['source_instance'])
            if len(calls) == 1: raise W.DeadlineExpired('deadline')
            if len(calls) == 2: raise RuntimeError('SECRET_CANARY')
        with patch.object(W.bridge, 'archive_endpoint', return_value='http://127.0.0.1:1'), patch.object(worker, 'send_claude', send), \
                patch.object(worker, 'send_codex', send), patch.object(W.bridge, 'emit_status') as said: worker.cycle()
        self.assertEqual(list(self.ALL), calls)
        self.assertEqual(['row failed: DeadlineExpired', 'row failed: RuntimeError'], [c.args[0]['error'] for c in said.call_args_list])

    def test_maps_that_change_while_it_runs(self):
        """Missing, half-written, empty, of another form, a folder: only the rows of that map wait, and each problem is said once."""
        self.write_maps('alpha'); self.start(); turn = 0
        for path, good, other, mine in ((self.map, self.claude, 'codex-alpha', 'claude-alpha'), (self.codex_map, self.codex, 'claude-alpha', 'codex-alpha')):
            for raw in (None, b'', b'{', b'null', b'[]', b'{"schema": 9, "projects": 3}', good('alpha')[:-20]):
                with self.subTest(map=path.name, raw=raw):
                    path.unlink() if raw is None else k.atomic(path, raw); turn += 1; time.sleep(.1)
                    self.put(other, 'x%d' % turn); self.done(other)
            self.put(mine, 'late'); k.atomic(path, good('alpha', 'beta')); self.done(mine)
            self.put(mine.replace('alpha', 'beta')); self.done(mine.replace('alpha', 'beta'))  # a new project needs no restart
            k.atomic(path, good('alpha'))
        for raw in (b'', b'{'):  # nothing is sent while the endpoint is unknown
            k.atomic(self.state / 'archive.json', raw); self.until(lambda: 'invalid archive configuration' in self.log.read_text(), 'not said'); before = len(self.archive.seen); self.put('codex-alpha', 'e%d' % len(raw))
            time.sleep(1.5); self.assertEqual(before, len(self.archive.seen))
        self.config(); self.done('codex-alpha')
        text = self.finish(); self.assertLess(text.count('"part"'), 25)
        self.assertEqual(1, text.count('"error": "invalid archive configuration", "part": "archive"'))

    def test_claude_rows_only_without_workers_per_project(self):
        self.config('launchd'); self.put('claude-alpha'); self.put('codex-alpha')
        self.start(); self.done('codex-alpha'); self.put('codex-alpha', 't2'); self.done('codex-alpha')
        self.assertEqual(('pending', 0, None, None), self.items('claude-alpha')[0])
        k.atomic(self.codex_map, self.codex())  # only hooks that could not be removed are left
        self.config('none'); self.done('claude-alpha')
        self.assertNotIn('cannot be used', self.finish())

    def test_it_waits_without_any_record(self):
        for path in (self.map, self.codex_map, self.state / 'capture-registration.json', self.state / 'archive.json'): path.unlink()
        self.start(); time.sleep(2.5); self.assertIsNone(self.process.poll())
        self.assertNotIn('error', self.finish()); self.assertEqual([], self.archive.seen)

    def test_a_changed_source_file_ends_it_with_0(self):
        for name in ('capture-bridge/capture_queue.py', 'codex-capture/codex_capture_catcher.py', 'capture-bridge/capture_worker.py'):
            with self.subTest(file=name):
                self.start(); path = self.kit / DEPLOY / name
                self.put('codex-alpha', 'before-' + path.stem); self.done('codex-alpha')
                k.atomic(path, path.read_bytes() + b'# newer\n')
                self.assertEqual(0, self.process.wait(LIMIT)); self.assertIn('source files changed', self.log.read_text())
        self.start(); self.put('codex-alpha', 'after'); self.done('codex-alpha'); self.finish()

    def test_sigterm_waits_for_the_item_under_way(self):
        self.archive.how['claude-alpha'] = 2.0
        for source in self.ALL: self.put(source)
        self.start(limit=10); self.until(lambda: self.archive.seen, 'nothing was sent'); self.finish()
        self.assertEqual(('done', 1, None, None), self.items('claude-alpha')[0])
        self.assertEqual(['claude-alpha'], [x[0] for x in self.archive.seen])  # no other row after the signal
        self.assertEqual(('pending', 0, None, None), self.items('codex-beta')[0])

    def test_two_workers_send_an_item_once(self):
        self.archive.how.update({s: .3 for s in self.ALL})
        for source in self.ALL:
            for turn in ('t1', 't2'): self.put(source, turn)
        first = self.start(); self.start(); self.done(*self.ALL); self.finish(); first.send_signal(signal.SIGTERM); self.assertEqual(0, first.wait(LIMIT))
        self.assertEqual(8, len(self.archive.seen))

    def test_the_kit_must_be_its_own(self):
        r = subprocess.run([sys.executable, '-I', '-B', str(self.kit / k.CAPTURE_WORKER), '--kit', str(self.base)], capture_output=True, text=True, timeout=LIMIT)
        self.assertEqual(2, r.returncode); self.assertIn('not the kit that holds this file', r.stderr)
        self.assertEqual([], [*self.base.glob('.ai-factory-state'), *self.state.glob('*.worker')])  # no sign of life in either

    def test_time_limits(self):
        self.assertEqual((40, 45), W.LIMITS)
        self.assertGreater(W.ROW_DEADLINE, W.LIMITS[1] + 10); self.assertGreater(60, W.LIMITS[1])  # room for claim and finish; the lease
        # A sign stays fresh through the slowest row, the wait and a restart by the supervisor (30 seconds).
        self.assertGreater(bridge.WORKER_HEARTBEAT_FRESH, W.ROW_DEADLINE + W.INTERVAL + 30 + 20); self.assertEqual(A.WORKER_SIGN, W.SIGN)
        self.assertGreater(A.WORKER_STOP, W.ROW_DEADLINE); self.assertEqual(30, W.INTERVAL)
        self.assertEqual((1, 2), catcher.HOOK_LIMITS); self.assertEqual((4, 5), (bridge.POST_SOCKET_TIMEOUT, bridge.POST_DEADLINE))


class Shared:
    """`project worker` with either supervisor."""

    def setUp(self):
        super().setUp()
        self.fake = self.cf.base / 'supervisor'; self.fake.mkdir(); script = self.fake / 'ctl'
        script.write_text(self.FAKE.format(d=self.fake)); script.chmod(0o755)
        self.home, self.state = Path(self.cf.spec['home']), self.kit / k.STATE
        booted, linger = self.fake / 'booted', self.fake / 'linger'; booted.mkdir(); linger.mkdir()
        self.login = str(self.home)
        for name, value in {self.NAME: str(script), 'BOOTED': str(booted), 'LINGER': str(linger), 'worker_kind': lambda: self.KIND,
                            'login_home': lambda: self.login, 'STOP_WAIT': .5}.items():
            p = patch.object(A, name, value); p.start(); self.addCleanup(p.stop)
        source = self.kit / k.CAPTURE_WORKER; source.parent.mkdir(parents=True, exist_ok=True); source.write_text('# fixture')
        self.unit, self.record, self.running = A.worker_file(self.KIND, self.home), self.state / A.WORKERS, self.fake / 'running'

    def calls(self):
        path = self.fake / 'calls'; out = path.read_text().splitlines() if path.exists() else []
        path.write_text(''); return [c.split()[0] for c in out]

    def install(self): return self.ok('worker', '--install', '--apply')

    def remove(self): return self.ok('worker', '--remove', '--apply')

    def assert_on(self):
        record = json.loads(self.record.read_text())
        self.assertEqual((True, self.KIND, str(self.unit), k.digest(self.unit.read_bytes())), (record['started'], record['kind'], record['file'], record['sha256']))
        self.assertEqual(self.unit.read_bytes(), self.running.read_bytes())  # the supervisor runs the file as it is on disk
        self.assertEqual({'supervisor': self.KIND, 'state': 'PRESENT'}, self.ok('list')['capture_worker'])
        self.assertFalse((self.state / P.MARKER).exists())

    def assert_off(self):
        self.assertEqual([False] * 3, [os.path.lexists(p) for p in (self.unit, self.record, self.running)])
        self.assertNotIn('capture_worker', self.ok('list')); self.assertFalse((self.state / P.MARKER).exists())

    def test_missing_bridge_allows_guarded_removal(self):
        self.install()
        with patch.object(A, 'BRIDGE', self.cf.base / 'missing.py'):
            row = self.ok('list')['capture_worker']
            self.assertEqual('SILENT', row['state'])
            self.assertIn('bridge', row['problem'])
            self.assertIn('capture-bridge', self.blocked('worker', '--install')['reason'])
            self.assertTrue(self.ok('worker', '--remove')['status'].startswith('PLANNED'))
            self.assertEqual('removed', self.remove()['state'])
            self.assert_off()

    def test_install_repeat_and_remove(self):
        plan = self.ok('worker', '--install')
        self.assertTrue(plan['status'].startswith('PLANNED')); self.assertEqual('MISSING', plan['state']); self.assert_off()
        self.assertEqual('NOOP', self.ok('worker', '--remove', '--apply')['status'])
        self.calls(); self.assertEqual('APPLIED', self.install()['status']); self.assert_on()
        self.assertEqual([0o600] * 2, [p.stat().st_mode & 0o777 for p in (self.unit, self.record)])
        self.calls(); self.assertEqual('NOOP', self.install()['status'])
        self.assertLessEqual(set(self.calls()), {'show', 'is-active', 'is-enabled', 'print'})
        self.assertTrue(self.ok('worker', '--remove')['status'].startswith('PLANNED')); self.assert_on()
        self.assertEqual('removed', self.remove()['state']); self.assert_off(); self.install(); self.assert_on()

    def test_a_stop_anywhere_is_finished_by_the_same_command(self):
        for first, check in ((self.install, self.assert_on), (self.remove, self.assert_off)):
            for step in ('worker-file', 'worker-record', 'clear'):
                with self.subTest(command=first.__name__, step=step):
                    with patch.object(P, 'FAULT', ('before-' + step, T.Killed())), self.assertRaises(T.Killed): first()
                    self.assertIn('restored_first', first()); check()
                    (self.remove if first == self.install else self.install)()
            for owner, name in ((A, 'systemctl'), (A, 'launchctl'), (P, 'guarded')):
                at = 0
                while at < 40:  # before and after every call of the supervisor, and around the last write
                    at += 1; count = [0]; real = getattr(owner, name)
                    def call(*args, **kw):
                        count[0] += 1
                        if count[0] == at: raise T.Killed()
                        return real(*args, **kw)
                    with self.subTest(command=first.__name__, call=name, at=at), patch.object(owner, name, call):
                        try: first(); break
                        except T.Killed: pass
                    first(); check(); (self.remove if first == self.install else self.install)()
                self.assertLess(at, 40); check(); (self.remove if first == self.install else self.install)()
            self.install()

    def test_every_refusal_of_the_supervisor(self):
        starts = {'systemd': ('daemon-reload', 'enable', 'restart', 'is-active'), 'launchd': ('bootstrap',)}[self.KIND]
        for verb in starts:
            with self.subTest(refused=verb):
                refuse = self.fake / ('refuse-' + verb); refuse.write_text('')
                self.assertIn(verb, self.blocked('worker', '--install', '--apply')['reason'])
                self.assertFalse(json.loads(self.record.read_text())['started'])
                self.assertIn(self.ok('list')['capture_worker']['state'], ('PARTIAL',))
                refuse.unlink(); self.install(); self.assert_on(); self.remove(); self.assert_off()
        self.install()
        for verb in {'systemd': ('stop', 'disable'), 'launchd': ('bootout',)}[self.KIND]:
            with self.subTest(refused=verb):
                refuse = self.fake / ('refuse-' + verb); refuse.write_text(''); before = self.snapshot(self.unit, self.record)
                self.assertIn('nothing was deleted', self.blocked('worker', '--remove', '--apply')['reason'])
                self.assertEqual(before, self.snapshot(self.unit, self.record)); refuse.unlink()
                self.install(); self.assert_on()
        self.remove(); self.assert_off()

    def test_what_the_kit_did_not_write_is_not_touched(self):
        self.unit.parent.mkdir(parents=True, exist_ok=True); self.unit.write_text('mine')
        self.assertIn('did not write', self.blocked('worker', '--install', '--apply')['reason']); self.assertEqual('mine', self.unit.read_text())
        self.unit.unlink(); self.running.write_text('mine')
        self.assertIn('did not install', self.blocked('worker', '--install', '--apply')['reason']); self.assertEqual('mine', self.running.read_text())
        self.running.unlink(); self.install(); good = self.unit.read_bytes(); self.unit.write_bytes(good + b'\n')
        for argv in ('--install', '--remove'): self.assertIn('was changed', self.blocked('worker', argv, '--apply')['reason'])
        self.assertEqual(good + b'\n', self.unit.read_bytes())
        self.unit.unlink(); self.assertEqual('PARTIAL', self.ok('list')['capture_worker']['state']); self.install(); self.assert_on()
        self.unit.unlink(); self.remove(); self.assert_off()

    def test_a_worker_that_does_not_run(self):
        self.install(); self.running.unlink()
        [row] = [r for r in self.report() if r.get('capture') == 'worker']
        self.assertEqual('NEEDS_REPAIR', row['status']); self.assertIn('project worker --install', row['fix'])
        self.install(); self.assert_on(); self.assertEqual([], [r for r in self.report() if r.get('capture') == 'worker'])

    def test_a_worker_that_gives_no_sign_of_life(self):
        """The supervisor holds it, but it may end at every start. A new installation has three minutes, and so has every repeated one."""
        sign = self.state / 'capture.worker'; old = time.time() - 200
        def state(): return self.ok('list')['capture_worker']['state']
        def touch(when): sign.write_text(''); sign.chmod(0o600); os.utime(sign, (when, when))
        self.install(); self.assert_on(); touch(1); self.assertEqual('PRESENT', state())  # an old sign, a new installation
        os.utime(self.record, (old, old)); self.assertEqual('SILENT', state()); sign.unlink()
        found = self.ok('list')['capture_worker']; self.assertEqual('SILENT', found['state']); self.assertIn('no sign of life', found['problem'])
        self.assertIn('journalctl' if self.KIND == 'systemd' else 'capture-worker.log', found['fix']); self.assertIn('project worker --install', found['fix'])
        [row] = [r for r in self.report() if r.get('capture') == 'worker']; self.assertEqual('PROBLEM', row['status'])
        touch(time.time() - 120); self.assertEqual('PRESENT', state()); touch(old); self.assertEqual('SILENT', state())
        touch(time.time()); sign.chmod(0o644); self.assertEqual('SILENT', state()); sign.unlink()
        self.calls(); self.assertEqual('APPLIED', self.install()['status']); self.assertTrue({'restart', 'bootstrap'} & set(self.calls())); self.assert_on()
        touch(time.time()); os.utime(self.record, (old, old)); self.remove(); self.assert_off(); self.assertFalse(sign.exists())  # it does not pass as another worker
        self.install(); sign.unlink(missing_ok=True); os.utime(self.record, (old, old)); self.assertEqual('SILENT', state()); self.remove(); self.assert_off()

    def test_a_symbolic_link_on_the_way_to_a_file(self):
        """Named with what to do, before anything is stopped or written; what it points at stays."""
        folder, real = self.unit.parent, self.cf.base / 'dotfiles'
        def refused(link, *argv):
            reason = self.blocked('worker', *argv)['reason']
            self.assertIn(f'{link} is a symbolic link', reason); self.assertIn('then repeat', reason)
        folder.parent.mkdir(parents=True, exist_ok=True); real.mkdir(); folder.symlink_to(real); self.calls()
        refused(folder, '--install'); refused(folder, '--install', '--apply'); self.assertEqual(([], []), (list(real.iterdir()), self.calls())); self.assertFalse(self.record.exists())
        folder.unlink(); self.install(); self.unit.rename(real / self.unit.name); self.unit.symlink_to(real / self.unit.name); self.calls()
        refused(self.unit, '--install', '--apply'); self.unit.unlink(); (real / self.unit.name).rename(self.unit)
        self.assert_on(); real.rmdir(); folder.rename(real); folder.symlink_to(real); before = self.snapshot(real / self.unit.name, self.record); self.calls()
        refused(folder, '--remove', '--apply'); self.assertEqual([], self.calls()); self.assertTrue(self.running.exists())
        found = self.ok('list')['capture_worker']; self.assertEqual('CONFLICT', found['state']); self.assertIn(str(folder), found['problem'])
        self.assertEqual(before, self.snapshot(real / self.unit.name, self.record))
        folder.unlink(); real.rename(folder); self.assert_on()
        real = self.kit / 'state'; self.state.rename(real); self.state.symlink_to(real); self.calls()
        for argv in ('--install', '--remove'): refused(self.state, argv, '--apply')
        self.assertEqual([], self.calls()); self.state.unlink(); real.rename(self.state); self.remove(); self.assert_off()

    def report(self):
        if P.load(self.kit) is None: self.ok('migrate', '--apply')
        return P.check_projects(self.kit)

    def pin(self, python):
        trust_link(python)
        k.atomic(self.state / 'host.json', k.encode({'schema': 1, 'python': {**k.interpreter_identity(python), 'approved_at': 'fixture'}}))

    def test_another_pin_and_an_older_file(self):
        self.install(); link = self.cf.base / 'python-link'; link.symlink_to(Path(sys.executable).resolve()); self.pin(link)
        found = self.ok('list')['capture_worker']
        self.assertEqual('OUTDATED', found['state']); self.assertIn('project worker --install', found['fix'])
        self.install(); self.assert_on(); self.assertIn(str(link), self.unit.read_text())
        real = A.worker_bytes
        with patch.object(A, 'worker_bytes', lambda *a: real(*a) + b'\n'):
            self.assertEqual('OUTDATED', self.ok('list')['capture_worker']['state']); self.install(); self.assert_on()
        k.atomic(self.state / 'host.json', b'{}')  # a broken pin stops an install, never a removal
        self.blocked('worker', '--install'); self.remove(); self.assert_off()

    def test_refusals(self):
        other = self.cf.base / 'other'; other.mkdir()
        self.assertIn('--home differs', self.blocked('worker', '--install', '--home', str(other))['reason'])
        source = self.kit / k.CAPTURE_WORKER; source.unlink()
        self.assertIn('component', self.blocked('worker', '--install', '--apply')['reason']); source.write_text('# fixture')
        self.install()
        self.assertIn('another home', self.blocked('worker', '--remove', '--home', str(other), '--apply')['reason']); self.assert_on()
        good = self.record.read_bytes(); doc = json.loads(good)
        for raw in (b'{', b'null', k.encode({**doc, 'file': '/etc/passwd'}), k.encode({**doc, 'kind': 'cron'}), k.encode({**doc, 'started': 1})):
            k.atomic(self.record, raw); before = self.unit.read_bytes()
            self.blocked('worker', '--remove', '--apply'); self.assertEqual('NOT_READ', self.ok('list')['capture_worker']['status'])
            self.assertEqual(before, self.unit.read_bytes())
        k.atomic(self.record, good)
        real = P.operation
        with patch.object(P, 'operation', side_effect=lambda *a: (self.unit.write_text('mine'), real(*a))[1]):
            self.assertIn('changed while planning', self.blocked('worker', '--remove', '--apply')['reason'])
        self.assertEqual('mine', self.unit.read_text())

    @unittest.skipIf(os.getuid() == 0, 'root ignores folder modes')
    def test_a_folder_that_is_closed(self):
        self.install(); folder = self.unit.parent; folder.chmod(0); self.addCleanup(lambda: folder.exists() and folder.chmod(0o700))
        self.blocked('worker', '--remove', '--apply'); self.assertTrue(self.record.exists())
        folder.chmod(0o700); self.remove(); self.assert_off()


@native_trust
class Systemd(Shared, T.Base):
    """A systemd user service (fake systemctl)."""
    KIND, FAKE, NAME = 'systemd', FAKE_SYSTEMCTL, 'SYSTEMCTL'

    def test_no_release_without_a_worker_while_it_is_installed(self):
        F = T.fixture
        def release(version, with_worker):
            self.cf.release(version)
            if with_worker:
                path = self.cf.pkg / k.CAPTURE_WORKER; path.parent.mkdir(parents=True, exist_ok=True); path.write_text('# ' + version)
                manifest = json.loads((self.cf.pkg / 'release-manifest.json').read_text())
                manifest['files'].append({'path': k.CAPTURE_WORKER, 'sha256': k.digest(path.read_bytes()), 'component': 'core'})
                (self.cf.pkg / 'release-manifest.json').write_bytes(k.encode(manifest))
                (self.cf.pkg / 'checksums.sha256').write_text(''.join(k.digest(p.read_bytes()) + '  ' + str(p.relative_to(self.cf.pkg)) + '\n'
                                                                      for p in sorted(self.cf.pkg.rglob('*')) if p.is_file() and p.name != 'checksums.sha256'))
            return self.cf.plan(False)
        (self.kit / k.CAPTURE_WORKER).unlink(); release('3', False)
        tx = F.u.apply(F.k, self.cf.pkg, self.kit, [], None, release('4', True)['plan_id'], True)['transaction']
        F.u.rollback_plan(F.k, self.kit, tx)  # nothing is guarded without a worker
        self.install(); message = '^capture worker blocks this change$'
        with self.assertRaisesRegex(ValueError, message): F.u.rollback_plan(F.k, self.kit, tx)
        with self.assertRaisesRegex(ValueError, message): release('5', False)
        release('4', True)
        r = subprocess.run([sys.executable, '-B', str(ROOT / 'tools/kit.py'), 'rollback', '--root', str(self.kit), '--transaction', tx], capture_output=True, text=True)
        self.assertIn('CAPTURE_WORKER_BLOCKS_THIS_CHANGE', r.stdout); self.assertIn('project worker --remove', r.stdout)
        marker = self.state / 'instruction-update-pending.json'; marker.write_text('{}'); F.u.rollback_plan(F.k, self.kit, tx); marker.unlink()  # recovery
        self.remove(); self.assertEqual('PLANNED', F.u.rollback_plan(F.k, self.kit, tx)['status'])

    def test_the_unit(self):
        kit, python = '/k it/50% $HOME "q" \\back', '/usr/bin/python3'
        text = A.worker_bytes('systemd', kit, python).decode()
        [line] = [x for x in text.splitlines() if x.startswith('ExecStart=')]
        escaped = '/k it/50%% $$HOME \\"q\\" \\\\back'
        self.assertEqual(f'ExecStart="{python}" "-I" "-B" "{escaped}/{k.CAPTURE_WORKER}" "--kit" "{escaped}"', line)
        for line in ('Restart=always', 'RestartSec=30', 'UMask=0077', 'WantedBy=default.target', 'TimeoutStopSec=90'): self.assertIn(line, text.splitlines())
        for bad in ('/a\nExecStartPre=/x', '/a\rb', '/a\tb', '/a\x7f'):
            for args in ((bad, python), ('/kit', bad)):
                with self.assertRaisesRegex(A.Blocked, 'control character'): A.worker_bytes('systemd', *args)
        for bad in ('/a$b', '/a"b', "/a'b", '/a\\b'):
            with self.assertRaisesRegex(A.Blocked, 'interpreter'): A.worker_bytes('systemd', '/kit', bad)

    def test_states_that_wait_for_the_owner(self):
        booted = Path(A.BOOTED); show = self.fake / 'refuse-show'
        booted.rmdir(); reason = self.blocked('worker', '--install', '--apply')['reason']
        for text in ('systemd is not running', '/etc/wsl.conf', 'systemd=true', 'wsl --shutdown'): self.assertIn(text, reason)
        self.assertEqual([], self.calls()); booted.mkdir(); show.write_text('')
        self.assertIn('user manager does not answer', self.blocked('worker', '--install', '--apply')['reason']); self.assert_off(); show.unlink()
        self.login = str(self.cf.base); self.assertIn('login home', self.blocked('worker', '--install', '--apply')['reason']); self.assert_off()
        self.login = str(self.home); self.install(); show.write_text('')
        self.assertIn('does not answer', self.blocked('worker', '--remove', '--apply')['reason']); self.assertTrue(self.unit.exists()); show.unlink()
        [row] = [r for r in ((show.write_text(''), self.report())[1]) if r.get('capture') == 'worker']; self.assertEqual('PROBLEM', row['status']); show.unlink()
        # Without systemd nothing runs: the files may go, with the link that `enable` made.
        self.running.unlink(); booted.rmdir(); self.calls(); self.remove(); self.assertEqual([], self.calls())
        self.assertFalse(os.path.lexists(self.unit.parent / 'default.target.wants' / A.UNIT)); self.assert_off()

    def test_lingering_is_a_note(self):
        self.assertIn('enable-linger', self.ok('worker', '--install')['lingering']); self.assertIn('lingering', self.install()); self.assert_on()
        import pwd
        (Path(A.LINGER) / pwd.getpwuid(os.getuid()).pw_name).write_text(''); self.assertNotIn('lingering', self.install())

    def test_a_worker_that_is_started_again_or_not_at_login(self):
        self.install(); word = self.fake / 'word'
        for text, state in (('activating', 'PRESENT'), ('failed', 'STOPPED'), ('inactive', 'STOPPED'), ('unknown', 'STOPPED'), ('', 'STOPPED')):
            word.write_text(text); self.assertEqual(state, self.ok('list')['capture_worker']['state'], text)
        word.unlink(); (self.unit.parent / 'default.target.wants' / A.UNIT).unlink()
        self.assertEqual('STOPPED', self.ok('list')['capture_worker']['state']); self.install(); self.assert_on()


@native_trust
class Launchd(Shared, T.Base):
    """A LaunchAgent (fake launchctl)."""
    KIND, FAKE, NAME = 'launchd', FAKE_LAUNCHCTL, 'LAUNCHCTL'

    def test_a_worker_that_needs_time_to_end(self):
        """launchctl answers with an error while the worker finishes its item; the command waits until the label is free."""
        self.install(); (self.fake / 'refuse-bootout').write_text('')
        timer = threading.Timer(.25, self.running.unlink); timer.start(); self.addCleanup(timer.join)
        self.remove(); self.assert_off()

    def test_the_plist(self):
        doc = plistlib.loads(A.worker_bytes('launchd', '/k it/$x', '/usr/bin/python3'))
        self.assertEqual(['/usr/bin/python3', '-I', '-B', '/k it/$x/' + k.CAPTURE_WORKER, '--kit', '/k it/$x'], doc['ProgramArguments'])
        self.assertEqual((True, True, 63, 30, 90), (doc['RunAtLoad'], doc['KeepAlive'], doc['Umask'], doc['ThrottleInterval'], doc['ExitTimeOut']))
        for name in ('worker', '-worker', 'capture-worker', 'codex'): self.assertNotEqual(doc['Label'], A.LABEL.format(name=name))  # no project can have it


if __name__ == '__main__':
    unittest.main()
