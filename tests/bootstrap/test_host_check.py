"""Host check fixtures. Keep the setup table's private home and fake supervisors."""
import contextlib
import functools
import io
import http.server
import threading
from urllib.parse import parse_qs, urlsplit
import json
import os
from pathlib import Path
import signal
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[2] / 'tools')]
import test_setup_table as table
import host_check as check

A = check.archive


class Host(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        table.SetupTableTests.setUpClass()
        cls.addClassCleanup(table.SetupTableTests.doClassCleanups)

    def setUp(self):
        fixture = self.fixture = table.SetupTableTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.dashboard = True

    def __getattr__(self, key):
        if 'fixture' not in self.__dict__:
            raise AttributeError(key)
        return getattr(self.fixture, key)

    def command(self, *args):
        options = dict(platform=None, tools=str(self.C / 'tools'), root=str(self.root), port=self.port,
                       argv=['check', '--home', str(self.H), '--kit', str(self.K), '--json', *args],
                       dashboard_port=self.dashboard_port, bind_errno=None, mounts=None, places=[], login=str(self.login),
                       launchctl=str(self.supervisor / 'launchctl'), systemctl=str(self.supervisor / 'systemctl'))
        result = self.unchanged([sys.executable, '-B', '-c', table.DRIVER, json.dumps(options)])
        self.assertEqual(result.stderr, '')
        return result.returncode, json.loads(result.stdout)

    def test_empty_and_unpaired(self):
        for args in [(), ('--probe',), ('--project', 'missing')]:
            code, doc = self.command(*args)
            self.assertEqual(code, 1)
            self.assertIn('setup' if not args else '--probe', doc['summary'] if not args else doc['modules'][0]['reason'])

    def test_read_only(self):
        self.older_kit()
        code, doc = self.command()
        self.assertEqual(code, 1)
        self.assertTrue(doc['modules'], doc)
        self.assertTrue(all('verdict' in row for row in doc['modules']))
        self.assertEqual(['OPTIONAL'], [r['verdict'] for r in doc['modules'] if r['module'] == 'dashboard'])

    def test_read_only_with_projects(self):
        self.connected(self.server().server_port)
        code, doc = self.command()
        self.assertEqual(code, 1)
        self.assertEqual(len(self.ids), sum(r['module'] == 'managed blocks' for r in doc['modules']), doc)


    def test_health_and_isolation(self):
        server = self.server()
        self.connected(server.server_port)
        for key in ('mongo_up', 'postgres_up', 'capture_enabled'):
            with patch.dict(server.health[1], {key:False}):
                _, doc = self.command()
                row = next(r for r in doc['modules'] if r['module'] == 'archive')
                self.assertEqual((row['state'], row['verdict']), ('EXTERNAL', 'PROBLEM'), doc)
                self.assertEqual(doc['modules'][0]['module'], 'isolation')

    def test_installed_client_continues_after_twenty_pages(self):

        def get(handler):
            q = parse_qs(urlsplit(handler.path).query)
            n = int(q.get('cursor', ['0'])[0])
            self.assertEqual(q['q'], ['marker'])
            pages.append(n)
            hit = dict(Project=self.ids[0], Provider=check.CLAUDE, SourceInstance='one', SessionID='session',
                       MessageID='msg', ParentID='', Text='marker')
            payload = json.dumps(dict(project=self.ids[0], search_mode='tokenized_simple_nfc_casefold', derived=True,
                                      hits=[hit] if n == 21 else [], next_cursor=str(n+1) if n < 21 else '')).encode()
            handler.send_response(200)
            handler.send_header('Content-Type', 'application/json')
            handler.send_header('Content-Length', str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)

        pages = []
        with patch.object(table.FakeArchive, 'do_GET', get):
            doc = self.connected(self.server().server_port)
            client = self.K / A.SEARCH_CLIENT
            client.write_bytes((table.REPO / A.SEARCH_CLIENT).read_bytes())
            s = check.detect.Survey(self.H, self.K, [], None)
            s.interpreter = sys.executable
            row = {'state':'DELIVERED'}
            before = table.snapshot(self.H, self.K)
            check.search(s, doc['projects'][0], 'marker', 'session', {check.CLAUDE:row}, Clock())
            self.assertEqual(before, table.snapshot(self.H, self.K))
            self.assertEqual(row['state'], 'VERIFIED')
            self.assertEqual(pages, list(range(22)))


class ArchiveStub(table.FakeArchive):
    """Only the permission, one-turn acknowledgement and search contracts."""
    def reply(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('X-AF-Codex-Contract', '2')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/health':
            self.reply(dict(table.HEALTH, ingestion={'blocked':False}))
            return
        args = parse_qs(urlsplit(self.path).query)
        project = args['project'][0]
        if self.path.startswith('/v1/whoami'):
            principal = self.headers.get('X-Principal-Id')
            self.reply({}, 200 if project in principal else 403)
            return
        self.reply(dict(project=project, derived=True, search_mode='tokenized_simple_nfc_casefold',
                        hits=[hit for hit in self.server.records if hit['Project'] == project and args['q'][0] in hit['Text']], next_cursor=''))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path.startswith('/v1/capture/'):
            args = parse_qs(urlsplit(self.path).query)
            ident, src = args['project'][0], args['source_instance'][0]
            if 'turn_id' in body:
                session, msg, text = body['session_id'], 'v2/'+body['turn_id']+'/prompt', body['prompt']
                provider = check.CODEX
            else:
                session, msg = body['sessionId'], body['uuid']
                text = body['message']['content'][0]['text']
                provider = check.CLAUDE
            self.server.records.append(dict(Project=ident, SourceInstance=src, Provider=provider, SessionID=session,
                                            MessageID=msg, ParentID='', Text=text))
            self.reply(dict(receipts=[json.dumps([ident, src, session, msg])], accepted=1, committed=1, redactions=[]))
        elif self.path == '/v1/grants':
            self.reply(dict(principal_id=body['principal_id'], epoch=1), 201)
        elif self.path == '/v1/projects':
            self.reply(dict(record_times=True), 201)
        else:
            self.reply({})


class Installed(unittest.TestCase):
    def installed_archive(self):
        import test_setup_apply as apply
        f = apply.Apply()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.tearDown)
        f.script('codex', '#!/bin/sh\nexit 97\n')
        server = http.server.HTTPServer(('127.0.0.1', 0), ArchiveStub)
        self.addCleanup(server.server_close)
        server.records = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        def start(fake):
            fake.endpoint = 'http://127.0.0.1:%d' % server.server_port
        with patch.object(apply.AR.Archive, 'start_server', start):
            f.ready()
        return f, server

    def test_two_projects_ignore_nested_checkout(self):
        import test_setup_apply as apply
        f, server = self.installed_archive()
        alpha, beta = f.checkout('alpha'), f.checkout('beta')
        nested = apply.git_init(alpha / 'vendor' / 'other')
        args = ('--project', alpha, '--project', beta)
        f.waits(*args, done=['install:alpha', 'install:beta', 'register', 'enable:alpha', 'enable:beta',
                             'codex:alpha', 'codex:beta', 'worker'])
        entries = f.listed()
        for project in (alpha, beta):
            out = f.run_json([sys.executable, '-I', '-B', f.clone / 'tools/bootstrap_host.py', 'check',
                              '--home', f.home, '--kit', f.kit, '--json', '--probe', '--project', project])
            probes = [r for r in out['modules'] if r['module'] == 'probe' and 'provider' in r]
            self.assertCountEqual([(r['provider'], r['state']) for r in probes],
                                  [(check.CLAUDE, 'VERIFIED'), (check.CODEX, 'VERIFIED')], out)
            self.assertCountEqual([(r['Project'], r['Provider']) for r in server.records[-2:]],
                                  [(entries[project.name]['id'], p) for p in (check.CLAUDE, check.CODEX)])

        survey = check.detect.Survey(f.home, f.kit, [], None)
        survey.doc = check.projects.load(f.kit)
        survey.interrupted = False
        problem, command = survey.claude_registration()
        self.assertIsNone(problem)
        survey.registration['command'] = command
        for provider in (check.CLAUDE, check.CODEX):
            check.send(survey, {'root': str(nested)}, provider, 'nested-session', 'nested turn')
        self.assertEqual(len(server.records), 4)
        self.assertEqual(f.preview(*args)['actions'], [])
        f.waits(*args)  # The synthetic events leave Codex trust to the owner.

    def test_both_registered_hooks(self):
        f, server = self.installed_archive()
        alpha = f.checkout('alpha')
        f.waits('--project', alpha, '--capture', alpha, done=['install:alpha', 'register', 'enable:alpha', 'codex:alpha', 'worker'])
        argv = [sys.executable, '-I', '-B', f.clone / 'tools/bootstrap_host.py', 'check', '--home', f.home, '--kit', f.kit, '--json']
        before = f.settled_files()
        plain = f.run_json(argv)
        self.assertEqual(before, f.settled_files())
        self.assertEqual(f.row(plain, 'codex capture', 'alpha')['state'], 'WAITING_OWNER')
        self.assertEqual(f.row(plain, 'managed blocks', 'alpha')['state'], 'OK')
        refused = f.run_json([*argv, '--probe', '--project', 'unlisted'])
        self.assertEqual(refused['exit'], 1)
        self.assertEqual(server.records, [])
        (alpha / '.claude').mkdir(exist_ok=True)
        settings = alpha / '.claude/settings.json'
        previous = settings.read_bytes() if settings.exists() else None
        settings.write_text(json.dumps(dict(hooks=dict(Stop=[{'hooks':[{'type':'command', 'command':'python capture_bridge.py'}]}]))))
        conflict = f.run_json([*argv, '--probe', '--project', alpha])
        self.assertTrue(any(r['module']=='claude capture' and r['verdict']=='PROBLEM' for r in conflict['modules']), conflict)
        self.assertEqual(server.records, [])
        settings.write_text('{')
        malformed = f.run_json(argv)
        self.assertTrue(any(r['module'] == 'claude capture' and r.get('project') == 'alpha' and r['verdict'] == 'PROBLEM'
                            for r in malformed['modules']), malformed)
        if previous is None:
            settings.unlink()
        else:
            settings.write_bytes(previous)
        f.env.update(AF_CODEX_ENDPOINT='invalid', AF_CODEX_STATUS_FILE=str(f.home / 'unexpected'),
                     AF_CAPTURE_QUEUE_DIR=str(f.home/'other'), AF_CODEX_QUEUE_DIR=str(f.home/'other'))
        status = {p:p.read_bytes() for p in f.state.glob('codex-hooks*')}
        (f.state / 'host.json').unlink()
        out = f.run_json([*argv, '--probe', '--project', alpha])
        rows = [r for r in out['modules'] if r['module']=='probe' and 'provider' in r]
        self.assertEqual(len(rows), 2, out)
        self.assertEqual([r['state'] for r in rows], ['VERIFIED']*2, out)
        self.assertEqual(len(server.records), 2)
        self.assertEqual(len({r['SessionID'] for r in server.records}), 1)
        self.assertTrue(server.records[0]['SessionID'].startswith('ai-factory-check-'))
        self.assertEqual(status, {p:p.read_bytes() for p in f.state.glob('codex-hooks*')})
        self.assertEqual(f.row(f.run_json(argv), 'codex capture', 'alpha')['state'], 'WAITING_OWNER')
        self.assertFalse((f.home/'unexpected').exists())
        self.assertFalse((f.home/'other').exists())
        self.assertNotIn('aifactorycheck', ''.join(f.outputs))
        self.assertNotIn('X-Secret', ''.join(f.outputs))
        self.assertIn('2 of 2', out['summary'])
        self.probe_with_backlog(f, server, out)

    def probe_with_backlog(self, f, server, out):
        survey = check.detect.Survey(f.home, f.kit, [], None)
        survey.doc = check.projects.load(f.kit)
        survey.config = json.loads((f.state / A.CONFIG).read_bytes())
        entry = survey.doc['projects'][0]
        ident = entry['id']
        survey.rows = [r for r in out['modules'] if r['module'] != 'probe']
        survey.interrupted = False
        survey.archive_state = 'EXTERNAL'
        survey.grants = {ident: []}
        problem, command = survey.claude_registration()
        self.assertIsNone(problem)
        survey.registration['command'] = command
        route = survey.doc['routes'][ident]
        bridge = A.load_bridge()
        headers, principal = bridge.credentials(route['credential_file'], '')
        scope = dict(endpoint=survey.config['endpoint'], project=ident, source=route['source_instance'], principal=principal)
        queue = bridge.Queue(route['queue_dir'], scope)
        self.addCleanup(queue.close)
        older = dict(sessionId='earlier', uuid='older', message=dict(content=[dict(type='text', text='older')]))
        key, body = A.queue_rules().canonical_body([older])
        queue.enqueue(key, body, 1)
        bridge.touch_heartbeat(queue)
        clock = Clock()

        def tick(seconds):
            clock.value += seconds
            result = bridge.drain(queue, survey.config['endpoint'], ident, route['source_instance'], headers)
            self.assertTrue(result['delivered'], result)

        deliver = functools.partial(check.delivery, clock=clock)
        with patch.object(clock, 'sleep', side_effect=tick), patch.object(check, 'delivery', deliver):
            results = check.probe(survey, entry)
        # A live worker makes the hook enqueue only. One tick drains each record.
        self.assertEqual(clock.value, 2)
        self.assertEqual(server.records[2]['SessionID'], 'earlier')
        self.assertEqual([r['state'] for r in results], ['VERIFIED', 'VERIFIED'], results)
        self.assertEqual(check.report(results, [])['status'], 'VERIFIED')


class Clock:
    def __init__(self):
        self.value = 0

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class Checks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.s = check.detect.Survey(self.root, self.root, [], None)
        self.e = dict(name='sample', root=str(self.root), id='example', archive=dict(alias='sample', worker=None),
                      capabilities={'capture': {'channel': 'global', 'enabled': True}})
        self.s.doc = {'projects': [self.e], 'routes': {self.e['id']: {'source_instance':'sample'}}}
        self.e['archive']['principals'] = {'capture':'fixture'}
        self.e['archive']['files'] = {'capture_credential':str(self.root/'fixture')}
        self.s.interpreter = sys.executable
        self.path = self.root / 'queue.sqlite3'

    def test_states(self):
        for state in check.detect.ACTIONS:
            want = {'PRESENT': 'CONFIGURED', 'EXTERNAL': 'EXTERNAL', 'OFF': 'OFF', 'WAITING_OWNER': 'WAITING'}.get(state, 'PROBLEM')
            self.assertEqual(check.verdict(dict(module='kit', state=state), self.s), want, state)
        self.s.dashboard_optional = True
        for state in check.detect.ACTIONS:
            self.assertEqual(check.verdict(dict(module='dashboard', state=state), self.s), 'OPTIONAL')
        self.assertEqual(check.verdict(dict(module='agents', state='WAITING_OWNER'), self.s), 'OPTIONAL')
        self.s.archive_fault = True
        self.assertEqual(check.verdict(dict(module='archive', state='EXTERNAL'), self.s), 'PROBLEM')

    def test_codes(self):
        for status, code in [('CONFIGURED', 0), ('WAITING', 3), ('PROBLEM', 1)]:
            with patch.object(check, 'check', return_value=check.report([dict(verdict=status)], [])), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(check.run(SimpleNamespace(json=True)), code)

    def queue(self):
        self.path.touch(mode=0o600)
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        db.execute('create table items(id text primary key, state text, created real)')
        db.executemany('insert into items values(?,?,?)', [('old', 'blocked', 0), ('a', 'pending', 100), ('b', 'pending', 200), ('c', 'done', 1)])
        db.commit()
        return db

    def test_journal_unlinked_during_validation(self):
        self.queue()
        journal = Path(str(self.path) + '-journal')
        journal.touch(mode=0o600)
        rules = A.queue_rules()
        validate = rules.private_path

        def race(path, **kwargs):
            if path == journal:
                if vanish:
                    journal.unlink()
                raise ValueError('nlink=0')
            return validate(path, **kwargs)

        with patch.object(A, 'queue_rules', return_value=rules), patch.object(rules, 'private_path', race):
            vanish = False
            with self.assertRaisesRegex(ValueError, 'nlink'):
                A.queue_snapshot(self.path)
            vanish = True
            self.assertEqual((2, 1), A.queue_snapshot(self.path)[:2])

    def test_read_only_queue(self):
        self.assertEqual(A.queue_snapshot(self.path), (0, 0, None, None))
        self.assertFalse(self.path.exists())
        db = self.queue()
        before = table.snapshot(self.root)
        with patch.object(A.time, 'time', return_value=701):
            self.assertEqual(A.queue_snapshot(self.path, 'b'), (2, 1, 601, ('pending', 1)))
        self.assertEqual(before, table.snapshot(self.root))
        db.execute('begin exclusive')
        with self.assertRaisesRegex(A.Blocked, 'busy'):
            A.queue_snapshot(self.path)
        db.rollback()
        db.close()
        self.path.write_bytes(b'unreadable')
        with self.assertRaises(sqlite3.Error):
            A.queue_snapshot(self.path)

    def test_queue_thresholds(self):
        with patch.object(check, 'queue_path', return_value=self.path), patch.object(self.s, 'codex_own', return_value=True):
            for live, age, blocked, bad in [(False, 600, 0, False), (False, 601, 0, True), (True, 3600, 0, False),
                                            (True, 3601, 0, True), (True, 0, 1, True)]:
                with patch.object(check, 'alive', return_value=live), patch.object(A, 'queue_snapshot', return_value=(1, blocked, age, None)):
                    self.assertEqual([r['verdict'] for r in check.queues(self.s)], ['PROBLEM' if bad else 'CONFIGURED']*2)

    def test_delivery(self):
        with patch.object(check, 'queue_path', return_value=self.path), patch.object(check, 'alive', return_value=True) as live:
            for count, limit in [(0, 95), (1, 130), (10, 180)]:
                clock = Clock()
                with patch.object(A, 'queue_snapshot', return_value=(1, 0, 0, ('pending', count))), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(check.delivery(self.s, self.e, check.CLAUDE, 'a', clock)[0], 'QUEUED')
                    self.assertEqual(clock.value, limit)
                    self.assertEqual(len(err.getvalue().splitlines()), (limit - 1) // 15)
            clock = Clock()
            with patch.object(A, 'queue_snapshot', side_effect=lambda *_:(0, 0, 0, ('done' if clock.value >= 35 else 'pending', 0))), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(check.delivery(self.s, self.e, check.CLAUDE, 'a', clock)[0], 'DELIVERED')
                self.assertEqual(clock.value, 35)
            live.return_value = False
            for item, state in [(None, 'FAILED'), (('blocked', 0), 'FAILED'), (('pending', 3), 'QUEUED')]:
                with patch.object(A, 'queue_snapshot', return_value=(1, 0, 0, item)):
                    self.assertEqual(check.delivery(self.s, self.e, check.CLAUDE, 'a', clock)[0], state)
                    self.assertEqual(clock.value, 35)

    def test_search_pages(self):
        def page(cursor='', hits=()):
            return json.dumps(dict(project=self.e['id'], status='incomplete' if cursor else 'exhausted',
                                   traversal_complete=not cursor, next_cursor=cursor, hits=hits))
        hit = dict(Project=self.e['id'], Provider=check.CLAUDE, SessionID='sid', Text='test marker')
        for changes in [{}, {'SessionID':'else'}, {'Text':'else'}, {'Provider':'else'}]:
            row = {}
            pages = [page('more'), page(hits=[dict(hit, **changes)])]
            with patch.object(check, 'invoke', side_effect=pages+[page()]*90) as call, contextlib.redirect_stderr(io.StringIO()) as progress:
                check.search(self.s, self.e, 'marker', 'sid', {check.CLAUDE:row}, Clock())
                self.assertEqual(len(progress.getvalue().splitlines()), 11 if changes else 0)
                self.assertEqual(call.call_args_list[1].args[0][-1], 'more')
                self.assertEqual(row['state'], 'NOT_FOUND' if changes else 'VERIFIED')
        with patch.object(check, 'invoke', return_value=page(hits=[dict(hit, Project='another')])):
            with self.assertRaises(ValueError):
                check.search(self.s, self.e, 'marker', 'sid', {check.CLAUDE:{}}, Clock())

    def test_hook_inputs_and_cleanup(self):
        self.s.registration['command'] = 'python -I -B hook --mapping map'
        def hook(argv, event, home, timeout):
            path = Path(event['transcript_path'])
            paths.append(path)
            self.assertIn('marker', path.read_text())
            self.assertGreater(timeout, 12)
            if failure:
                raise failure
        for failure in [None, ValueError(), SystemExit(143)]:
            paths = []
            with patch.object(check, 'invoke', side_effect=hook), (self.assertRaises(type(failure)) if failure else contextlib.nullcontext()):
                check.send(self.s, self.e, check.CLAUDE, 'sid', 'marker')
            self.assertFalse(paths[0].exists())

    def test_ignored_hangup(self):
        def report(args):
            os.kill(os.getpid(), signal.SIGHUP)
            return dict(status='CONFIGURED')

        previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            with patch.object(check, 'check', report), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, check.run(SimpleNamespace(json=True)))
            self.assertEqual(signal.SIG_IGN, signal.getsignal(signal.SIGHUP))
        finally:
            signal.signal(signal.SIGHUP, previous)

    def test_hangup(self):
        self.signal_cleanup(signal.SIGHUP)

    def test_sigterm(self):
        self.signal_cleanup(signal.SIGTERM)

    def signal_cleanup(self, sig):
        def kill(*args):
            os.kill(os.getpid(), sig)
        self.s.registration['command'] = 'python -I -B hook --mapping map'
        with patch.object(check, 'invoke', side_effect=kill), patch.object(tempfile, 'tempdir', str(self.root)):
            with patch.object(check, 'check', side_effect=lambda _: check.send(self.s, self.e, check.CLAUDE, 's', 'x')):
                with self.assertRaisesRegex(SystemExit, str(128 + sig)):
                    check.run(None)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_isolation(self):
        self.s.config = dict(endpoint='http://127.0.0.1:8780', operator_secret_file='unused')
        with patch.object(A, 'read_search', return_value=(1, 'never-printed')), patch.object(A.Server, 'request') as request:
            for n in (1, 2, 10, 11):
                self.s.doc['projects'] = [
                    dict(id=str(i), name=str(i), archive={'principals': {'search': str(i)}}) for i in range(n)]
                self.s.grants = {e['id']: [] for e in self.s.entries()}
                for target in [None, self.s.entries()[0]]:
                    expected = n-1 if target else n*(n-1) if n <= 10 else n
                    for code, want in [(403, 'CONFIGURED'), (200, 'PROBLEM'), (503, 'WAITING')]:
                        request.return_value = (code, {})
                        rows = list(check.isolation(self.s, target))
                        self.assertEqual([r['verdict'] for r in rows], [want]*expected)
                        self.assertNotIn('never-printed', str(rows))
                        if rows:
                            self.assertIn('op=search', request.call_args.args[1])

    def prepare_probe(self):
        s = self.s
        s.interrupted = False
        s.config = dict(endpoint='http://127.0.0.1:8780', search_routes=str(self.path))
        s.archive_state = 'EXTERNAL'
        s.grants = {self.e['id']: []}
        s.hook_matches = True
        s.registration['command'] = shlex.join([sys.executable, '-I', '-B', 'hook'])
        (s.root / A.SEARCH_CLIENT).parent.mkdir(parents=True)
        (s.root / A.SEARCH_CLIENT).touch()
        rec = self.e['archive']
        rec.update(principals=dict(search='fixture'), files=dict(search_secret='unprinted', search_epoch='unprinted'))
        self.path.write_bytes(A.routes_with(None, rec['alias'], A.search_route(s.config, self.e['id'], rec)))
        for module in ('archive configuration', 'search', 'capture registration'):
            s.add(module, 'PRESENT', 'ok')
        s.add('claude capture', 'PRESENT', 'ok', project=self.e['name'])
        s.add('codex capture', 'WAITING_OWNER', 'trust', project=self.e['name'])

    def test_refusals_and_codex_wait(self):
        self.prepare_probe()
        s = self.s
        with patch.object(check, 'send') as hook:
            for attr, bad in [('archive_state', 'STOPPED'), ('config', None), ('grants', {}), ('archive_fault', True),
                              ('hook_matches', False), ('locked', 'busy'), ('interrupted', True)]:
                with patch.object(s, attr, bad):
                    self.assertTrue(all(r['state'] == 'NOT_PROBED' for r in check.probe(s, self.e)[:2]), attr)
            for row in s.rows[:-1]:
                if row['module'] == 'search':
                    continue  # The selected route is checked independently of other projects.
                with patch.dict(row, state='CONFLICT'):
                    check.probe(s, self.e)
            check.probe(s, None)
            hook.assert_not_called()
            with patch.dict(s.rows[-1], state='OFF'), patch.object(check, 'delivery', return_value=('FAILED', 'hook refused')):
                rows = check.probe(s, self.e)
                self.assertEqual([r['verdict'] for r in rows], ['PROBLEM', 'OFF'])
            hook.side_effect = ValueError('never-printed')
            self.assertNotIn('never-printed', str(check.probe(s, self.e)))
            self.assertEqual(s.rows[-1]['state'], 'WAITING_OWNER')
            self.path.write_bytes(A.routes_with(self.path.read_bytes(), self.e['archive']['alias'], None))
            hook.reset_mock()
            check.probe(s, self.e)
            hook.assert_not_called()

    def test_probe_results(self):
        self.prepare_probe()
        with patch.object(check, 'send'), patch.object(check, 'delivery') as delivery, patch.object(check, 'search') as client:
            for live in (True, False):
                delivery.return_value = ('QUEUED', 'one before')
                with patch.object(check, 'alive', return_value=live):
                    rows = check.probe(self.s, self.e)
                    self.assertEqual([r['verdict'] for r in rows], ['WAITING' if live else 'PROBLEM']*2)
                client.assert_not_called()
            delivery.return_value = ('DELIVERED', 'acknowledged')
            rows = check.probe(self.s, self.e)
            self.assertEqual([r['verdict'] for r in rows], ['WAITING']*2)
            self.assertEqual(set(client.call_args.args[-1]), set(A.CAPTURE_PROVIDERS))
            client.side_effect = ValueError('never-printed')
            rows = check.probe(self.s, self.e)
            self.assertEqual([r['state'] for r in rows], ['FAILED']*2)
            for row in rows:
                self.assertIn('Delivery acknowledged. The search client refused', row['reason'])
            self.assertNotIn('never-printed', str(rows))

    def test_codex_command(self):
        self.s.interpreter = sys.executable
        command = check.projects.codex_command(self.root, self.root, sys.executable)
        record = {'hook': {'commands': {'UserPromptSubmit': command}}}
        with patch.object(check.projects, 'codex_record', return_value=record), patch.object(check, 'invoke') as hook:
            check.send(self.s, self.e, check.CODEX, 'sid', 'test')
            argv = hook.call_args.args[0]
            words = shlex.split(command)
            self.assertEqual(argv, words[:2] + words[3:])
            self.assertNotIn('AF_CODEX_STATUS_FILE', str(argv))
            with patch.object(check.detect.interpreter_trust, 'trusted_interpreter', side_effect=ValueError()):
                with self.assertRaises(check.InterpreterError):
                    check.send(self.s, self.e, check.CODEX, 'sid', 'test')
            with patch.object(check.detect.kit, 'approved_interpreter', side_effect=ValueError('pin changed')):
                with self.assertRaises(check.InterpreterError):
                    check.send(self.s, self.e, check.CODEX, 'sid', 'test')
            hook.assert_called_once()
            record['hook']['commands']['UserPromptSubmit'] += ' extra'
            with self.assertRaises(ValueError):
                check.send(self.s, self.e, check.CODEX, 'sid', 'test')

    def test_routes_and_heartbeats(self):
        s, e = self.s, self.e
        s.config = dict(endpoint='http://127.0.0.1:8780')
        claude, codex = self.root/'claude', self.root/'capture-queue'
        credential = self.root/'fixture'
        credential.write_text(json.dumps(dict(principal_id='fixture')))
        e['archive']['files'] = {'capture_credential':str(credential)}
        e['archive']['principals'] = {'capture':'fixture'}
        s.doc['routes'] = {e['id']: dict(source_instance='source', queue_dir=str(claude), credential_file=str(credential))}
        for provider, folder in [(check.CLAUDE, claude), (check.CODEX, codex)]:
            path = check.queue_path(s, e, provider)
            self.assertEqual(path.parent, folder)
            folder.mkdir()
            path.touch()
        e['archive']['worker'] = 'job'
        old = claude/'other.sqlite3'
        old.touch()
        (claude/'second.sqlite3').touch()
        with patch.object(A, 'worker_loaded') as loaded, patch.object(check, 'alive', return_value=False) as live:
            loaded.return_value = False
            with patch.object(A, 'queue_snapshot', return_value=(0, 0, None, None)):
                rows = list(check.queues(s))
                self.assertEqual([r['module'] for r in rows], ['project worker', 'queue', 'queue', 'other queues'])
                self.assertEqual(rows[-1]['count'], 2)
                self.assertNotIn('external', check.report(rows, [])['summary'])
                self.assertEqual(rows[0]['verdict'], 'PROBLEM')
                self.assertIn('start', rows[0]['reason'].lower())
                self.assertIn('no recent sign', rows[1]['reason'])
                self.assertIn('unknown', rows[2]['reason'])
                self.assertNotIn('stale', rows[1]['reason'])
                Path(str(check.queue_path(s, e, check.CLAUDE))+'.worker').touch()
                loaded.return_value = True
                rows = list(check.queues(s))
                self.assertEqual(rows[0]['verdict'], 'CONFIGURED')
                self.assertIn('loaded', rows[0]['reason'])
                self.assertIn('stale', rows[1]['reason'])
                self.assertNotIn('stale', rows[2]['reason'])
                live.return_value = True
                self.assertIn('live', list(check.queues(s))[1]['reason'])
            with patch.object(A, 'queue_snapshot', side_effect=A.Blocked('busy')):
                self.assertEqual(list(check.queues(s))[1]['verdict'], 'WAITING')
            with patch.object(A, 'queue_snapshot', side_effect=sqlite3.DatabaseError('private')):
                self.assertEqual(list(check.queues(s))[1]['verdict'], 'PROBLEM')

    def test_managed_and_foreign(self):
        s = self.s
        s.interrupted = False
        s.doc_error = None
        s.registration.update(command='kit hook', foreign=['other'])
        s.config = {'endpoint':'http://127.0.0.1:8780'}
        self.e['archive']['principals'] = {'search':'private-identity'}
        examples = [dict(project='sample', status='OK'), dict(project='second', status='NEEDS_REPAIR',
                    changes=[dict(action='edit')], fix='repair'), dict(project='third', status='PROBLEM', problem='missing'),
                    dict(status='PROBLEM', capture='Codex')]
        s.waits = ['owner action']
        s.add('kit', 'OUTDATED', 'private-identity')
        s.add('project', 'PRESENT', 'listed; its managed block is not compared here', project='second')
        s.add('claude capture', 'PRESENT', 'registered; whether the worker runs is not checked', project='second')
        with patch.object(s, 'run', return_value=dict(notes=['notice'])), patch.object(check.projects, 'check_projects', return_value=examples) as managed, patch.object(check, 'queues', return_value=[]) as queues:
            self.assertEqual(check.inspect_host(s), ['notice'])
            self.assertNotIn('not compared here', str(s.rows))
            self.assertNotIn('whether the worker runs', str(s.rows))
            self.assertEqual([r['verdict'] for r in s.rows], ['PROBLEM', 'CONFIGURED', 'CONFIGURED', 'WAITING', 'CONFIGURED', 'PROBLEM', 'PROBLEM', 'PROBLEM'])
            self.assertNotIn('private-identity', str(s.rows))
            self.assertIn('clone', s.rows[0]['reason'])
            self.assertNotIn('clone', s.rows[1]['reason'])
            self.assertEqual(s.rows[5]['action'], 'repair')
            self.assertEqual(s.rows[-1]['module'], 'claude capture')
            queues.assert_called_once()
            managed.reset_mock()
            s.locked = 'busy'
            check.inspect_host(s)
            managed.assert_not_called()

    def test_cli_reports(self):
        s = self.s
        args = SimpleNamespace(probe=True, project=self.e['name'], home=self.root, kit=self.root, context=None, json=True)
        s.config = {}
        with patch.object(check.detect, 'Survey', return_value=s), patch.object(check.detect.host, 'kit_state', return_value='installed'), patch.object(check, 'inspect_host', return_value=[]), patch.object(check, 'probe', return_value=[dict(module='probe', provider=check.CODEX, reason='one', verdict='WAITING')]) as send:
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(check.run(args), 3)
            result = json.loads(output.getvalue())
            self.assertIn('Codex', result['modules'][0]['reason'])
            send.assert_called_once_with(s, self.e)
            args.project = 'missing'
            check.check(args)
            self.assertIsNone(send.call_args.args[1])
            args.json, args.project, args.probe = False, None, False
            s.config = {'endpoint':'http://127.0.0.1:8780'}
            s.archive_state = 'PRESENT'
            with contextlib.redirect_stdout(io.StringIO()) as output, patch.object(check, 'isolation', return_value=[]) as pairs:
                check.run(args)
                pairs.assert_called_once()
                self.assertIn('Isolation', output.getvalue())
                self.assertFalse(output.getvalue().startswith('{'))
            send.reset_mock()
            args.project = 'missing'
            check.check(args)
            send.assert_not_called()
            args.project = None
            with patch.object(check.detect.host, 'kit_state', return_value='fresh'):
                self.assertIn('setup', check.check(args)['summary'])

    def test_delivery_without_heartbeat(self):
        with patch.object(check, 'queue_path', return_value=self.path), patch.object(check, 'alive', return_value=False), patch.object(A, 'queue_snapshot', return_value=(1, 0, 0, ('pending', 2))):
            status, msg = check.delivery(self.s, self.e, check.CLAUDE, 'turn', Clock())
            self.assertIn('no sign', msg)
            self.assertIn('2', msg)

    def test_retries_and_journal(self):
        self.queue()
        real = sqlite3.connect
        with patch.object(A.sqlite3, 'connect', side_effect=[sqlite3.OperationalError('database is locked'), real(self.path)]):
            self.assertEqual(A.queue_snapshot(self.path)[:2], (2, 1))
        Path(str(self.path)+'-journal').touch(mode=0o600)
        with patch.object(A.sqlite3, 'connect', side_effect=sqlite3.OperationalError('readonly database')):
            with self.assertRaisesRegex(A.Blocked, 'worker'):
                A.queue_snapshot(self.path)

    def test_search_deadline_and_refusals(self):
        clock = Clock()
        row = dict(state='DELIVERED')
        def pause(*args):
            clock.sleep(15)
            return json.dumps(dict(status='incomplete', project=self.e['id'], hits=[], next_cursor=str(clock.value)))
        with patch.object(check, 'invoke', side_effect=pause), contextlib.redirect_stderr(io.StringIO()) as progress:
            check.search(self.s, self.e, 'q', 's', {check.CLAUDE:row}, clock)
            self.assertEqual(clock.value, 180)
            self.assertEqual(len(progress.getvalue().splitlines()), 11)
            self.assertEqual(row['state'], 'DELIVERED')
        base = dict(status='incomplete', project=self.e['id'], hits=[], next_cursor='repeated', traversal_complete=False)
        for changes in [{}, dict(project='other'), dict(status='error'), dict(next_cursor=''), dict(status='exhausted')]:
            with patch.object(check, 'invoke', return_value=json.dumps(dict(base, **changes))), self.assertRaises(ValueError):
                check.search(self.s, self.e, 'q', 's', {check.CLAUDE:{}}, Clock())

    def test_slow_pages_and_cycles(self):
        def page(cursor, stop='time_limit'):
            return json.dumps(dict(status='incomplete', project=self.e['id'], hits=[], next_cursor=cursor, stop_reason=stop))

        for first in ([], [page('a', 'page_limit')]):
            clock = Clock()
            row = dict(state='DELIVERED', verdict='WAITING')
            cursor = 'a' if first else ''
            pages = first + [page(cursor, 'byte_limit')] + [page(cursor)] * 89
            with patch.object(check, 'invoke', side_effect=pages) as call, contextlib.redirect_stderr(io.StringIO()):
                check.search(self.s, self.e, 'q', 's', {check.CLAUDE:row}, clock)
            self.assertEqual(clock.value, 180)
            self.assertEqual(call.call_count, len(pages))
            self.assertEqual(row, dict(state='DELIVERED', verdict='WAITING'))
            self.assertEqual(call.call_args.args[0][-1], cursor)
        with patch.object(check, 'invoke', side_effect=[page('', 'byte_limit'), page('b', 'cursor_cycle')]), self.assertRaises(ValueError):
            check.search(self.s, self.e, 'q', 's', {check.CLAUDE:{}}, Clock())
        for pages in [[page('a'), page('b'), page('a')], [page('', 'cursor_cycle')]]:
            with patch.object(check, 'invoke', side_effect=pages), self.assertRaises(ValueError):
                check.search(self.s, self.e, 'q', 's', {check.CLAUDE:{}}, Clock())

    def test_registered_python_without_pin(self):
        self.prepare_probe()
        s = self.s
        s.interpreter = None
        s.add('python pin', 'WAITING_OWNER', 'no pin')
        # Another project's damaged search route does not block this one.
        s.rows[1]['state'] = 'CONFLICT'
        with patch.object(check, 'send', side_effect=ValueError()) as send:
            check.probe(s, self.e)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(s.interpreter, sys.executable)
            send.reset_mock()
            with patch.object(check.detect.interpreter_trust, 'trusted_interpreter', side_effect=ValueError('private')):
                self.assertIn('interpreter', check.probe(s, self.e)[0]['reason'])
            send.assert_not_called()
            with patch.object(check.detect.kit, 'approved_interpreter', side_effect=ValueError('pin changed')):
                self.assertIn('interpreter', check.probe(s, self.e)[0]['reason'])
            for attr, value, reason in [('config', None, 'archive configuration'), ('grants', {}, 'grants'),
                                        ('archive_fault', True, 'the archive'), ('hook_matches', False, 'capture registration')]:
                with patch.object(s, attr, value):
                    self.assertIn(reason, check.probe(s, self.e)[0]['reason'])
            with patch.dict(s.rows[3], state='CONFLICT'):
                self.assertIn('project capture', check.probe(s, self.e)[0]['reason'])
            (s.root / A.SEARCH_CLIENT).unlink()
            self.assertIn('search route', check.probe(s, self.e)[0]['reason'])
            (s.root / A.SEARCH_CLIENT).touch()
            self.path.write_text('{')
            self.assertIn('search route', check.probe(s, self.e)[0]['reason'])
            send.assert_not_called()

    def test_hand_enrolled_private_queue(self):
        self.e.pop('archive')
        self.s.config = dict(endpoint='http://127.0.0.1:8780')
        credential = self.root / 'manual.json'
        credential.write_text(json.dumps(dict(principal_id='manual')))
        self.s.doc['routes'][self.e['id']].update(queue_dir=str(self.root), credential_file=str(credential))
        with patch.dict(self.e['capabilities']['capture'], enabled=False):
            self.assertEqual(list(check.queues(self.s)), [])
        with patch.dict(self.s.doc, routes={}):
            self.assertEqual(list(check.queues(self.s)), [])
        self.path = check.queue_path(self.s, self.e, check.CLAUDE)
        with self.queue() as db:
            db.execute("update items set state='done'")
        db.close()
        with patch.object(A, 'worker_sign', return_value=True), patch.object(A, 'worker_serves', return_value=True) as serving:
            row, = check.queues(self.s)
            self.assertEqual((row['verdict'], row['worker']), ('CONFIGURED', 'live'))
            serving.assert_called_once()
            for mode in (0o644, 0o400):
                self.path.chmod(mode)
                self.assertEqual(next(check.queues(self.s))['verdict'], 'PROBLEM')
            self.path.chmod(0o600)
            journal = Path(str(self.path) + '-journal')
            journal.touch()
            journal.chmod(0o644)
            self.assertEqual(next(check.queues(self.s))['verdict'], 'PROBLEM')
            journal.unlink()
            wal = Path(str(self.path) + '-wal')
            wal.touch(mode=0o600)
            self.assertEqual(next(check.queues(self.s))['verdict'], 'PROBLEM')
            wal.unlink()
            alias = self.root / 'alias'
            alias.symlink_to(self.root)
            child = self.root / 'child'
            child.mkdir(mode=0o700)
            canonical = child / self.path.name
            canonical.write_bytes(self.path.read_bytes())
            canonical.chmod(0o600)
            with self.assertRaises(ValueError):
                A.queue_snapshot(alias / 'child' / self.path.name)
            self.root.chmod(0o755)
            self.assertEqual(next(check.queues(self.s))['verdict'], 'PROBLEM')
            self.root.chmod(0o700)
            original = self.path.rename(self.root / 'original')
            self.path.symlink_to(original)
            self.assertEqual(next(check.queues(self.s))['verdict'], 'PROBLEM')
            self.path.unlink()
            os.link(original, self.path)
            self.assertEqual(next(check.queues(self.s))['verdict'], 'PROBLEM')

    def test_project_errors_are_local(self):
        s = self.s
        s.interrupted = False
        s.doc_error = None
        s.registration.update(command='registered', foreign=[])
        second = self.root / 'second'
        second.mkdir()
        s.doc['projects'].append(dict(self.e, name='second', id='second', root=str(second)))
        s.doc['routes']['second'] = {'source_instance':'second'}
        settings = self.root / '.claude/settings.json'
        settings.parent.mkdir()
        settings.write_text('{')
        with patch.object(s, 'run', return_value=dict(notes=[])), patch.object(check.projects, 'check_projects', return_value=[]):
            check.inspect_host(s)
        self.assertEqual([(r['project'], r['verdict']) for r in s.rows], [('sample', 'PROBLEM')])
        self.assertIn('settings', s.rows[0]['reason'])
        with patch.object(check, 'prerequisite', return_value=None), patch.object(check, 'send', side_effect=ValueError()) as send:
            s.add('claude capture', 'PRESENT', 'registered', project='second')
            check.probe(s, s.doc['projects'][1])
            self.assertEqual(send.call_args.args[1]['name'], 'second')
            s.rows.pop()
        with patch.object(s, 'run', return_value=dict(notes=[])), patch.object(check.projects, 'check_projects', return_value=[]):
            check.inspect_host(s)
            self.assertEqual(len(s.rows), 1)
            s.rows.clear()
            with patch.dict(s.registration, command=None):
                check.inspect_host(s)
                self.assertEqual(s.rows, [])
        with patch.object(s, 'run', return_value=dict(notes=[])), patch.object(check.projects, 'check_projects', return_value=[]), \
             patch.object(check.detect, 'project_hooks', side_effect=[PermissionError(), []]):
            check.inspect_host(s)
        self.assertEqual([(r['project'], r['verdict']) for r in s.rows], [('sample', 'PROBLEM')])
        s.config = dict(endpoint='http://127.0.0.1:8780')
        with patch.object(s, 'codex_own', return_value=True), patch.object(check, 'queue_path', side_effect=[OSError(), self.path, self.path, self.path]), patch.object(check, 'alive', return_value=False):
            rows = list(check.queues(s))
            self.assertEqual(rows[0]['verdict'], 'PROBLEM')
            self.assertEqual(rows[-1]['project'], 'second')

    def test_archive_outage_during_comparison(self):
        s = self.s
        s.interrupted = False
        s.doc_error = None
        s.archive_state = 'STOPPED'
        with patch.object(s, 'run', return_value=dict(notes=[])), patch.object(check.projects, 'load', return_value=s.doc), \
             patch.object(check.projects, 'install', side_effect=A.ArchiveUnavailable('offline')), \
             patch.object(check.projects, 'codex_health'), patch.object(check.projects, 'worker_health', return_value=None):
            check.inspect_host(s)
        self.assertEqual(s.rows[0]['verdict'], 'WAITING')
        self.assertIn('archive does not answer', s.rows[0]['reason'])
        with patch.object(A.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = OSError()
            with self.assertRaises(A.ArchiveUnavailable):
                A.Server(dict(endpoint='http://127.0.0.1:8780', operator_secret_file='unused')).health()
        with patch.object(check.projects, 'load', return_value=s.doc), \
             patch.object(check.projects, 'install', side_effect=A.Blocked('local conflict')), \
             patch.object(check.projects, 'codex_health', return_value=None), patch.object(check.projects, 'worker_health', return_value=None):
            self.assertEqual(check.projects.check_projects(s.root, report_unavailable=True)[0]['status'], 'PROBLEM')

    def test_plain_summary_and_groups(self):
        rows = [dict(module='probe', provider=p, verdict='VERIFIED', reason='found') for p in A.CAPTURE_PROVIDERS]
        doc = check.report(rows, [])
        self.assertEqual(doc['status'], 'VERIFIED')
        self.assertIn('2 of 2', doc['summary'])
        self.assertEqual(len(doc['modules']), 2)
        with patch.object(check, 'check', return_value=doc), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check.run(SimpleNamespace(json=True)), 0)
        rows.extend(dict(module='project', project=n, verdict='CONFIGURED', reason='same', action='none') for n in ('one', 'two'))
        rows.extend([dict(module='worker', verdict='WAITING', reason='wait', action='start'),
                     dict(module='kit', verdict='PROBLEM', reason='broken', action='repair')])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            check.print_report(check.report(rows, []))
        lines = output.getvalue().splitlines()
        self.assertIn('1 problem, 1 step waits for you', lines[0])
        self.assertIn('PROBLEM', lines[1])
        self.assertLess(lines.index('  Next: repair'), lines.index('  Next: start'))
        self.assertIn('one, two', output.getvalue())
        self.assertNotIn('none', output.getvalue())
        for row in rows[-2:]:
            row['action'] = 'none'
        with contextlib.redirect_stdout(io.StringIO()) as fallback:
            check.print_report(check.report(rows, []))
        self.assertNotIn('Next: none', fallback.getvalue())
        self.assertEqual(check.report(rows, [])['status'], 'PROBLEM')
        self.assertEqual(check.report(rows[:-1], [])['status'], 'WAITING')
        rows.pop()
        rows.pop()
        rows[1].update(verdict='OFF')
        self.assertIn('1 of 1', check.report(rows, [])['summary'])

    def test_safe_error(self):
        args = SimpleNamespace(home=self.root, kit=self.root/'kit', json=True)
        for exc in [ValueError('x'*900), ValueError(str(self.root/'example')), RuntimeError('unprinted'), KeyError('unprinted'), ValueError('secret=unprinted')]:
            with patch.object(check, 'check', side_effect=exc), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(check.run(args), 1)
            summary = json.loads(out.getvalue())['summary']
            self.assertIn(type(exc).__name__, summary)
            self.assertIn('setup', summary)
            self.assertLess(len(summary), 750)
            self.assertNotIn('unprinted', summary)
            self.assertNotIn(str(self.root), summary)
            if 'example' in str(exc):
                self.assertIn('~/example', summary)

    def test_owner_notes(self):
        s = self.s
        rows = dict(claude='not found; Windows side: available', **{'systemd lingering':'off'})
        s.config = {'worker': {'kind':'none'}}
        s.add('capture worker', 'MISSING', 'fixture')
        with patch.object(check.detect.host, 'leftovers', return_value=[]):
            s.add_notes(rows)
            self.assertEqual(s.waits, s.notes)
            self.assertEqual(len(s.waits), 3)
            self.assertIn('Windows', s.waits[0])
            self.assertIn('worker', s.waits[1])
            self.assertIn('loginctl', s.waits[2])

    def test_wrong_and_missing_routes(self):
        self.prepare_probe()
        self.s.rows.extend([dict(module='queue', verdict='CONFIGURED'), dict(module='managed blocks', status='OK')])
        rec = self.e['archive']
        with patch.object(check, 'send', side_effect=ValueError('private')) as send:
            check.probe(self.s, self.e)
            self.assertEqual(send.call_count, 2)
            send.reset_mock()
            route = A.search_route(self.s.config, 'another', rec)
            self.path.write_bytes(A.routes_with(None, rec['alias'], route))
            rows = check.probe(self.s, self.e)
            self.assertEqual([r['state'] for r in rows[:2]], ['NOT_PROBED']*2)
            send.assert_not_called()

    def test_archive_faults(self):
        s = self.s
        s.config = dict(endpoint='http://127.0.0.1:8780', operator_secret_file='unused')
        with patch.object(A.Server, 'request') as request, patch.object(s, 'check_grants'):
            for change in [{}, {'mongo_up':False}, {'postgres_up':False}, {'capture_enabled':False}]:
                request.return_value = 200, dict(table.HEALTH, **change)
                s.recorded_archive()
                self.assertEqual(s.archive_fault, bool(change))

    def test_dashboard_registration(self):
        import dashboard_init as init
        s = self.s
        with patch.object(s, 'dashboard_traces', return_value=['leftovers']), patch.object(init, 'probe', side_effect=RuntimeError('reached service check')):
            for recorded, configured in [(False, False), (True, False), (False, True), (True, True)]:
                with patch.object(check.detect, 'exists', side_effect=[recorded, configured]):
                    if recorded or configured:
                        with self.assertRaisesRegex(RuntimeError, 'service check'):
                            s.dashboard({})
                    else:
                        s.dashboard({})
                        self.assertEqual(s.rows[-1]['state'], 'CONFLICT')
                self.assertEqual(s.dashboard_optional, not (recorded or configured))

    def test_registered_dispatcher(self):
        s = self.s
        s.interpreter = sys.executable
        paths = dict(managed_root=s.root, home=s.home, python=s.interpreter)
        connector = SimpleNamespace(validate_spec=lambda *a, **kw:paths, current=lambda _:dict(command='owned'), command=lambda _:'owned')
        with patch.object(s, 'record', return_value={'spec':{}}), patch.object(check.projects, 'private_json'), patch.object(check.projects, '_load', return_value=connector), patch.object(check.projects, 'check_mapping'), patch.object(check.projects, 'capture_context'):
            for key in [None, *paths]:
                with patch.dict(paths, {key:'other'} if key else {}):
                    s.claude_registration()
                    self.assertEqual(s.hook_matches, key in (None, 'python'))
            connector.current = lambda _:dict(command='other')
            s.claude_registration()
            self.assertFalse(s.hook_matches)

    def test_environment(self):
        with patch.dict(os.environ, AF_CODEX_STATUS_FILE='private', AF_CAPTURE_ENDPOINT='private'):
            result = check.invoke([sys.executable, '-I', '-B', '-c', 'import os;print([k for k in os.environ if k.startswith("AF_")])'],
                                  {}, self.root, 15)
            self.assertEqual(result.strip(), '[]')


if __name__ == '__main__':
    unittest.main()
