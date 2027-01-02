"""Archive access on `project install/remove` (T15 P6) against a real local factory server.

The server is built from the server module and runs without databases on a random
loopback port with a synthetic operator token; launchctl is a recording fake. Skipped without Go.
"""
import argparse
import importlib.util
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
import plistlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from storage_source import SERVER, storage_package
from native_trust import native_trust, spoil_link, trust_link  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


T = load('projects_archive_base', ROOT / 'tests/projects/test_projects.py')
P, k, git_init = T.P, T.k, T.git_init
A = P.A
GO = shutil.which('go') or ('/usr/local/go/bin/go' if os.access('/usr/local/go/bin/go', os.X_OK) else None)
BUILD = {}

FAKE_LAUNCHCTL = """#!/bin/sh
d='{d}'
echo "$@" >> "$d/calls"
case "$1" in
  print) grep -qx "${{2##*/}}" "$d/loaded" 2>/dev/null ;;
  bootstrap) [ -e "$d/fail-bootstrap" ] && exit 5; basename "$3" .plist >> "$d/loaded" ;;
  bootout) grep -vx "${{2##*/}}" "$d/loaded" > "$d/loaded.new"; mv "$d/loaded.new" "$d/loaded" ;;
esac
"""


def factory_binary():
    if 'path' not in BUILD:
        out = Path(tempfile.mkdtemp(prefix='factory-bin-')) / 'factory'
        r = subprocess.run([GO, 'build', '-o', str(out), './cmd/factory'], cwd=storage_package() / SERVER,
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0: raise RuntimeError('go build failed: ' + r.stderr[-2000:])
        BUILD['path'] = out
    return BUILD['path']


class MintTimes(unittest.TestCase):
    def test_record_times_warning(self):
        server = A.Server({'endpoint': 'fixture', 'operator_secret_file': 'unused'})
        for reply in ({}, {'record_times': False}, {'record_times': True}):
            warning = io.StringIO()
            with self.subTest(reply=reply), redirect_stderr(warning), \
                    patch.object(server, 'operator', return_value=(201, reply)):
                self.assertEqual('minted', server.mint('p', 'p', False))
                lines = warning.getvalue().splitlines()
                self.assertEqual(0 if reply.get('record_times') else 1, len(lines))
                if lines:
                    self.assertIn('offline metadata upgrade', lines[0])


@native_trust
class ArchiveInterpreterTests(unittest.TestCase):
    def test_trusted_symlink_preserves_plist_argument(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            dirs = [root/name for name in ('capture','search','agents','logs')]
            for directory in dirs: directory.mkdir(mode=0o700)
            token = root/'operator.json'; token.write_text('{}'); token.chmod(0o600)
            link = root/'python-link'; link.symlink_to(Path(sys.executable).resolve()); trust_link(link)
            cfg = {'schema':1,'endpoint':A.ENDPOINT,'operator_secret_file':str(token),
                   'capture_dir':str(dirs[0]),'search_dir':str(dirs[1]),
                   'search_routes':str(root/A.SEARCH_CLIENT.replace('archive_search.py','search-routes.json')),
                   'worker':{'kind':'launchd','agents_dir':str(dirs[2]),'log_dir':str(dirs[3]),'python':str(link)}}
            self.assertEqual(cfg,A.check_config(root,cfg))
            route = {'source_instance':'fixture','credential_file':str(token),'queue_dir':str(dirs[0])}
            raw = A.plist_bytes(cfg,root,'fixture',route,{'worker':'fixture-worker'},'fixture')
            self.assertEqual(str(link),plistlib.loads(raw)['ProgramArguments'][0])
            spoil_link(link)
            with self.assertRaisesRegex(A.Blocked,'world-writable'): A.check_config(root,cfg)


@unittest.skipUnless(GO, 'Go toolchain is not available')
class Archive(T.Base):
    capture = True

    def setUp(self):
        super().setUp()
        self.base = self.cf.base
        self.ops = self.private_dir('ops')
        self.token = self.ops / 'operator.json'
        self.operator_secret = 'synthetic-operator-secret-0123456789'
        self.token.write_text(json.dumps({'id': 'op-test', 'secret': self.operator_secret})); self.token.chmod(0o600)
        self.start_server()
        self.capture_dir, self.search_dir = self.private_dir('capture'), self.private_dir('search')
        self.logs, self.agents = self.private_dir('logs'), self.private_dir('agents')
        self.fake = self.private_dir('launchd')
        script = self.fake / 'launchctl'
        script.write_text(FAKE_LAUNCHCTL.format(d=self.fake)); script.chmod(0o700)
        self.addCleanup(setattr, A, 'LAUNCHCTL', A.LAUNCHCTL)
        A.LAUNCHCTL = str(script)
        self.routes = self.kit / 'runtime/storage/deploy/search-client/search-routes.json'
        self.routes.parent.mkdir(parents=True, exist_ok=True)
        self.ok('migrate', '--apply')

    def private_dir(self, name):
        p = self.base / name
        p.mkdir(mode=0o700)
        return p

    def start_server(self):
        state = self.base / 'state'
        subprocess.run([str(factory_binary()), '-init', '-state', str(state), '-operator-token', str(self.token)],
                       check=True, capture_output=True, timeout=60)
        log = open(self.base / 'server.log', 'w+')
        self.server = subprocess.Popen([str(factory_binary()), '-state', str(state), '-listen', '127.0.0.1:0',
                                        '-operator-token', str(self.token)], stdout=log, stderr=subprocess.STDOUT)
        self.addCleanup(self.stop_server)
        self.addCleanup(log.close)
        deadline = time.time() + 30
        while time.time() < deadline:
            log.seek(0)
            for line in log.read().splitlines():
                if line.startswith('LISTEN '): self.endpoint = 'http://' + line.split()[1]; return
            time.sleep(0.05)
        self.fail('factory server did not start')

    def stop_server(self):
        if self.server.poll() is None:
            self.server.terminate(); self.server.wait(10)

    def configure(self, *extra):
        argv = ['archive', '--endpoint', self.endpoint, '--operator-secret-file', str(self.token),
                '--capture-dir', str(self.capture_dir), '--search-dir', str(self.search_dir),
                '--search-routes', str(self.routes), '--worker', 'launchd', '--agents-dir', str(self.agents),
                '--log-dir', str(self.logs), '--python', str(Path(sys.executable).resolve()), *extra]
        return self.ok(*argv, '--apply')

    # --- server-side observations -----------------------------------------------------------

    def whoami(self, ident, op, principal, epoch, secret):
        q = urllib.parse.urlencode({'project': ident, 'op': op})
        req = urllib.request.Request(f'{self.endpoint}/v1/whoami?{q}', headers={
            'X-Principal-Id': principal, 'X-Grant-Epoch': str(epoch), 'X-Secret': secret})
        try:
            with urllib.request.urlopen(req, timeout=10) as r: return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def operator(self, path, body):
        req = urllib.request.Request(self.endpoint + path, data=json.dumps(body).encode(), method='POST',
                                     headers={'X-Operator-Secret': self.operator_secret})
        try:
            with urllib.request.urlopen(req, timeout=10) as r: return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def creds(self, name):
        cap_path = self.capture_dir / f'{name}.cred.json'
        cap = json.loads(cap_path.read_text()) if cap_path.exists() else None
        search = None
        if (self.search_dir / f'{name}.search.secret').exists():
            search = (int((self.search_dir / f'{name}.search.epoch').read_text()),
                      (self.search_dir / f'{name}.search.secret').read_text().rstrip('\n'))
        return cap, search

    def calls(self):
        p = self.fake / 'calls'
        return p.read_text().splitlines() if p.exists() else []

    def assert_no_secret(self, out, *secrets):
        text = json.dumps(out)
        for s in (self.operator_secret, *secrets):
            self.assertNotIn(s, text)

    # --- cases ---------------------------------------------------------------------------------

    def install(self, name='alpha', *extra):
        project = git_init(self.base / name)
        return project, self.ok('install', '--project', str(project), *extra, '--apply')

    def test_install_issues_two_separate_grants_files_route_contract_worker(self):
        self.configure()
        project, out = self.install()
        self.assertEqual('APPLIED', out['status'], out)
        ident = out['project']['id']
        self.assertEqual('started', out['archive']['worker'])
        self.assertEqual('minted', out['archive']['project'])
        cap, (s_epoch, s_secret) = self.creds('alpha')
        self.assert_no_secret(out, cap['secret'], s_secret)
        cap_p, search_p = f'p-{ident}-capture', f'p-{ident}-search'
        self.assertEqual(cap_p, cap['principal_id'])
        # Each file's epoch is the live grant's: the server accepts it, and only for its own op.
        self.assertEqual(200, self.whoami(ident, 'capture', cap_p, cap['epoch'], cap['secret']))
        self.assertEqual(403, self.whoami(ident, 'search', cap_p, cap['epoch'], cap['secret']))
        self.assertEqual(200, self.whoami(ident, 'search', search_p, s_epoch, s_secret))
        self.assertEqual(403, self.whoami(ident, 'capture', search_p, s_epoch, s_secret))
        for f in (self.capture_dir / 'alpha.cred.json', self.search_dir / 'alpha.search.secret',
                  self.search_dir / 'alpha.search.epoch'):
            self.assertEqual(0o600, f.stat().st_mode & 0o777)
        route = json.loads(self.routes.read_text())['projects']['alpha']
        self.assertEqual({'project_id': ident, 'principal_id': search_p, 'credential_format': 'split',
                          'secret_file': str(self.search_dir / 'alpha.search.secret'),
                          'epoch_file': str(self.search_dir / 'alpha.search.epoch'),
                          'port': int(self.endpoint.rsplit(':', 1)[1])}, route)
        contract = self.kit / k.STATE / 'search-contracts' / f'{ident}.md'
        self.assertIn('archive_search.py alpha', contract.read_text())
        self.assertIn(str(contract), (project / 'AGENTS.local.md').read_text())
        plist = self.agents / 'local.ai-factory.capture.alpha.plist'
        raw = plist.read_bytes()
        self.assertEqual(0o600, plist.stat().st_mode & 0o777)
        for s in (cap['secret'], s_secret, self.operator_secret): self.assertNotIn(s.encode(), raw)
        import plistlib
        doc = plistlib.loads(raw)
        self.assertEqual(['-I', '-B', str(self.kit / A.BRIDGE), '--worker'], doc['ProgramArguments'][1:])
        row = json.loads(self.mapping.read_text())['projects'][-1]
        self.assertEqual(str(self.capture_dir / 'alpha.cred.json'), row['credential_file'])
        self.assertEqual(row['queue_dir'], doc['EnvironmentVariables']['AF_CAPTURE_QUEUE_DIR'])
        self.assertIn(f'bootstrap gui/{os.getuid()} {plist}', self.calls())
        listed = self.ok('list')
        self.assertEqual({'enabled': True, 'alias': 'alpha'}, listed['projects'][-1]['capabilities']['search'])
        text = json.dumps(listed)
        for p in (str(self.capture_dir), str(self.search_dir), str(plist)): self.assertNotIn(p, text)
        # A full rerun probes the live state and changes nothing.
        files = self.snapshot(self.list_path, self.routes, contract, plist, self.mapping, project / 'AGENTS.local.md')
        rerun = self.ok('install', '--project', str(project), '--apply')
        self.assertEqual('NOOP', rerun['status'], rerun)
        self.assertEqual(files, self.snapshot(*map(Path, files)))

    def test_failure_after_grants_revokes_them_and_restores_files(self):
        self.configure()
        import uuid
        project, ident = git_init(self.base / 'alpha'), str(uuid.uuid4())
        made = []
        real = A.new_secret
        self.addCleanup(setattr, A, 'new_secret', real)
        A.new_secret = lambda: made.append(real()) or made[-1]
        P.FAULT = ('before-list', RuntimeError('injected'))
        before = self.snapshot(self.mapping, self.list_path, project / 'AGENTS.local.md')
        out = self.blocked('install', '--project', str(project), '--id', ident, '--apply')
        self.assertIn('issued grants were revoked', out['reason'])
        self.assert_no_secret(out, *made)
        self.assertEqual(before, self.snapshot(self.mapping, self.list_path, project / 'AGENTS.local.md'))
        self.assertEqual([], list(self.capture_dir.iterdir()) + list(self.search_dir.iterdir()))
        self.assertFalse(self.routes.exists())
        self.assertEqual([], [c for c in self.calls() if c.startswith('bootstrap')])
        # Issued at epoch 1, revoked since: the server refuses both, whatever epoch is presented.
        for (op, role), secret in zip((('capture', 'capture'), ('search', 'search')), made):
            for epoch in (1, 2):
                self.assertEqual(403, self.whoami(ident, op, f'p-{ident}-{role}', epoch, secret))
        # Rerun after the failure enrolls cleanly (the project is already minted: explicit --id reuses it).
        P.FAULT = None
        again = self.ok('install', '--project', str(project), '--id', ident, '--apply')
        self.assertEqual('existing', again['archive']['project'])

    def test_remove_revokes_each_recorded_grant_and_deletes_every_file(self):
        self.configure()
        project, out = self.install()
        ident = out['project']['id']
        cap, (s_epoch, s_secret) = self.creds('alpha')
        plan = self.ok('remove', '--project', str(project))
        self.assertEqual(sorted([f'p-{ident}-capture', f'p-{ident}-search']), plan['archive']['revoke'])
        removed = self.ok('remove', '--project', str(project), '--apply')
        self.assertEqual('APPLIED', removed['status'], removed)
        self.assertEqual(403, self.whoami(ident, 'capture', cap['principal_id'], cap['epoch'], cap['secret']))
        self.assertEqual(403, self.whoami(ident, 'search', f'p-{ident}-search', s_epoch, s_secret))
        self.assertEqual([], list(self.capture_dir.iterdir()) + list(self.search_dir.iterdir()))
        self.assertEqual([], list(self.agents.iterdir()))
        self.assertNotIn('alpha', json.loads(self.routes.read_text())['projects'])
        self.assertFalse((self.kit / k.STATE / 'search-contracts' / f'{ident}.md').exists())
        self.assertIn(f'bootout gui/{os.getuid()}/local.ai-factory.capture.alpha', self.calls())
        self.assertEqual([], [e for e in json.loads(self.list_path.read_text())['projects'] if e['id'] == ident])
        self.assertTrue((self.base / 'state').is_dir())  # archive data stays
        # No backup holds a credential copy.
        backups = self.kit / k.STATE / P.BACKUPS
        for f in backups.rglob('*'):
            if f.is_file():
                for s in (cap['secret'], s_secret): self.assertNotIn(s.encode(), f.read_bytes())

    def test_server_down_stops_before_any_write(self):
        self.configure()
        self.stop_server()
        project = git_init(self.base / 'alpha')
        before = self.snapshot(self.mapping, self.list_path, project / 'AGENTS.local.md')
        out = self.blocked('install', '--project', str(project), '--apply')
        self.assertIn('not reachable', out['reason'])
        self.assertEqual(before, self.snapshot(*map(Path, before)))
        self.assertEqual([], list(self.capture_dir.iterdir()) + list(self.search_dir.iterdir()))

    def test_existing_alias_or_credential_stops(self):
        self.configure()
        self.routes.write_text(json.dumps({'version': 1, 'projects': {'alpha': {}}})); self.routes.chmod(0o600)
        project = git_init(self.base / 'alpha')
        listed = self.list_path.read_bytes()
        self.assertIn('alias alpha already exists', self.blocked('install', '--project', str(project), '--apply')['reason'])
        self.routes.unlink()
        (self.search_dir / 'alpha.search.secret').write_text('old'); (self.search_dir / 'alpha.search.secret').chmod(0o600)
        self.assertIn('search_secret', self.blocked('install', '--project', str(project), '--apply')['reason'])
        self.assertEqual(listed, self.list_path.read_bytes())

    def test_no_capture_issues_search_only_and_remove_revokes_only_it(self):
        self.configure()
        project, out = self.install('beta', '--no-capture')
        ident = out['project']['id']
        self.assertEqual([f'p-{ident}-search'], out['archive']['will_issue'])
        self.assertIsNone(out['archive']['worker'])
        cap, (s_epoch, s_secret) = self.creds('beta')
        self.assertIsNone(cap)
        self.assertEqual(200, self.whoami(ident, 'search', f'p-{ident}-search', s_epoch, s_secret))
        self.assertEqual([], list(self.agents.iterdir()))
        self.assertEqual('NOOP', self.ok('install', '--project', str(project), '--apply')['status'])
        removed = self.ok('remove', '--project', str(project), '--apply')
        self.assertEqual([f'p-{ident}-search'], removed['archive']['revoke'])
        self.assertEqual(403, self.whoami(ident, 'search', f'p-{ident}-search', s_epoch, s_secret))
        self.assertEqual([], list(self.search_dir.iterdir()))

    def test_failed_bootstrap_is_retried_by_rerun_then_noop(self):
        self.configure()
        (self.fake / 'fail-bootstrap').write_text('')
        project, out = self.install()
        self.assertIn('bootstrap failed', out['archive']['worker'])
        (self.fake / 'fail-bootstrap').unlink()
        plan = self.ok('install', '--project', str(project))
        self.assertEqual('bootstrap needed', plan['archive']['worker'])
        again = self.ok('install', '--project', str(project), '--apply')
        self.assertEqual('started', again['archive']['worker'])
        self.assertEqual('NOOP', self.ok('install', '--project', str(project), '--apply')['status'])

    def test_rerun_with_revoked_grant_is_blocked_naming_it(self):
        self.configure()
        project, out = self.install()
        ident = out['project']['id']
        self.assertEqual(200, self.operator('/v1/grants/revoke', {'principal_id': f'p-{ident}-search'}))
        reason = self.blocked('install', '--project', str(project), '--apply')['reason']
        self.assertIn(f'search grant p-{ident}-search is not accepted', reason)
        self.assertNotIn('capture grant', reason)

    def test_existing_id_needs_explicit_flag_and_is_reused(self):
        self.configure()
        import uuid
        ident = str(uuid.uuid4())
        self.assertEqual(201, self.operator('/v1/projects', {'UUID': ident, 'Label': 'old'}))
        project, out = self.install('alpha', '--id', ident)
        self.assertEqual('existing', out['archive']['project'])

    def test_capture_credential_install_is_not_archive_managed(self):
        self.configure()
        project = git_init(self.base / 'gamma')
        cred = self.credential('gamma')
        out = self.ok('install', '--project', str(project), '--capture-credential', str(cred), '--apply')
        self.assertNotIn('archive', out)
        removed = self.ok('remove', '--project', str(project), '--apply')
        self.assertNotIn('archive', removed)
        self.assertIn('not managed by the kit', ' '.join(removed['kept']))
        self.assertTrue(cred.exists())

    def test_archive_config_holds_paths_only_and_reruns_noop(self):
        out = self.configure()
        cfg = self.kit / k.STATE / A.CONFIG
        self.assertEqual(0o600, cfg.stat().st_mode & 0o777)
        self.assertNotIn(self.operator_secret, cfg.read_text())
        self.assertEqual(str(self.token), json.loads(cfg.read_text())['operator_secret_file'])
        self.assertEqual('NOOP', self.configure()['status'])
        self.logs.chmod(0o755)
        self.assertIn('log dir', self.blocked('archive', '--endpoint', self.endpoint, '--operator-secret-file', str(self.token),
                                              '--capture-dir', str(self.capture_dir), '--search-dir', str(self.search_dir),
                                              '--search-routes', str(self.routes), '--worker', 'launchd',
                                              '--agents-dir', str(self.agents), '--log-dir', str(self.logs),
                                              '--python', sys.executable)['reason'])
        wrong = self.base / 'search-routes.json'
        self.logs.chmod(0o700)
        self.assertIn('next to the installed search client', self.blocked(
            'archive', '--operator-secret-file', str(self.token), '--capture-dir', str(self.capture_dir),
            '--search-dir', str(self.search_dir), '--search-routes', str(wrong), '--worker', 'none')['reason'])



class Consent(unittest.TestCase):
    """Install turns on capture consent for every provider the kit wires (Claude Code and Codex hooks)."""
    def server(self, codes):
        srv = object.__new__(A.Server)
        sent = []
        def operator(path, body):
            sent.append((path, body)); return codes.pop(0), {}
        srv.operator = operator
        return srv, sent

    def test_only_exact_missing_grant_is_absent(self):
        server, _ = self.server([])
        missing = {'error': 'registry: no such grant'}
        with patch.object(server, 'operator', return_value=(400, missing)):
            self.assertFalse(server.revoke('p', may_be_absent=True))
        for reply in [(403, missing), (400, {'error': 'unexpected: no such grant'}), (500, {'error': 'internal'})]:
            with self.subTest(reply=reply), patch.object(server, 'operator', return_value=reply):
                with self.assertRaises(A.Blocked):
                    server.revoke('p', may_be_absent=True)

    def test_consent_covers_claude_and_codex(self):
        srv, sent = self.server([200, 200])
        srv.consent('p1')
        self.assertEqual([('/v1/consent', {'Project': 'p1', 'Provider': p, 'Capability': 'capture', 'Enabled': True})
                          for p in ('claude-code', 'codex-hook-v2')], sent)

    def test_a_refused_provider_stops_install(self):
        srv, _ = self.server([200, 403])
        with self.assertRaisesRegex(A.Blocked, 'codex-hook-v2 capture consent failed'):
            srv.consent('p1')

    def test_provider_name_matches_the_server(self):
        go = (storage_package() / SERVER / 'internal/capture/codex_event.go').read_text()
        self.assertIn('CodexSnapshotProvider = "codex-hook-v2"', go)




class SearchGuide(T.Base):
    capture = False

    @patch.object(A, 'Server')
    def test_previous_guide_is_refreshable(self, server):
        base = self.cf.private
        for name in ('capture', 'search'):
            (base / name).mkdir(mode=0o700)
        token = base / 'operator.json'
        k.atomic(token, b'{}')
        self.ok('archive', '--endpoint', A.ENDPOINT, '--operator-secret-file', str(token),
                '--capture-dir', str(base / 'capture'), '--search-dir', str(base / 'search'),
                '--search-routes', str(self.kit / A.SEARCH_CLIENT.replace('archive_search.py', 'search-routes.json')),
                '--worker', 'none', '--apply')
        server.return_value.endpoint = A.ENDPOINT
        server.return_value.grant.return_value = 1
        server.return_value.mint.return_value = 'minted'
        project = git_init(self.cf.base / 'alpha')
        args = ('install', '--project', str(project), '--no-capture')
        plan = self.ok(*args)
        guide = self.kit / k.STATE / 'search-contracts' / f"{plan['project']['id']}.md"
        self.assertIn({'file': str(guide), 'action': 'create archive search guide'}, plan['archive_changes'])
        entry = self.ok(*args, '--apply')['project']
        guide = self.kit / k.STATE / 'search-contracts' / f"{entry['id']}.md"
        previous = (
            "# Conversation-archive search (read-only)\n\n"
            "Search this project's captured conversations with the installed search client:\n\n"
            f"    python3 -I {self.kit / A.SEARCH_CLIENT} alpha '<terms>'\n\n"
            "Add `--cursor <next_cursor>` to continue the same query. The alias `alpha` selects a "
            "search-only grant; the client reads its own route and credential files. Never pass, print or "
            "substitute any secret, and never use the operator or capture credential for search. Zero hits "
            "prove nothing about completeness. Generated by `kit.py project install`.\n")
        guide.write_text(previous)
        self.assertTrue(self.ok(*args)['status'].startswith('PLANNED'))
        row = P.check_projects(self.kit)[0]
        self.assertEqual('NEEDS_REPAIR', row['status'])
        self.assertEqual(['refresh archive search guide'], [c['action'] for c in row['changes']], row)
        self.assertEqual(previous, guide.read_text())
        self.assertEqual('APPLIED', self.ok(*args, '--apply')['status'])
        updated = guide.read_text()
        self.assertIn(
            "For the newest captures, add `--recent --max-hits 10`. This skips rows without a capture time. "
            f"Run an ordinary search before reporting no matches. See `{self.kit / 'rules/archive-search.md'}`.\n\n"
            "Add `--cursor <next_cursor>` to continue the same query. Repeat `--recent` when resuming a recent search. "
            "The alias `alpha` selects a search-only grant;", updated)
        self.assertEqual('NOOP', self.ok(*args)['status'])
        self.assertEqual('OK', P.check_projects(self.kit)[0]['status'])
        server.return_value.grant.assert_called_once()


class WorkerBatch(T.Base):
    """The batch uses only a synthetic launchctl, including live invocation evidence."""
    capture = False

    def setUp(self):
        super().setUp()
        self.W = load('worker_batch_fixture', ROOT / 'tools/worker_repair.py')
        self.W.P = P
        self.W.k = k
        self.W.A = A
        base = self.cf.private
        dirs = {name: base / name for name in ('capture', 'search', 'agents', 'logs')}
        for directory in dirs.values():
            directory.mkdir(mode=0o700)
        token = base / 'operator.json'
        k.atomic(token, b'{}')
        self.cfg = {'schema': 1, 'endpoint': A.ENDPOINT, 'operator_secret_file': str(token),
                    'capture_dir': str(dirs['capture']), 'search_dir': str(dirs['search']),
                    'search_routes': str(self.kit / A.SEARCH_CLIENT.replace('archive_search.py', 'search-routes.json')),
                    'worker': {'kind': 'launchd', 'agents_dir': str(dirs['agents']), 'log_dir': str(dirs['logs']),
                               'python': str(Path(sys.executable).resolve())}}
        self.config = self.kit / k.STATE / A.CONFIG
        k.atomic(self.config, k.encode(self.cfg))
        self.new = base / 'python-link'
        self.new.symlink_to(Path(sys.executable).resolve())
        trust_link(self.new)
        self.progress = base / 'worker-progress.json'
        doc = P.empty()
        self.jobs, self.loaded, self.disabled, self.calls = {}, {}, set(), []
        for i in range(3):
            name = 'fixture-' + str(i)
            ident = '11111111-1111-4111-8111-11111111111' + str(i)
            root = git_init(self.cf.base / name)
            files, label = A.plan_files(self.cfg, self.kit, ident, name, True)
            rec = A.new_record(ident, name, files, label, True)
            route = {'source_instance': name, 'credential_file': files['capture_credential'],
                     'queue_dir': str(base / (name + '-queue')), 'status_file': str(base / (name + '-status'))}
            doc['projects'].append({'id': ident, 'name': name, 'root': str(root), 'group': None,
                                    'capabilities': {'capture': {'enabled': True, 'channel': 'global'}}, 'archive': rec})
            doc['routes'][ident] = route
            path = Path(files['plist'])
            k.atomic(path, A.plist_bytes(self.cfg, self.kit, ident, route, rec, name))
            self.jobs[label] = path
            self.loaded[label] = plistlib.loads(path.read_bytes())
        k.atomic(self.list_path, P.encode(doc))
        self.labels = sorted(self.jobs)
        self.before = self.snapshot(self.config, *self.jobs.values())

    def query(self, *args):
        self.calls.append(args)
        action = args[0]
        label = args[-1].split('/')[-1]
        def result(code=0, stdout='', stderr=''):
            return subprocess.CompletedProcess(args, code, stdout, stderr)
        if action == 'print-disabled':
            return result(stdout='disabled services = {\n' + ''.join(f' "{l}" => disabled\n' for l in self.disabled) + '}\n')
        if action == 'print':
            if label not in self.loaded:
                return result(113, stderr=f'Could not find service "{label}" in domain for user gui: fixture')
            render = self.loaded[label]
            argv = render['ProgramArguments']
            return result(stdout=f'{args[1]} = {{\n path = {self.jobs[label]}\n program = {argv[0]}\n arguments = {{\n'
                          + '\n'.join('  ' + arg for arg in argv) + '\n }\n environment = {\n'
                          + '\n'.join(f'  {key} => {value}' for key, value in render['EnvironmentVariables'].items())
                          + '\n }\n}\n')
        if action == 'bootout':
            del self.loaded[label]
        elif action == 'bootstrap':
            path = Path(args[-1])
            self.loaded[path.stem] = plistlib.loads(path.read_bytes())
        else:
            self.fail('unexpected launchctl action')
        return result()

    def test_remove_after_restore(self):
        entry = P.load(self.kit)['projects'][0]
        args = ('remove', '--id', entry['id'], '--apply')
        missing = {'error': 'registry: no such grant'}
        with patch.object(A.Server, 'health'), patch.object(A, 'bootout', return_value=True), patch.object(A.Server, 'operator') as op:
            op.return_value = 403, missing
            self.assertIn('HTTP 403', self.blocked(*args)['reason'])
            op.return_value = 400, missing
            result = self.ok(*args)['archive']
        self.assertEqual([], result['revoke'])
        self.assertEqual(sorted(entry['archive']['principals'].values()), result['already_absent'])
        self.assertNotIn(entry, P.load(self.kit)['projects'])

    def prepare(self):
        return self.W.prepare(self.kit, self.progress, str(self.new), self.query)

    def finish(self, undo=False):
        return self.W.run(self.kit, self.progress, undo, self.query)

    def assert_unchanged(self):
        self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))
        self.assertFalse(any(call[0] in ('bootout', 'bootstrap') for call in self.calls))

    def test_unloaded_worker_has_start_action(self):
        entry = P.load(self.kit)['projects'][0]
        with patch.object(A, 'Server'), patch.object(A, 'probe', return_value=[]), \
                patch.object(P, 'connect', return_value={'actions': []}), \
                patch.object(A, 'worker_loaded', return_value=False):
            plan = self.ok('install', '--project', entry['root'])
        self.assertIn({'action': 'start archive worker'}, plan['archive_changes'])

    @native_trust
    def test_existing_worker_start_with_unchanged_plist_refuses_drift(self):
        python = self.cfg['worker']['python']
        pin = {**k.interpreter_identity(python), 'sha256': '0' * 64, 'approved_at': 'fixture'}
        k.atomic(self.kit / k.STATE / 'host.json', k.encode({'schema': 1, 'python': pin}))
        entry = P.load(self.kit)['projects'][0]
        before = self.snapshot(self.list_path, *self.jobs.values())
        with patch.object(A, 'Server'), patch.object(A, 'probe', return_value=[]), \
                patch.object(P, 'connect', return_value={'actions': []}), \
                patch.object(A, 'worker_loaded', return_value=False), patch.object(A, 'bootstrap') as launch:
            out = self.blocked('install', '--project', entry['root'], '--apply')
        self.assertIn('interpreter changed', out['reason'])
        launch.assert_not_called()
        self.assertEqual(before, self.snapshot(self.list_path, *self.jobs.values()))

    def pin_python(self, python, sha=None):
        identity = k.interpreter_identity(python)
        k.atomic(self.kit / k.STATE / 'host.json', k.encode({'schema': 1, 'python': {
            **identity, 'sha256': sha or identity['sha256'], 'approved_at': 'fixture'}}))

    @native_trust
    def test_loaded_worker_missing_plist_requires_config_interpreter_approval(self):
        self.pin_python(str(self.new))
        entry = P.load(self.kit)['projects'][0]
        plist = Path(entry['archive']['files']['plist'])
        plist.unlink()
        before = self.snapshot(self.list_path, self.config, *self.jobs.values())
        with patch.object(A, 'Server'), patch.object(A, 'probe', return_value=[]), \
                patch.object(P, 'connect', return_value={'actions': []}), \
                patch.object(A, 'worker_loaded', return_value=True), patch.object(A, 'bootstrap') as launch:
            out = self.blocked('install', '--project', entry['root'], '--apply')
        self.assertIn('interpreter differs', out['reason'])
        self.assertFalse(plist.exists())
        launch.assert_not_called()
        self.assertEqual(before, self.snapshot(self.list_path, self.config, *self.jobs.values()))

    @native_trust
    def test_existing_worker_start_rechecks_pin_after_commit(self):
        python = self.cfg['worker']['python']
        self.pin_python(python)
        entry = P.load(self.kit)['projects'][0]
        commit = P.commit
        def drifting(*a, **kw):
            result = commit(*a, **kw); self.pin_python(python, '0' * 64); return result
        with patch.object(A, 'Server'), patch.object(A, 'probe', return_value=[]), \
                patch.object(P, 'connect', return_value={'actions': []}), patch.object(P, 'commit', side_effect=drifting), \
                patch.object(A, 'worker_loaded', return_value=False), patch.object(A, 'bootstrap') as launch:
            out = self.blocked('install', '--project', entry['root'], '--apply')
        self.assertIn('interpreter changed', out['reason'])
        launch.assert_not_called()

    @native_trust
    def test_worker_finish_rechecks_pin_before_each_bootstrap(self):
        self.pin_python(str(self.new))
        self.prepare()
        def query(*args):
            result = self.query(*args)
            if args[0] == 'bootout':
                self.pin_python(str(self.new), '0' * 64)  # Drift after the up-front approval.
            return result
        with self.assertRaisesRegex(ValueError, 'interpreter changed'):
            self.W.run(self.kit, self.progress, query=query)
        self.assertFalse(any(call[0] == 'bootstrap' for call in self.calls))

    @native_trust
    def test_worker_repair_requires_pin_match_before_writes_or_launch(self):
        pin = {**k.interpreter_identity(str(self.new)), 'approved_at': 'fixture'}
        path = self.kit / k.STATE / 'host.json'
        k.atomic(path, k.encode({'schema': 1, 'python': pin}))
        args = argparse.Namespace(**{key: self.cfg[key] for key in
            ('endpoint', 'operator_secret_file', 'capture_dir', 'search_dir', 'search_routes')},
            worker='launchd', agents_dir=self.cfg['worker']['agents_dir'],
            log_dir=self.cfg['worker']['log_dir'], python=None)
        self.assertEqual(str(self.new), A.build_config(self.kit, args)['worker']['python'])
        args.python = self.cfg['worker']['python']
        with self.assertRaisesRegex(ValueError, 'differs'): A.build_config(self.kit, args)
        self.prepare()
        pin['sha256'] = '0' * 64
        k.atomic(path, k.encode({'schema': 1, 'python': pin}))
        with self.assertRaisesRegex(ValueError, 'interpreter changed'): self.finish()
        self.assert_unchanged()

    @native_trust
    def test_interrupted_undo_under_new_pin_restores_files_and_defers_restart(self):
        host = self.kit / k.STATE / 'host.json'
        def approve(python):
            k.atomic(host, k.encode({'schema': 1, 'python': {**k.interpreter_identity(python), 'approved_at': 'fixture'}}))
        approve(str(self.new))
        self.prepare()
        def query(*args):
            result = self.query(*args)
            if args[0] == 'bootout':
                raise T.Killed()
            return result
        with self.assertRaises(T.Killed):
            self.W.run(self.kit, self.progress, query=query)
        self.assertNotIn(self.labels[0], self.loaded)
        self.calls.clear()
        with self.assertRaisesRegex(ValueError, r'restored; 1 worker restart\(s\) need the old interpreter approved'):
            self.finish(undo=True)
        self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))
        self.assertFalse(any(call[0] == 'bootstrap' for call in self.calls))
        self.assertNotIn(self.labels[0], self.loaded)
        self.assertEqual('reverse', json.loads(self.progress.read_bytes())['phase'])
        with self.assertRaisesRegex(ValueError, 'undoing or already undone'):
            self.finish()
        approve(self.cfg['worker']['python'])
        self.finish(undo=True)
        self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))
        self.assertEqual(set(self.labels), set(self.loaded))
        self.assertEqual('undone', json.loads(self.progress.read_bytes())['phase'])

    @native_trust
    def test_completed_absent_worker_undo_requires_old_approval(self):
        self.loaded.clear()
        self.pin_python(str(self.new))
        self.prepare()
        self.finish()
        self.assertEqual('done', json.loads(self.progress.read_bytes())['phase'])
        paths = (self.progress, self.config, *self.jobs.values())
        before_undo = self.snapshot(*paths)
        with self.assertRaisesRegex(ValueError, 'interpreter differs'):
            self.finish(undo=True)
        self.assertEqual(before_undo, self.snapshot(*paths))
        self.assertFalse(self.loaded)
        self.pin_python(self.cfg['worker']['python'])
        self.finish(undo=True)
        self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))
        self.assertEqual('undone', json.loads(self.progress.read_bytes())['phase'])
        self.assertFalse(self.loaded)
        self.assertFalse(any(call[0] in ('bootout', 'bootstrap') for call in self.calls))

    def test_worker_progress_is_private_and_excludes_unrelated_environment(self):
        for render in self.loaded.values():
            render['EnvironmentVariables']['UNRELATED'] = 'fixture-environment-sentinel'
        self.prepare()
        self.finish()
        self.assertEqual(0o600, self.progress.stat().st_mode & 0o777)
        self.assertNotIn(b'fixture-environment-sentinel', self.progress.read_bytes())

    def test_worker_pending_operations_block_every_action(self):
        for marker in (*P.BUSY, P.MARKER, 'move-interrupted.json'):
            with self.subTest(marker=marker):
                path = self.kit / k.STATE / marker
                k.atomic(path, b'{}')
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertFalse(self.progress.exists())
                path.unlink()
                self.prepare()
                k.atomic(path, b'{}')
                before = self.progress.read_bytes()
                for undo in (False, True):
                    with self.assertRaises(ValueError):
                        self.finish(undo=undo)
                    self.assertEqual(before, self.progress.read_bytes())
                    self.assert_unchanged()
                path.unlink()
                self.progress.unlink()

    def test_worker_valid_pending_group_blocks_every_action(self):
        marker = self.kit / k.STATE / P.MARKER
        operations = set()
        for action, repair in (('prepare', self.prepare), ('finish', self.finish),
                               ('undo', lambda: self.finish(undo=True))):
            original_list = self.list_path.read_bytes()
            with patch.object(P, 'FAULT', ('before-clear', T.Killed())):
                with self.assertRaises(T.Killed):
                    self.ok('group', '--project', str(self.cf.base / 'fixture-0'),
                            '--group', 'pending', '--apply')
            pending = P.private_json(marker)['op']
            self.assertNotIn(pending, operations)
            operations.add(pending)
            receipt = self.kit / k.STATE / P.BACKUPS / pending / 'op.json'
            self.assertEqual('group', P.private_json(receipt)['command'])
            self.assertNotEqual(original_list, self.list_path.read_bytes())
            before = self.cf.snapshot()
            loaded, disabled = plistlib.dumps(self.loaded), self.disabled.copy()
            self.calls.clear()
            with self.assertRaisesRegex(ValueError, 'unfinished project operation', msg=action):
                repair()
            self.assertEqual(before, self.cf.snapshot())
            self.assertEqual({'op': pending}, P.private_json(marker))
            self.assertEqual(loaded, plistlib.dumps(self.loaded))
            self.assertEqual(disabled, self.disabled)
            self.assertEqual([], self.calls)

            # Recover the ordinary group before advancing the fixture phase.
            with k.lock(self.kit):
                self.assertEqual(pending, P.restore(self.kit))
            self.assertEqual(original_list, self.list_path.read_bytes())
            repair()

    def test_worker_cli_requires_active_count_and_exclusive_window(self):
        def fake_run(command, **kwargs):
            self.assertEqual(A.LAUNCHCTL, command[0])
            return self.query(*command[1:])

        def cli(action, *flags, expected):
            output = io.StringIO()
            with patch.object(self.W.subprocess, 'run', side_effect=fake_run), redirect_stdout(output):
                code = self.W.main([action, '--root', str(self.kit), '--progress', str(self.progress), *flags])
            result = json.loads(output.getvalue())
            self.assertEqual(1 if expected == 'BLOCKED' else 0, code, result)
            self.assertEqual(expected, result['status'], result)

        def blocked(action, *flags, queries=()):
            before = self.cf.snapshot()
            loaded, disabled = plistlib.dumps(self.loaded), self.disabled.copy()
            self.calls.clear()
            cli(action, *flags, expected='BLOCKED')
            self.assertEqual(before, self.cf.snapshot())
            self.assertEqual(loaded, plistlib.dumps(self.loaded))
            self.assertEqual(disabled, self.disabled)
            self.assertEqual(list(queries), self.calls)

        original_loaded = plistlib.dumps(self.loaded)
        missing = self.labels[-1]
        unloaded = self.loaded.pop(missing)
        self.assertEqual(2, len(self.loaded))
        flags = ('--python', str(self.new), '--require-active', '3')
        queries = [query for label in self.labels for query in
                   (('print-disabled', A.domain()), ('print', A.domain() + '/' + label))]
        blocked('prepare', *flags, queries=queries)
        self.assertFalse(self.progress.exists())

        self.loaded[missing] = unloaded
        cli('prepare', *flags, expected='PREPARED')
        self.assertEqual('prepared', P.private_json(self.progress)['phase'])
        blocked('finish')
        cli('finish', '--exclusive-window', expected='APPLIED')
        self.assertEqual('done', P.private_json(self.progress)['phase'])
        self.assertEqual(str(self.new), P.private_json(self.config)['worker']['python'])
        for label in self.labels:
            self.assertEqual(str(self.new), self.loaded[label]['ProgramArguments'][0])
            self.assertEqual(self.loaded[label], plistlib.loads(self.jobs[label].read_bytes()))
        blocked('undo')
        cli('undo', '--exclusive-window', expected='APPLIED')
        self.assertEqual('undone', P.private_json(self.progress)['phase'])
        self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))
        self.assertEqual(original_loaded, plistlib.dumps(self.loaded))
        self.assertFalse(self.disabled)

    def test_worker_literal_invocation_before_stop(self):
        label = self.labels[0]
        argv = self.loaded[label]['ProgramArguments']
        env = self.loaded[label]['EnvironmentVariables']
        argv.append('')
        with self.assertRaises(ValueError):
            self.prepare()
        argv.pop()
        env['AF_CAPTURE_QUEUE_DIR'] += ' '
        with self.assertRaises(ValueError):
            self.prepare()
        env['AF_CAPTURE_QUEUE_DIR'] = env['AF_CAPTURE_QUEUE_DIR'].rstrip(' ')
        self.prepare()
        argv[-1] += ' '
        with self.assertRaises(ValueError):
            self.finish()
        self.assert_unchanged()

    def check_worker_print_mismatch(self, fault, reason):
        label = self.labels[-1]
        target = A.domain() + '/' + label
        argv = self.loaded[label]['ProgramArguments']
        env = self.loaded[label]['EnvironmentVariables']
        def query(*args):
            out = self.query(*args)
            if args == ('print', target):
                if fault == 'label':
                    out.stdout = out.stdout.replace(target + ' = {', target + '-different = {', 1)
                elif fault == 'program':
                    out.stdout = out.stdout.replace(f'program = {argv[0]}\n', 'program = /different/python\n', 1)
                elif fault == 'argv0':
                    out.stdout = out.stdout.replace(f'  {argv[0]}\n', '  /different/python\n', 1)
                elif fault == 'new-invocation':
                    out.stdout = out.stdout.replace(f'program = {argv[0]}\n', f'program = {self.new}\n', 1)
                    out.stdout = out.stdout.replace(f'  {argv[0]}\n', f'  {self.new}\n', 1)
                else:
                    out.stdout = out.stdout.replace(f'  {fault} => {env[fault]}\n',
                                                      f'  {fault} => {env[fault]}-edited\n', 1)
            return out
        before = self.cf.snapshot()
        loaded = {key: plistlib.dumps(value) for key, value in self.loaded.items()}
        with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            with self.assertRaisesRegex(ValueError, reason):
                self.W.prepare(self.kit, self.progress, str(self.new), query)
            atomic.assert_not_called()
            write.assert_not_called()
        self.assertFalse(self.progress.exists())
        self.assert_unchanged()
        self.assertEqual(before, self.cf.snapshot())
        self.assertEqual(loaded, {key: plistlib.dumps(value) for key, value in self.loaded.items()})
        self.assertEqual([('print', A.domain() + '/' + key) for key in self.labels],
                         [call for call in self.calls if call[0] == 'print'])

    def test_worker_rejects_label_alone(self):
        self.check_worker_print_mismatch('label', 'worker label does not match')

    def test_worker_rejects_program_alone(self):
        self.check_worker_print_mismatch('program', 'worker invocation differs')

    def test_worker_rejects_argv0_alone(self):
        self.check_worker_print_mismatch('argv0', 'worker invocation differs')

    def test_worker_rejects_source_route_alone(self):
        self.check_worker_print_mismatch('AF_CAPTURE_SOURCE', 'worker route differs')

    def test_worker_rejects_credential_route_alone(self):
        self.check_worker_print_mismatch('AF_CAPTURE_AGENT_CREDENTIAL_FILE', 'worker route differs')

    def test_worker_rejects_endpoint_route_alone(self):
        self.check_worker_print_mismatch('AF_CAPTURE_ENDPOINT', 'worker route differs')

    def test_worker_rejects_new_invocation_over_old_plist(self):
        self.check_worker_print_mismatch('new-invocation', 'live worker differs from old render')

    def test_worker_pre_stop_rechecks(self):
        self.prepare()
        label = self.labels[0]
        path = self.jobs[label]
        for fault in ('argv', 'source', 'enabled'):
            with self.subTest(fault=fault):
                def query(*args):
                    changed = path.read_bytes() != self.before[str(path)]
                    out = self.query(*args)
                    if changed and args[0] == 'print' and args[1].endswith('/' + label):
                        if fault == 'argv':
                            out.stdout = out.stdout.replace('arguments = {\n', 'arguments = {\n  unexpected\n')
                        elif fault == 'source':
                            out.stdout = out.stdout.replace(f'path = {path}', 'path = /different.plist')
                    if changed and fault == 'enabled' and args[0] == 'print-disabled':
                        out.stdout = f'disabled services = {{\n "{label}" => disabled\n}}\n'
                    return out
                with self.assertRaises(ValueError):
                    self.W.run(self.kit, self.progress, query=query)
                self.assertFalse(any(c[0] in ('bootout', 'bootstrap') for c in self.calls))
                k.atomic(path, self.before[str(path)])

    def test_worker_rechecks_stop_need_after_saving_intent(self):
        self.prepare()
        label = self.labels[0]
        path = self.jobs[label]
        def query(*args):
            if args[0] == 'print' and args[1].endswith('/' + label):
                job = P.private_json(self.progress)['jobs'][0]
                if job['stopping']:
                    self.loaded[label] = plistlib.loads(path.read_bytes())
            return self.query(*args)
        self.W.run(self.kit, self.progress, query=query)
        self.assertNotIn(('bootout', A.domain() + '/' + label), self.calls)
        self.assertTrue(all(v['ProgramArguments'][0] == str(self.new) for v in self.loaded.values()))

    def test_worker_bootstrap_requires_confirmed_absence(self):
        self.prepare()
        label = self.labels[0]
        path = self.jobs[label]
        def query(*args):
            if args[0] == 'print' and args[1].endswith('/' + label):
                job = P.private_json(self.progress)['jobs'][0]
                if job['stopping'] and job['live_state'] is None:
                    self.loaded[label] = plistlib.loads(path.read_bytes())
            return self.query(*args)
        with self.assertRaisesRegex(ValueError, 'changed before bootstrap'):
            self.W.run(self.kit, self.progress, query=query)
        self.assertFalse(any(c[0] == 'bootstrap' for c in self.calls))

    def delayed_stop(self, undo, interrupted=False):
        self.prepare()
        label = self.labels[0]
        pending = False

        def query(*args):
            nonlocal pending
            if args[0] == 'bootout' and args[1].endswith('/' + label):
                self.calls.append(args)
                pending = True
                if interrupted:
                    raise T.Killed()
                return subprocess.CompletedProcess(args, 0, '', '')
            return self.query(*args)

        with self.assertRaises(T.Killed if interrupted else ValueError):
            self.W.run(self.kit, self.progress, query=query, wait_seconds=0)
        self.assertTrue(pending)
        self.assertIn(label, self.loaded)
        self.assertTrue(P.private_json(self.progress)['jobs'][0]['stopping'])
        # The asynchronous stop completes only after resume begins.
        prints = 0
        def resume(*args):
            nonlocal prints
            if args[0] == 'print' and args[1].endswith('/' + label):
                prints += 1
                if prints == 4:
                    self.loaded.pop(label)
            return self.query(*args)
        self.W.run(self.kit, self.progress, undo=undo, query=resume, wait_seconds=0)
        self.assertEqual(set(self.labels), set(self.loaded))
        wanted = self.cfg['worker']['python'] if undo else str(self.new)
        self.assertTrue(all(job['ProgramArguments'][0] == wanted for job in self.loaded.values()))
        self.assertFalse(any(job['stopping'] for job in P.private_json(self.progress)['jobs']))

    def test_worker_delayed_stop_resumes_forward(self):
        self.delayed_stop(False)

    def test_worker_delayed_stop_resumes_undo(self):
        self.delayed_stop(True)

    def test_worker_interrupted_stop_resumes_forward(self):
        self.delayed_stop(False, interrupted=True)

    def test_worker_interrupted_stop_resumes_undo(self):
        self.delayed_stop(True, interrupted=True)

    def wrong_bootstrap_file(self, undo):
        self.prepare()
        if undo:
            self.finish()
        label = self.labels[0]
        path = self.jobs[label]
        opposite = path.read_bytes()
        self.calls.clear()
        def query(*args):
            result = self.query(*args)
            if args[0] == 'bootout':
                k.atomic(path, opposite)
            return result
        with self.assertRaises(ValueError):
            self.W.run(self.kit, self.progress, undo=undo, query=query)
        self.assertFalse(any(c[0] == 'bootstrap' for c in self.calls))
        self.assertEqual(opposite, path.read_bytes())

    def test_worker_forward_bootstrap_requires_desired_file(self):
        self.wrong_bootstrap_file(False)

    def test_worker_undo_bootstrap_requires_desired_file(self):
        self.wrong_bootstrap_file(True)

    def test_worker_bootstrap_rechecks_interpreter(self):
        self.prepare()
        def query(*args):
            result = self.query(*args)
            if args[0] == 'bootout':
                self.new.unlink()
            return result
        with self.assertRaises(ValueError):
            self.W.run(self.kit, self.progress, query=query)
        self.assertFalse(any(c[0] == 'bootstrap' for c in self.calls))

    def test_worker_undo_refuses_changed_old_interpreter(self):
        self.prepare()
        self.finish()
        self.calls.clear()
        paths = (self.config, self.progress, *self.jobs.values())
        before = self.snapshot(*paths)
        signature = A.trust.interpreter_signature

        def changed(path):
            identity = signature(path)
            if path == self.cfg['worker']['python']:
                identity['sha256'] = 'changed'
            return identity

        with patch.object(A.trust, 'interpreter_signature', changed):
            with self.assertRaisesRegex(ValueError, 'interpreter identity changed'):
                self.finish(undo=True)
        self.assertEqual(before, self.snapshot(*paths))
        self.assertEqual([], self.calls)

    def test_worker_undo_bootstrap_rechecks_old_interpreter(self):
        self.prepare()
        self.finish()
        self.calls.clear()
        label = self.labels[0]
        paths = (self.config, *self.jobs.values())
        before = self.snapshot(*paths)
        signature = A.trust.interpreter_signature
        drifted = False

        def query(*args):
            nonlocal drifted
            result = self.query(*args)
            if args[0] == 'print' and args[1].endswith('/' + label):
                job = P.private_json(self.progress)['jobs'][0]
                if job['stopping'] and job['live_state'] is None:
                    drifted = True
            return result

        def changed(path):
            identity = signature(path)
            if drifted and path == self.cfg['worker']['python']:
                identity['sha256'] = 'changed'
            return identity

        with patch.object(A.trust, 'interpreter_signature', changed):
            with self.assertRaisesRegex(ValueError, 'interpreter identity changed'):
                self.W.run(self.kit, self.progress, undo=True, query=query)
        self.assertTrue(drifted)
        self.assertEqual([('bootout', A.domain() + '/' + label)],
                         [c for c in self.calls if c[0] in ('bootout', 'bootstrap')])
        self.assertEqual({**before, str(self.jobs[label]): self.before[str(self.jobs[label])]}, self.snapshot(*paths))
        self.assertNotIn(label, self.loaded)

    def test_worker_reload_rejects_literal_route_and_empty_argument(self):
        self.prepare()
        label = self.labels[0]
        def query(*args):
            result = self.query(*args)
            if args[0] == 'bootstrap':
                self.loaded[label]['EnvironmentVariables']['AF_CAPTURE_QUEUE_DIR'] += ' '
            return result
        with self.assertRaises(ValueError):
            self.W.run(self.kit, self.progress, query=query)
        self.loaded[label]['EnvironmentVariables']['AF_CAPTURE_QUEUE_DIR'] = self.loaded[label]['EnvironmentVariables']['AF_CAPTURE_QUEUE_DIR'].rstrip(' ')
        self.loaded[label]['ProgramArguments'].append('')
        with self.assertRaises(ValueError):
            self.finish()
        self.assertTrue(P.private_json(self.progress)['jobs'][0]['stopping'])

    def test_worker_reload_rejects_argv0_alone(self):
        self.prepare()
        label = self.labels[-1]
        target = A.domain() + '/' + label
        bootstrapped = False

        def query(*args):
            nonlocal bootstrapped
            result = self.query(*args)
            if args[0] == 'bootstrap' and Path(args[-1]).stem == label:
                bootstrapped = True
            if bootstrapped and args == ('print', target):
                result.stdout = result.stdout.replace(f'  {self.new}\n', '  /different/python\n', 1)
            return result

        with self.assertRaisesRegex(ValueError, 'worker invocation differs'):
            self.W.run(self.kit, self.progress, query=query)
        self.assertTrue(bootstrapped)
        self.assertEqual('forward', P.private_json(self.progress)['phase'])
        self.assertTrue(P.private_json(self.progress)['jobs'][-1]['stopping'])

    def test_worker_config_changed_after_preflight(self):
        self.prepare()
        self.config.write_bytes(self.config.read_bytes() + b' ')
        before = self.snapshot(self.config, *self.jobs.values())
        with self.assertRaisesRegex(ValueError, 'foreign edit'):
            self.finish()
        self.assertEqual(before, self.snapshot(self.config, *self.jobs.values()))

    def test_worker_fresh_config_rejects_exact_destination_during_last_print(self):
        record = self.prepare()
        desired = record['config']['after']['raw'].encode()
        before = self.snapshot(self.progress, *self.jobs.values())
        self.calls.clear()

        def query(*args):
            result = self.query(*args)
            if args == ('print', A.domain() + '/' + self.labels[-1]):
                self.assertEqual('prepared', P.private_json(self.progress)['phase'])
                self.config.write_bytes(desired)
            return result

        with patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            with self.assertRaisesRegex(ValueError, 'changed after preflight'):
                self.W.run(self.kit, self.progress, query=query)
            write.assert_not_called()
        self.assertEqual(desired, self.config.read_bytes())
        self.assertEqual(before, self.snapshot(self.progress, *self.jobs.values()))
        self.assertFalse(any(call[0] in ('bootout', 'bootstrap') for call in self.calls))

    def check_worker_fresh_plist_rejects_exact_destination(self, undo):
        record = self.prepare()
        if undo:
            self.finish()
        label = self.labels[0]
        path = self.jobs[label]
        side = 'before' if undo else 'after'
        desired = record['jobs'][0][side]['raw'].encode()
        phase = 'reverse' if undo else 'forward'
        before = self.snapshot(*[self.jobs[key] for key in self.labels[1:]])
        self.calls.clear()

        def query(*args):
            result = self.query(*args)
            if args == ('print', A.domain() + '/' + label) and P.private_json(self.progress)['phase'] == phase:
                path.write_bytes(desired)
            return result

        with self.assertRaisesRegex(ValueError, 'changed after preflight'):
            self.W.run(self.kit, self.progress, undo=undo, query=query)
        self.assertEqual(desired, path.read_bytes())
        self.assertEqual(before, self.snapshot(*[self.jobs[key] for key in self.labels[1:]]))
        self.assertFalse(any(call[0] in ('bootout', 'bootstrap') for call in self.calls))

    def test_worker_fresh_forward_plist_rejects_exact_destination(self):
        self.check_worker_fresh_plist_rejects_exact_destination(undo=False)

    def test_worker_fresh_undo_plist_rejects_exact_destination(self):
        self.check_worker_fresh_plist_rejects_exact_destination(undo=True)

    def test_worker_fresh_undo_config_rejects_exact_destination(self):
        record = self.prepare()
        self.finish()
        desired = record['config']['before']['raw'].encode()

        def query(*args):
            result = self.query(*args)
            if args[0] == 'bootstrap' and Path(args[-1]).stem == self.labels[-1]:
                self.config.write_bytes(desired)
            return result

        with self.assertRaisesRegex(ValueError, 'changed after preflight'):
            self.W.run(self.kit, self.progress, undo=True, query=query)
        self.assertEqual(desired, self.config.read_bytes())
        self.assertEqual('reverse', P.private_json(self.progress)['phase'])

    def test_worker_oversized_progress_refused_before_publication(self):
        raw = self.config.read_bytes()
        self.config.write_bytes(raw + b' ' * (k.MAX - len(raw)))
        before = self.cf.snapshot()
        with patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            with self.assertRaisesRegex(ValueError, 'oversized worker progress record'):
                self.prepare()
            write.assert_not_called()
        self.assertFalse(self.progress.exists())
        self.assertEqual(before, self.cf.snapshot())
        self.assertFalse(any(call[0] in ('bootout', 'bootstrap') for call in self.calls))

    def assert_final_bootstrap_refuses_drift(self, edit, reason, undo=False):
        self.prepare()
        if undo:
            self.finish()
        self.calls.clear()
        bootstrapped = []

        def query(*args):
            result = self.query(*args)
            if args[0] == 'bootstrap':
                bootstrapped.append(Path(args[-1]).stem)
                if bootstrapped[-1] == self.labels[-1]:
                    edit()
            return result

        with self.assertRaisesRegex(ValueError, reason):
            self.W.run(self.kit, self.progress, undo=undo, query=query)
        self.assertEqual(self.labels, bootstrapped)
        self.assertEqual('reverse' if undo else 'forward', P.private_json(self.progress)['phase'])

    def test_worker_final_bootstrap_refuses_config_drift(self):
        edited = []

        def edit():
            edited.append(self.config.read_bytes() + b' ')
            self.config.write_bytes(edited[0])

        self.assert_final_bootstrap_refuses_drift(edit, 'foreign edit')
        self.assertEqual(edited[0], self.config.read_bytes())

    def test_worker_final_bootstrap_refuses_first_plist_drift(self):
        path = self.jobs[self.labels[0]]
        edited = []

        def edit():
            edited.append(path.read_bytes() + b' ')
            path.write_bytes(edited[0])

        self.assert_final_bootstrap_refuses_drift(edit, 'foreign edit')
        self.assertEqual(edited[0], path.read_bytes())

    def test_worker_final_bootstrap_refuses_first_job_disappearance(self):
        label = self.labels[0]

        def edit():
            del self.loaded[label]

        self.assert_final_bootstrap_refuses_drift(edit, 'disappeared without a recorded stop')
        self.assertNotIn(label, self.loaded)

    def test_worker_undo_final_bootstrap_refuses_first_job_route_drift(self):
        label = self.labels[0]
        route = 'AF_CAPTURE_QUEUE_DIR'
        edited = []

        def edit():
            env = self.loaded[label]['EnvironmentVariables']
            edited.append(env[route] + '-edited')
            env[route] = edited[0]

        self.assert_final_bootstrap_refuses_drift(edit, 'route differs', undo=True)
        self.assertEqual(edited[0], self.loaded[label]['EnvironmentVariables'][route])

    def test_worker_refuses_corrupt_destination_config_mode(self):
        self.prepare()
        intact = self.progress.read_bytes()
        record = P.private_json(self.progress)
        record['config']['after']['signature']['mode'] = 0o644
        k.atomic(self.progress, k.encode(record))
        before = self.cf.snapshot()
        self.calls.clear()
        with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            with self.assertRaisesRegex(ValueError, 'corrupt repair record'):
                self.finish()
            atomic.assert_not_called()
            write.assert_not_called()
        self.assertEqual(before, self.cf.snapshot())
        self.assert_unchanged()
        k.atomic(self.progress, intact)
        self.finish()
        self.assertEqual('done', P.private_json(self.progress)['phase'])
        self.assertEqual(0o600, k.signature(self.config)['mode'])
        self.assertTrue(all(render['ProgramArguments'][0] == str(self.new)
                            for render in self.loaded.values()))
        self.finish(undo=True)
        self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))

    def test_worker_finish_refuses_contended_kit_lock(self):
        self.prepare()
        paths = (self.progress, self.config, *self.jobs.values())
        before = {path: k.signature(path) for path in paths}
        self.calls.clear()
        with k.lock(self.kit):
            with self.assertRaises(BlockingIOError):
                self.finish()
        self.assertEqual(before, {path: k.signature(path) for path in paths})
        self.assertEqual([], self.calls)
        self.assert_unchanged()

    def test_worker_config_publication_preserves_late_edit(self):
        self.prepare()
        config = P.private_json(self.progress)['config']
        before = {path: k.signature(path) for path in self.jobs.values()}
        late = self.config.read_bytes() + b' '
        real_write = k.guarded_write

        def edit_before_write(path, expected, desired, data):
            self.assertEqual(self.config, path)
            self.assertEqual(config['before']['signature'], expected)
            self.assertEqual(config['after']['signature'], desired)
            self.assertEqual(config['after']['raw'].encode(), data)
            self.config.write_bytes(late)
            return real_write(path, expected, desired, data)

        self.calls.clear()
        with patch.object(k, 'guarded_write', side_effect=edit_before_write) as write:
            with self.assertRaisesRegex(ValueError, 'concurrent edit'):
                self.finish()
            write.assert_called_once()
        self.assertEqual(late, self.config.read_bytes())
        self.assertEqual(before, {path: k.signature(path) for path in self.jobs.values()})
        self.assertFalse(any(call[0] in ('bootout', 'bootstrap') for call in self.calls))

    def test_worker_registered_queue_changed_after_preflight(self):
        self.prepare()
        doc = P.load(self.kit)
        ident = doc['projects'][-1]['id']
        doc['routes'][ident]['queue_dir'] = str(self.cf.private / 'different-queue')
        k.atomic(self.list_path, P.encode(doc))
        self.calls.clear()
        before = self.snapshot(self.list_path, self.progress)
        with self.assertRaisesRegex(ValueError, 'worker set or routes changed'):
            self.finish()
        self.assertEqual(before, self.snapshot(self.list_path, self.progress))
        self.assert_unchanged()
        self.assertEqual([], self.calls)

    def test_worker_mismatched_plist_blocks_before_any_change(self):
        path = self.jobs[self.labels[-1]]
        path.write_bytes(path.read_bytes() + b' ')
        self.before = self.snapshot(self.config, *self.jobs.values())
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.progress.exists())
        self.assert_unchanged()

    def test_worker_foreign_owner_on_last_plist_blocks_preflight(self):
        path = self.jobs[self.labels[-1]]
        real_stat = Path.stat

        def foreign_owner(item, *args, **kwargs):
            metadata = real_stat(item, *args, **kwargs)
            if item == path:
                fields = list(metadata)
                fields[4] = os.getuid() + 1  # st_uid
                return os.stat_result(fields)
            return metadata

        before = self.cf.snapshot()
        with patch.object(Path, 'stat', foreign_owner), \
                patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            with self.assertRaisesRegex(ValueError, 'repair file missing or not owned'):
                self.prepare()
            atomic.assert_not_called()
            write.assert_not_called()
        self.assertFalse(self.progress.exists())
        self.assertEqual(before, self.cf.snapshot())
        self.assert_unchanged()

    def test_worker_query_failure_not_absence(self):
        def query(*args):
            if args[0] == 'print':
                return subprocess.CompletedProcess(args, 1, '', 'query failed')
            return self.query(*args)
        with self.assertRaisesRegex(ValueError, 'query failed'):
            self.W.prepare(self.kit, self.progress, str(self.new), query)
        self.assert_unchanged()

    def test_worker_config_publication_cut_then_unrelated_apply_and_undo(self):
        self.prepare()
        def crash(name):
            raise T.Killed()
        with patch.object(self.W, 'FAULT', crash):
            with self.assertRaises(T.Killed):
                self.finish()
        new = self.config.read_bytes()
        self.assertNotEqual(self.before[str(self.config)], new)
        self.assertFalse((self.kit / k.STATE / P.MARKER).exists())
        # An unrelated project operation uses ordinary marker recovery.
        self.ok('group', '--project', str(self.cf.base / 'fixture-0'), '--group', 'example', '--apply')
        self.assertEqual(new, self.config.read_bytes())
        self.finish()
        self.assertEqual(new, self.config.read_bytes())
        for live in self.loaded.values():
            self.assertEqual(str(self.new), live['ProgramArguments'][0])
        self.finish(undo=True)
        self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))

    def test_worker_disabled_and_absent_get_file_only(self):
        self.disabled.add(self.labels[0])
        del self.loaded[self.labels[1]]
        self.prepare()
        self.finish()
        self.assertNotIn(self.labels[1], self.loaded)
        self.assertEqual(self.cfg['worker']['python'], self.loaded[self.labels[0]]['ProgramArguments'][0])
        for label in self.labels[:2]:
            self.assertEqual(str(self.new), plistlib.loads(self.jobs[label].read_bytes())['ProgramArguments'][0])
        self.assertEqual(2, len([c for c in self.calls if c[0] in ('bootout', 'bootstrap')]))
        self.finish(undo=True)
        self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))

    def test_worker_require_active_refuses_disabled_member(self):
        self.disabled.add(self.labels[-1])
        with self.assertRaisesRegex(ValueError, 'active worker set differs'):
            self.W.prepare(self.kit, self.progress, str(self.new), self.query, require_active=3)
        self.assertFalse(self.progress.exists())
        self.assert_unchanged()

    def test_worker_require_active_refuses_two_recorded_enabled_workers(self):
        doc = P.load(self.kit)
        removed = doc['projects'].pop()
        del doc['routes'][removed['id']]
        del self.loaded[removed['archive']['worker']]
        k.atomic(self.list_path, P.encode(doc))
        self.assertEqual(2, len(self.loaded))
        self.assertFalse(self.disabled)
        before = self.cf.snapshot()
        loaded = plistlib.dumps(self.loaded)
        with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            with self.assertRaisesRegex(ValueError, 'active worker set differs'):
                self.W.prepare(self.kit, self.progress, str(self.new), self.query, require_active=3)
            atomic.assert_not_called()
            write.assert_not_called()
        self.assertFalse(self.progress.exists())
        self.assertEqual(before, self.cf.snapshot())
        self.assertEqual(loaded, plistlib.dumps(self.loaded))
        self.assertFalse(self.disabled)
        self.assert_unchanged()

    def test_worker_failed_enabled_query_with_valid_stdout(self):
        def query(*args):
            result = self.query(*args)
            if args[0] == 'print-disabled' and sum(c[0] == 'print-disabled' for c in self.calls) == 3:
                return subprocess.CompletedProcess(args, 1, result.stdout, 'query failed')
            return result

        before = self.cf.snapshot()
        loaded = plistlib.dumps(self.loaded)
        with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            with self.assertRaisesRegex(ValueError, 'cannot determine worker enabled state'):
                self.W.prepare(self.kit, self.progress, str(self.new), query, require_active=3)
            atomic.assert_not_called()
            write.assert_not_called()
        self.assertEqual(3, sum(c[0] == 'print-disabled' for c in self.calls))
        self.assertFalse(self.progress.exists())
        self.assertEqual(before, self.cf.snapshot())
        self.assertEqual(loaded, plistlib.dumps(self.loaded))
        self.assertFalse(self.disabled)
        self.assert_unchanged()

    def test_worker_route_identity_mismatch_blocks_before_change(self):
        self.loaded[self.labels[-1]]['EnvironmentVariables']['AF_CAPTURE_PROJECT'] = 'foreign'
        with self.assertRaisesRegex(ValueError, 'route differs'):
            self.prepare()
        self.assert_unchanged()

    def test_worker_stopped_job_resumes_or_restores(self):
        self.prepare()
        def query(*args):
            result = self.query(*args)
            if args[0] == 'bootout':
                raise T.Killed()
            return result
        with self.assertRaises(T.Killed):
            self.W.run(self.kit, self.progress, query=query)
        self.assertNotIn(self.labels[0], self.loaded)
        self.finish(undo=True)
        self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))
        self.assertEqual(set(self.labels), set(self.loaded))

    @native_trust
    def test_full_capture_dashboard_worker_reverse_sequence(self):
        doc = P.load(self.kit)
        self.cf.spec['projects'] = P.mapping_rows(doc)
        self.cf.save_spec()
        self.mapping.parent.mkdir(mode=0o700)
        k.atomic(self.mapping, P.mapping_bytes(doc))
        self.assertEqual('APPLIED', self.cf.apply()['status'])
        shutil.copy(ROOT / 'tools/dashboard_reminder.py', self.kit / P.REMINDER)
        (self.cf.home / '.codex').mkdir()
        cfg = {'schema': 1, 'source': 'fixture', 'projects': 'fixture', 'feed': 'fixture', 'go': '/example/go'}
        args = ('dashboard', '--source', 'fixture', '--projects', 'fixture', '--feed', 'fixture')
        with patch.object(P.DB, 'build_config', return_value=cfg), patch.object(P.DB, 'validate_projects', return_value={}):
            self.ok(*args, '--apply')
            settings = self.cf.home / '.claude/settings.json'
            original = settings.read_bytes()
            link = self.new
            self.cf.spec['python'] = str(link)
            self.cf.save_spec()
            capture = self.cf.rebuild_apply(self.cf.rebuild_plan())
            self.assertEqual('APPLIED', capture['status'], capture)
            rebuilt = settings.read_bytes()
            dashboard = self.ok(*args, '--python', str(link), '--apply')
            self.assertEqual('APPLIED', dashboard['status'])
            self.prepare()
            self.finish()
            self.finish(undo=True)
            self.assertEqual(self.before, self.snapshot(self.config, *self.jobs.values()))
            self.ok('dashboard', '--python-undo', dashboard['op'], '--apply')
            self.assertEqual(rebuilt, settings.read_bytes())
            self.assertEqual('ROLLED_BACK', self.cf.rollback(capture['transaction'])['status'])
            self.assertEqual(original, settings.read_bytes())

    def test_worker_undo_refuses_foreign_edit(self):
        self.prepare()
        self.finish()
        path = self.jobs[self.labels[-1]]
        path.write_bytes(path.read_bytes() + b' ')
        before = self.snapshot(self.config, *self.jobs.values())
        with self.assertRaisesRegex(ValueError, 'foreign edit'):
            self.finish(undo=True)
        self.assertEqual(before, self.snapshot(self.config, *self.jobs.values()))

    def assert_done_undo_refuses_original(self, path, reason):
        self.prepare()
        self.finish()
        original = self.before[str(path)]
        self.assertNotEqual(original, path.read_bytes())
        path.write_bytes(original)
        paths = (self.progress, self.config, *self.jobs.values())
        before = {item: k.signature(item) for item in paths}
        self.calls.clear()
        with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            with self.assertRaisesRegex(ValueError, reason):
                self.finish(undo=True)
            atomic.assert_not_called()
            write.assert_not_called()
        self.assertEqual(before, {item: k.signature(item) for item in paths})
        self.assertFalse(any(call[0] in ('bootout', 'bootstrap') for call in self.calls))

    def test_worker_completed_undo_refuses_original_last_plist(self):
        self.assert_done_undo_refuses_original(self.jobs[self.labels[-1]], 'required state')

    def test_worker_completed_undo_refuses_original_config(self):
        self.assert_done_undo_refuses_original(self.config, 'configuration changed after preflight')


if __name__ == '__main__':
    unittest.main()
