"""Codex capture through the kit (T52 S6 step 1): the catcher's Git routing, `project codex`, and the guard in kit.py.

The archive is the real local factory server of test_project_archive.py and launchctl its recording fake. The registered hook
commands are run as Codex would run them; Codex itself is never started and no real home is used.
"""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from native_trust import trust_link  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


AR = load('codex_capture_archive_base', ROOT / 'tests/projects/test_project_archive.py')
AE = load('codex_capture_endpoint_base', ROOT / 'tests/projects/test_archive_endpoint.py')
T, P, A, k, git_init = AR.T, AR.P, AR.A, AR.k, AR.git_init
C = load('codex_capture_catcher_under_test', ROOT / k.CODEX_CATCHER)
MARKER = b'\nCODEX_GIT_ROUTING_API = 1\n'
OWNER = {'type': 'command', 'command': 'owner-tool'}
GIT = {'PATH': '/usr/bin:/bin', 'HOME': '/', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_AUTHOR_NAME': 't',
       'GIT_AUTHOR_EMAIL': 't@example.invalid', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}


def worktree(repo, path):
    for argv in (['commit', '-q', '--allow-empty', '-m', 'c'], ['worktree', 'add', '-q', str(path)]):
        subprocess.run(['/usr/bin/git', '-C', str(repo), *argv], check=True, env=GIT)
    return path


def event(cwd, name='Stop', turn='t1'):
    text = {'prompt': 'synthetic question'} if name == 'UserPromptSubmit' else {'last_assistant_message': 'synthetic answer', 'stop_hook_active': False}
    return {'session_id': 's1', 'turn_id': turn, 'cwd': str(cwd), 'hook_event_name': name, **text}


class Routing(unittest.TestCase):
    """Which project an event belongs to."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = git_init(self.base / 'repo'); (self.repo / 'sub/deep').mkdir(parents=True)
        self.nested = git_init(self.repo / 'vendor/other')
        self.status = self.base / 'status.jsonl'

    def pick(self, cwd, routing='git-root'):
        mapping = self.base / 'map.json'
        mapping.write_text(json.dumps({**({'routing': routing} if routing else {}), 'projects': [
            {'root': str(self.repo), 'project': 'p', 'source_instance': 's', 'credential_file': str(self.base / 'c.json')}]}))
        self.sent = []
        with patch.object(C, 'deliver', side_effect=lambda row, env, body=None: self.sent.append(row['project']) or {}):
            out = C.run(json.dumps(event(cwd)), {'AF_CODEX_CATCHER_MAP': str(mapping), 'AF_CODEX_STATUS_FILE': str(self.status)})
        self.assertEqual('Stop', out['event'])  # also a refusal proves that the hook ran
        return self.sent == ['p'], out

    def test_git_root_decides(self):
        tree, other, plain = worktree(self.repo, self.base / 'tree'), git_init(self.base / 'other'), self.base / 'plain'
        plain.mkdir()
        for cwd, taken in ((self.repo, True), (self.repo / 'sub/deep', True), (tree, True), (self.nested, False), (other, False), (plain, False)):
            with self.subTest(cwd=cwd.name):
                sent, out = self.pick(cwd)
                self.assertEqual((taken, not taken), (sent, out.get('skipped') == 'cwd not mapped'))

    def test_a_mapping_without_the_key_selects_as_before(self):
        plain = self.repo / 'vendor/other/x'; plain.mkdir()
        for cwd, taken in ((self.repo, True), (self.repo / 'sub', True), (self.nested, True), (plain, True), (self.base, False)):
            with self.subTest(cwd=cwd.name): self.assertEqual(taken, self.pick(cwd, routing=None)[0])
        self.status.write_bytes(b'x\n' * C.STATUS_LIMIT)
        self.pick(self.repo, routing=None)
        self.assertEqual(2 * C.STATUS_LIMIT, self.status.stat().st_size)  # the operator's own file is never shortened

    def test_what_cannot_be_judged_is_not_captured(self):
        link = self.base / 'link'; link.symlink_to(self.repo)
        for cwd, routing, error in ((link, 'git-root', 'project selection failed: ValueError'), (self.base / 'gone', 'git-root', 'project selection'),
                                    ('', 'git-root', 'project selection failed'), (self.repo, 'prefix', 'bad mapping: ValueError')):
            with self.subTest(cwd=str(cwd)):
                sent, out = self.pick(cwd, routing)
                self.assertFalse(sent); self.assertIn(error, out['error']); self.assertNotIn(str(self.base), json.dumps(out))
        tree = worktree(self.repo, self.base / 'tree')
        import claude_capture_dispatcher as D
        real = D.git_root
        with patch.object(D, 'git_root', side_effect=lambda cwd: None if cwd == str(self.repo) else real(cwd)):  # its root was replaced
            sent, out = self.pick(tree)
        self.assertFalse(sent); self.assertIn('project selection failed', out['error'])
        with patch.object(D, 'git_root', side_effect=C.DeadlineExpired('deadline')): sent, out = self.pick(self.repo)
        self.assertFalse(sent); self.assertIn('DeadlineExpired', out['error'])

    def test_the_status_file_stays_bounded(self):
        line = json.dumps({'event': 'Stop', 'n': 'x' * 90}).encode() + b'\n'
        self.status.write_bytes(line * (C.STATUS_LIMIT // len(line) + 2))
        self.pick(self.repo)
        kept = self.status.read_bytes()
        self.assertTrue(C.STATUS_KEEP - len(line) <= len(kept) <= C.STATUS_KEEP)
        self.assertEqual({line.strip()}, set(kept.splitlines()))  # whole lines only
        target = self.base / 'target'; target.write_bytes(line * 5000); self.status.unlink(); self.status.symlink_to(target)
        self.pick(self.repo)
        self.assertEqual(5000 * len(line), target.stat().st_size)
        self.status.unlink(); os.link(target, self.status)  # the same file under another name
        self.pick(self.repo)
        self.assertEqual(5000 * len(line), target.stat().st_size)


@unittest.skipUnless(AR.GO, 'Go toolchain is not available')
class Command(unittest.TestCase):
    def setUp(self):
        self.fx = AR.Archive(); self.fx.setUp(); self.addCleanup(self.fx.doCleanups)
        self.fx.configure()
        self.tx = self.release((ROOT / k.CODEX_CATCHER).read_bytes())
        self.home, self.state = Path(self.fx.cf.spec['home']), self.fx.kit / k.STATE
        self.hooks, self.map = self.home / '.codex/hooks.json', self.state / P.CODEX_STATE
        self.alpha, out = self.fx.install('alpha'); self.ident = out['project']['id']
        self.fx.assert_no_secret(out)

    def release(self, catcher, version='3'):
        """Update the kit to a release with this catcher (None: without one). Returns the transaction."""
        plan = self.release_plan(catcher, version)
        return AR.T.fixture.u.apply(self.cfk, self.fx.cf.pkg, self.fx.kit, [], None, plan['plan_id'], True)['transaction']

    def release_plan(self, catcher, version='3'):
        cf = self.fx.cf; self.cfk = AR.T.fixture.k
        cf.release(version)
        if catcher is not None:
            path = cf.pkg / k.CODEX_CATCHER; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(catcher)
            manifest = json.loads((cf.pkg / 'release-manifest.json').read_text())
            manifest['files'].append({'path': k.CODEX_CATCHER, 'sha256': k.digest(catcher), 'component': 'core'})
            (cf.pkg / 'release-manifest.json').write_bytes(k.encode(manifest))
            (cf.pkg / 'checksums.sha256').write_text(''.join(
                k.digest(p.read_bytes()) + '  ' + str(p.relative_to(cf.pkg)) + '\n' for p in sorted(cf.pkg.rglob('*'))
                if p.is_file() and p.name != 'checksums.sha256'))
        return cf.plan(False)

    # --- helpers ---

    def codex(self, *argv): return self.fx.run_cli('codex', *map(str, argv))

    def run_it(self, *argv):
        """Plan, prove that the plan wrote nothing, apply."""
        before = self.files()
        plan = self.fx.ok('codex', *map(str, argv))
        self.assertEqual(before, self.files())
        out = self.fx.ok('codex', *map(str, argv), '--apply', '--plan-id', plan['plan_id'])
        self.assertEqual('APPLIED', out['status'], out)
        return out

    def enable(self, project=None): return self.run_it('--project', project or self.alpha, '--enable')

    def disable(self, project=None): return self.run_it('--project', project or self.alpha, '--disable')

    def files(self): return self.fx.snapshot(self.fx.list_path, self.fx.mapping, self.map, self.hooks)

    def rows(self): return json.loads(self.map.read_text())['projects']

    def groups(self, name='Stop'): return json.loads(self.hooks.read_text())['hooks'].get(name, [])

    def commands(self, name='Stop'): return [[h['command'] for h in g['hooks']] for g in self.groups(name)]

    def owner_hooks(self, **events):
        self.hooks.parent.mkdir(exist_ok=True)
        self.hooks.write_text(json.dumps({'hooks': {name: [{'hooks': [{**OWNER, 'command': c}]} for c in found] for name, found in events.items()}}))

    def fire(self, cwd, name='Stop', turn='t1', group=-1):
        """Run the registered command as Codex would; its status line."""
        command = self.groups(name)[group]['hooks'][0]['command']
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.home)}
        r = subprocess.run(['/bin/sh', '-c', command], input=json.dumps(event(cwd, name, turn)), env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((0, ''), (r.returncode, r.stdout), r.stderr)
        self.assertNotIn('synthetic', r.stderr)
        return json.loads(r.stderr.split('af-codex-capture ')[-1])

    def send(self, cwd, name='Stop', turn='t1'):
        """Fire while archive.json names an archive that accepts events; the server of the fixture has no databases to keep them."""
        config = self.state / A.CONFIG; raw = config.read_bytes()
        archive = AE.FakeArchive(0)
        try:
            k.atomic(config, k.encode({**json.loads(raw), 'endpoint': archive.endpoint}))
            status = self.fire(cwd, name, turn)
        finally:
            k.atomic(config, raw); archive.close()
        self.assertEqual(len(archive.requests), int(status['delivered']))
        return [(principal, *scope) for (_, principal, _), scope in zip(archive.requests, archive.scopes)]

    def assert_on(self, *names):
        self.assertEqual([f'codex-{n}' for n in names], [r['source_instance'] for r in self.rows()])
        health = P.codex_health(self.fx.kit, P.load(self.fx.kit))
        self.assertEqual((None, 0, list(names)), (health['problem'], health['stale'], health['projects']))

    def assert_off(self):
        self.assertFalse(self.map.exists())
        self.assertEqual([], list(self.state.glob('codex-hooks-*')))
        self.assertIsNone(P.codex_health(self.fx.kit, P.load(self.fx.kit)))

    # --- cases ---

    def test_enable_writes_one_pair_and_the_second_run_does_nothing(self):
        self.owner_hooks(Stop=['owner-1', 'owner-2'], PreToolUse=['owner-3'])
        listed = self.fx.list_path.read_bytes()
        out = self.enable()
        self.assertEqual(['codex-mapping', 'codex-hooks'], list(out['files'].values()))  # a hook never runs before its mapping exists
        self.assertIn('trust the two hooks labelled "AI Factory Codex capture"', out['codex_trust'])
        self.assertEqual(listed, self.fx.list_path.read_bytes())  # an older kit still reads the list
        self.assertEqual(0o600, self.map.stat().st_mode & 0o777)
        doc = json.loads(self.map.read_text())
        self.assertEqual((1, 'git-root', False), (doc['schema'], doc['routing'], doc['hook']['created']))
        self.assertEqual([{'root': str(self.alpha), 'project': self.ident, 'source_instance': 'codex-alpha',
                           'credential_file': str(self.fx.capture_dir / 'alpha.cred.json')}], doc['projects'])
        self.assertNotEqual('codex-alpha', P.load(self.fx.kit)['routes'][self.ident]['source_instance'])
        for name, before in (('Stop', [['owner-1'], ['owner-2']]), ('UserPromptSubmit', [])):
            self.assertEqual(before, self.commands(name)[:-1])
            [hook] = self.groups(name)[-1]['hooks']
            self.assertEqual((10, 'AI Factory Codex capture'), (hook['timeout'], hook['statusMessage']))
            words = shlex.split(hook['command'])
            self.assertEqual(['/usr/bin/env', f'AF_CODEX_CATCHER_MAP={self.map}'], words[:2])
            self.assertEqual(['-I', '-B', str(self.fx.kit / k.CODEX_CATCHER)], words[4:])
        self.assertEqual([['owner-3']], self.commands('PreToolUse'))
        self.assertNotIn('trust', self.hooks.read_text())
        files = self.files()
        plan = self.codex('--project', self.alpha, '--enable')
        self.assertEqual('NOOP', plan['status'], plan)
        self.assertEqual('NOOP', self.codex('--project', self.alpha, '--enable', '--apply', '--plan-id', plan['plan_id'])['status'])
        self.assertEqual(files, self.files())
        cap, (_, search) = self.fx.creds('alpha')
        self.fx.assert_no_secret([out, plan, self.fx.ok('list')], cap['secret'], search)
        self.assert_on('alpha')

    def test_two_projects_are_delivered_with_their_own_credentials(self):
        beta, out = self.fx.install('beta')
        self.enable(); before = self.files(); self.enable(beta)
        self.assertEqual(before[str(self.hooks)], self.hooks.read_bytes())  # the second project needs no new review
        self.assert_on('alpha', 'beta')
        (self.alpha / 'sub').mkdir(); other = out['project']['id']
        for cwd, ident, source in ((self.alpha / 'sub', self.ident, 'codex-alpha'), (beta, other, 'codex-beta')):
            for name in P.CODEX_EVENTS:
                self.assertEqual([(f'p-{ident}-capture', ident, source)], self.send(cwd, name))
        self.assertEqual('cwd not mapped', self.fire(git_init(self.alpha / 'vendor/x'))['skipped'])
        (self.fx.capture_dir / 'beta.cred.json').unlink()  # only beta stops
        self.assertEqual([], self.send(beta, turn='t2')); self.assertEqual(1, len(self.send(self.alpha, turn='t2')))

    def test_proof_that_both_hooks_ran(self):
        self.enable()
        not_run = lambda: self.fx.ok('list')['codex_capture']['hooks_not_run_yet']
        self.assertEqual(['UserPromptSubmit', 'Stop'], not_run())
        self.fire(self.home, 'UserPromptSubmit'); self.assertEqual(['Stop'], not_run())  # any folder proves it
        self.fire(self.home); self.assertEqual([], not_run())
        beta, _ = self.fx.install('beta'); self.enable(beta)
        self.assertEqual([], not_run())  # the hooks did not change
        # Lines that an older command still writes prove nothing.
        old = self.groups()[-1]['hooks'][0]['command']
        link = self.fx.base / 'python-link'; link.symlink_to(Path(sys.executable).resolve())
        self.pin(link)
        [row] = [r for r in P.check_projects(self.fx.kit) if r.get('capture') == 'Codex']
        self.assertIn('another Python', row['problem']); self.assertIn('project codex --project', row['fix'])
        place = [len(self.groups(e)) for e in P.CODEX_EVENTS]
        self.enable()
        self.assertEqual(place, [len(self.groups(e)) for e in P.CODEX_EVENTS])  # rewritten in its place
        self.assertIn(str(link), self.groups()[-1]['hooks'][0]['command'])
        subprocess.run(['/bin/sh', '-c', old], input=json.dumps(event(self.home)), capture_output=True, text=True, check=True)
        self.assertEqual(['UserPromptSubmit', 'Stop'], not_run())
        self.assertNotIn('Codex', [r.get('capture') for r in P.check_projects(self.fx.kit)])

    def pin(self, python):
        trust_link(python)
        k.atomic(self.state / 'host.json', k.encode({'schema': 1, 'python': {**k.interpreter_identity(python), 'approved_at': 'fixture'}}))

    def test_a_large_status_file_is_read_from_its_end(self):
        self.enable()
        [name] = [w.split('=', 1)[1] for w in shlex.split(self.groups()[-1]['hooks'][0]['command']) if w.startswith('AF_CODEX_STATUS_FILE=')]
        path = Path(name); self.assertEqual(self.state, path.parent)
        path.write_bytes(b'{"event":"Stop"}\n' + b'not json\n[]\n' * 300000 + b'{"event":"UserPromptSubmit"}\n')
        self.assertEqual({'UserPromptSubmit'}, P.codex_ran(P.codex_record(self.fx.kit)))
        other = self.fx.base / 'other.jsonl'; os.replace(path, other); path.symlink_to(other)
        self.assertEqual(set(), P.codex_ran(P.codex_record(self.fx.kit)))  # a link is not the file that the hooks write

    def test_no_operation_moves_another_group(self):
        self.owner_hooks(Stop=['owner-1'])
        self.enable()
        for name in P.CODEX_EVENTS:
            doc = json.loads(self.hooks.read_text()); doc['hooks'][name].append({'hooks': [{**OWNER, 'command': 'late-' + name}]})
            self.hooks.write_text(json.dumps(doc))
        self.disable()
        self.assertEqual([['owner-1'], [], ['late-Stop']], self.commands())
        self.assertEqual([[], ['late-UserPromptSubmit']], self.commands('UserPromptSubmit'))
        self.assert_off()
        self.enable()  # appended after them, never into the empty place
        self.assertEqual([['owner-1'], [], ['late-Stop']], self.commands()[:-1])
        self.disable()
        self.assertEqual([['owner-1'], [], ['late-Stop']], self.commands())

    def test_a_file_the_kit_created_goes_with_the_last_project(self):
        beta, _ = self.fx.install('beta')
        self.assertFalse(self.hooks.exists())
        self.enable(); self.enable(beta); pair = self.hooks.read_bytes(); self.fire(self.alpha)
        self.disable(); self.assert_on('beta'); self.assertEqual(pair, self.hooks.read_bytes())
        self.assertEqual('cwd not mapped', self.fire(self.alpha)['skipped'])
        self.assertEqual('NOOP', self.codex('--project', self.alpha, '--disable')['status'])
        self.disable(beta)
        self.assertFalse(self.hooks.exists()); self.assert_off()
        self.assertEqual('NOOP', self.codex('--all', '--disable')['status'])

    def test_an_empty_file_of_the_owner_stays(self):
        self.hooks.parent.mkdir(); self.hooks.write_text('{"hooks": {}}')
        self.enable(); self.disable()
        self.assertEqual({'hooks': {}}, json.loads(self.hooks.read_text())); self.assert_off()

    def test_a_record_of_another_home(self):
        self.enable(); record = P.codex_record(self.fx.kit)
        with self.assertRaisesRegex(P.Blocked, 'registered in another home'): P.codex_register(self.fx.kit, record, self.fx.base)
        self.assertEqual(record['hook'], P.codex_register(self.fx.kit, record, self.home)[0])

    @unittest.skipIf(os.getuid() == 0, 'root ignores folder modes')
    def test_a_codex_folder_that_is_closed_or_read_only(self):
        """The hooks stay and are named; the record without rows keeps the guard of kit.py and the way to remove them later."""
        folder = self.hooks.parent; self.addCleanup(lambda: folder.exists() and folder.chmod(0o700))
        for mode, argv in ((0, ('codex', '--all', '--disable')), (0, None), (0o500, ('codex', '--all', '--disable')), (0o500, None)):
            with self.subTest(mode=oct(mode), remove=argv is None):
                self.enable(); good = self.hooks.read_bytes(); folder.chmod(mode)
                cap, _ = self.fx.creds('alpha'); ident = P.load(self.fx.kit)['projects'][-1]['id']
                if argv: out = self.fx.ok(*argv, '--apply', '--plan-id', self.fx.ok(*argv)['plan_id'])
                else:
                    out = self.fx.ok('remove', '--project', str(self.alpha), '--apply')
                    self.assertEqual(403, self.fx.whoami(ident, 'capture', cap['principal_id'], cap['epoch'], cap['secret']))
                self.assertIn('hooks.json', out['codex_capture']['hooks_left']); self.assertEqual([], self.rows())
                self.assertIn('labelled', self.fx.blocked('codex', '--all', '--disable')['reason'])
                folder.chmod(0o700); self.assertEqual(good, self.hooks.read_bytes())
                self.run_it('--all', '--disable'); self.assertFalse(self.hooks.exists()); self.assert_off()
                if not argv: self.alpha, _ = self.fx.install('alpha')

    def test_empty_hook_files_are_written_and_a_broken_one_is_not(self):
        self.hooks.parent.mkdir()
        for raw in ('', '{"hooks": null}', '{"hooks": [], "other": 1}'):
            with self.subTest(raw=raw):
                self.hooks.write_text(raw); self.enable(); self.assert_on('alpha'); self.disable(); self.assert_off()
        self.assertEqual({'hooks': {}, 'other': 1}, json.loads(self.hooks.read_text()))
        self.hooks.write_text('{')
        self.assertIn('cannot be read', self.codex('--project', self.alpha, '--enable')['reason']); self.assert_off()

    def test_foreign_hooks_are_refused(self):
        own = self.alpha / '.codex/hooks.json'; own.parent.mkdir()
        for path in (self.hooks, own):
            for script in P.CODEX_HOOKS:
                with self.subTest(path=path.parent.parent.name, script=script):
                    path.parent.mkdir(exist_ok=True)
                    path.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{**OWNER, 'command': '/x/' + script}]}]}}))
                    before = self.files()
                    self.assertIn('captured twice', self.fx.blocked('codex', '--project', str(self.alpha), '--enable')['reason'])
                    self.assertEqual(before, self.files())
                    path.unlink()
        # One that appears between the plan and the lock.
        plan = self.codex('--project', self.alpha, '--enable'); real = P.operation

        def late(*a):
            own.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{**OWNER, 'command': '/x/codex-capture-hook.sh'}]}]}}))
            return real(*a)
        with patch.object(P, 'operation', side_effect=late):
            self.assertIn('captured twice', self.codex('--project', self.alpha, '--enable', '--apply', '--plan-id', plan['plan_id'])['reason'])
        self.assert_off(); own.unlink()
        with patch.object(P, 'operation', side_effect=lambda *a: self.owner_hooks(Stop=['just-now']) or real(*a)):  # a harmless edit is not lost
            self.assertIn('changed while planning', self.codex('--project', self.alpha, '--enable', '--apply', '--plan-id', plan['plan_id'])['reason'])
        self.assert_off(); self.assertEqual([['just-now']], self.commands())
        self.enable()
        doc = json.loads(self.hooks.read_text()); doc['hooks']['Stop'].append({'hooks': [{**OWNER, 'command': '/x/codex-capture-hook.sh'}]})
        self.hooks.write_text(json.dumps(doc))
        self.assertIn('captured twice', self.fx.ok('list')['codex_capture']['problem'])

    def test_refusals(self):
        def refused(reason, *argv, project=None):
            before = self.files()
            self.assertIn(reason, self.fx.blocked('codex', '--project', str(project or self.alpha), *(argv or ('--enable',)))['reason'])
            self.assertEqual(before, self.files())
        plain, _ = self.fx.install('plain', '--no-capture')
        refused('capture --enable', project=plain)
        refused('not in the list', project=git_init(self.fx.base / 'other'))
        refused('--home differs', '--enable', '--home', str(self.fx.base))
        refused('--home goes with', '--disable', '--home', str(self.home))
        self.assertIn('--all goes with', self.codex('--all', '--enable')['reason'])
        refused('stale or missing plan', '--enable', '--apply')
        refused('stale or missing plan', '--enable', '--apply', '--plan-id', '0' * 64)
        old = self.codex('--project', self.alpha, '--enable')['plan_id']; self.owner_hooks(Stop=['new'])
        refused('stale or missing plan', '--enable', '--apply', '--plan-id', old)
        catcher = self.fx.kit / k.CODEX_CATCHER; raw = catcher.read_bytes()
        catcher.write_bytes(raw.replace(MARKER, b'\n')); refused('component'); catcher.unlink(); refused('component'); catcher.write_bytes(raw)
        self.assertEqual(200, self.fx.operator('/v1/grants/revoke', {'principal_id': f'p-{self.ident}-capture'}))
        refused('not accepted')
        self.fx.stop_server(); refused('not reachable')

    def test_enable_repeats_the_codex_consent(self):
        plan = self.codex('--project', self.alpha, '--enable'); asked = []; real = A.Server.operator
        def operator(server, path, body): asked.append((path, body.get('Provider'), body.get('Enabled'))); return real(server, path, body)
        with patch.object(A.Server, 'operator', operator):
            self.codex('--project', self.alpha, '--enable', '--apply', '--plan-id', plan['plan_id'])
        self.assertEqual([('/v1/consent', 'codex-hook-v2', True)], asked)
        self.disable(); plan = self.codex('--project', self.alpha, '--enable')
        with patch.object(A.Server, 'operator', return_value=(403, {})):
            self.assertIn('consent', self.codex('--project', self.alpha, '--enable', '--apply', '--plan-id', plan['plan_id'])['reason'])
        self.assert_off()

    def test_a_stop_anywhere_is_finished_by_the_same_command(self):
        self.owner_hooks(Stop=['owner-1'])
        def stopped(step, *argv):
            plan = self.fx.ok('codex', *map(str, argv)); before = self.files()
            with patch.object(P, 'FAULT', ('before-' + step, T.Killed())), self.assertRaises(T.Killed):
                self.codex(*argv, '--apply', '--plan-id', plan['plan_id'])
            out = self.fx.ok('codex', *map(str, argv), '--apply', '--plan-id', plan['plan_id'])
            self.assertEqual('APPLIED', out['status']); self.assertIn('restored_first', out)
            return before
        for step in ('codex-mapping', 'codex-hooks', 'codex-status', 'clear'):
            with self.subTest(step=step):
                before = stopped(step, '--project', self.alpha, '--enable'); self.assert_on('alpha'); self.assertEqual(1, len(self.send(self.alpha)))
                stopped(step, '--project', self.alpha, '--disable'); self.assert_off()
                self.assertEqual(json.loads(before[str(self.hooks)]), json.loads(self.hooks.read_text()))

    def test_remove_drops_the_row_in_the_same_write(self):
        beta, _ = self.fx.install('beta'); self.enable(); self.enable(beta)
        for step in ('codex-mapping', 'list', 'clear'):
            with self.subTest(step=step):
                with patch.object(P, 'FAULT', ('before-' + step, RuntimeError('injected'))):
                    self.fx.blocked('remove', '--project', str(beta), '--apply')
                self.assert_on('alpha', 'beta')
        out = self.fx.ok('remove', '--project', str(beta), '--apply')
        self.assertEqual({'projects': ['alpha']}, out['codex_capture']); self.assert_on('alpha')
        with patch.object(P, 'FAULT', ('before-list', T.Killed())), self.assertRaises(T.Killed):
            self.fx.run_cli('remove', '--project', str(self.alpha), '--apply')
        # The restore brings back the list, the mapping and the hooks together; the grant is revoked, so remove is repeated.
        out = self.fx.ok('remove', '--project', str(self.alpha), '--apply')
        self.assertIn('restored_first', out); self.assertFalse(self.hooks.exists()); self.assert_off()

    def test_a_hooks_file_that_cannot_be_edited_never_stops_remove(self):
        def broken(): self.hooks.write_text('{')
        def linked(): target = self.fx.base / 'dotfiles.json'; os.replace(self.hooks, target); self.hooks.symlink_to(target)
        def edited():
            doc = json.loads(self.hooks.read_text()); doc['hooks']['Stop'][-1]['hooks'][0]['timeout'] = 99; self.hooks.write_text(json.dumps(doc))
        for change in (broken, linked, edited):
            with self.subTest(change=change.__name__):
                self.enable(); good = self.hooks.read_bytes(); change()
                self.assertTrue(self.fx.ok('list')['codex_capture']['problem'])
                cap, _ = self.fx.creds('alpha'); ident = P.load(self.fx.kit)['projects'][-1]['id']
                out = self.fx.ok('remove', '--project', str(self.alpha), '--apply')
                self.assertIn('hooks.json', out['codex_capture']['hooks_left']); self.assertIn('--disable --all', out['codex_capture']['hooks_left'])
                self.assertEqual(403, self.fx.whoami(ident, 'capture', cap['principal_id'], cap['epoch'], cap['secret']))
                self.assertEqual([], self.rows())  # the guard in kit.py still knows about the hooks
                self.assertIn('labelled', self.fx.blocked('codex', '--all', '--disable')['reason'])
                self.hooks.unlink(); self.hooks.write_bytes(good)
                self.assertEqual('bad mapping: ValueError', self.fire(self.alpha)['error'])
                self.run_it('--all', '--disable'); self.assertFalse(self.hooks.exists()); self.assert_off()
                self.alpha, _ = self.fx.install('alpha')

    def test_every_writer_of_the_list_regenerates_the_mapping(self):
        beta, _ = self.fx.install('beta', '--no-capture'); self.enable()
        moved = self.fx.base / 'moved'; self.alpha.rename(moved)
        out = self.fx.ok('move-root', '--project', str(self.alpha), '--to', str(moved), '--apply')
        self.assertIn('Codex capture mapping', out['follows']); self.assertEqual(str(moved), self.rows()[0]['root']); self.assert_on('alpha')
        self.assertEqual(1, len(self.send(moved)))
        # An older kit removed a project and left its row: every writer drops it, and only `list` and `update` say so before.
        dash = self.fx.base / 'dash.json'; dash.write_text(json.dumps([{'id': 'alpha', 'name': 'alpha', 'root': str(moved)}]))
        gone = {**self.rows()[0], 'root': '/gone', 'project': '11111111-2222-4333-8444-555555555555', 'source_instance': 'codex-gone'}
        capture = ('capture', '--project', str(beta), '--enable')
        writers = {'install': lambda: self.fx.install('gamma', '--no-capture'),
                   'group': lambda: self.fx.ok('group', '--project', str(moved), '--group', 'g', '--apply'),
                   'capture': lambda: self.fx.ok(*capture, '--apply', '--plan-id', self.fx.ok(*capture)['plan_id']),
                   'dashboard-import': lambda: self.fx.ok('dashboard-import', '--from', str(dash), '--apply'),
                   'remove': lambda: self.fx.ok('remove', '--project', str(beta), '--apply'),
                   'move-root': lambda: (moved.rename(self.alpha), self.fx.ok('move-root', '--project', str(moved), '--to', str(self.alpha), '--apply')),
                   'codex': lambda: self.enable()}
        for name, write in writers.items():
            with self.subTest(writer=name):
                doc = json.loads(self.map.read_text()); doc['projects'].append(gone); k.atomic(self.map, k.encode(doc))
                self.assertEqual(1, self.fx.ok('list')['codex_capture']['dropped_by_the_next_write'])
                self.assertIn({'capture': 'Codex', 'status': 'NEEDS_REPAIR'}, [{key: r.get(key) for key in ('capture', 'status')} for r in P.check_projects(self.fx.kit)])
                write(); self.assert_on('alpha')

    def test_the_last_project_removed_by_an_older_kit(self):
        self.enable()
        doc = json.loads(self.fx.list_path.read_text()); [entry] = [e for e in doc['projects'] if e['name'] == 'alpha']
        doc['projects'].remove(entry); route = doc['routes'].pop(self.ident)
        k.atomic(self.fx.list_path, P.encode(doc)); k.atomic(self.fx.mapping, P.mapping_bytes(doc))
        self.assertIn('no project is captured', self.fx.ok('list')['codex_capture']['problem'])
        self.fx.install('beta', '--no-capture')
        self.assertFalse(self.hooks.exists()); self.assert_off()

    def test_an_edited_mapping_stops_writers_and_can_be_turned_off(self):
        self.enable(); doc = json.loads(self.map.read_text()); doc['projects'][0]['root'] = str(self.home); k.atomic(self.map, k.encode(doc))
        before = self.files()
        for argv in (('group', '--project', str(self.alpha), '--group', 'g', '--apply'), ('remove', '--project', str(self.alpha), '--apply'),
                     ('install', '--project', str(self.alpha), '--apply'), ('codex', '--project', str(self.alpha), '--enable')):
            self.assertIn('differs from the project list', self.fx.blocked(*argv)['reason'])
        self.assertEqual(before, self.files())
        cap, _ = self.fx.creds('alpha')
        self.assertEqual(200, self.fx.whoami(self.ident, 'capture', cap['principal_id'], cap['epoch'], cap['secret']))
        self.run_it('--all', '--disable'); self.assert_off()
        for raw in (b'{', b'null', k.encode({**doc, 'routing': 'prefix'}), k.encode({**doc, 'projects': [{}]}),
                    k.encode({**doc, 'hook': {**doc['hook'], 'commands': {e: 'x' for e in P.CODEX_EVENTS}}})):
            k.atomic(self.map, raw)
            self.assertIn('cannot be used', self.fx.blocked('codex', '--all', '--disable')['reason'])
            self.assertEqual('NOT_READ', self.fx.ok('list')['codex_capture']['status'])

    def test_the_queue_of_codex_belongs_to_its_endpoint(self):
        self.enable(); self.fx.stop_server()
        self.assertTrue(self.fire(self.alpha)['queued'])
        self.assertEqual([{'endpoint': self.fx.endpoint, 'waiting': 1, 'blocked': 0}], P.capture_rows(self.fx.kit, self.fx.endpoint))
        self.disable()  # turning capture off does not make its rows unknown
        self.assertEqual(self.fx.endpoint, P.capture_rows(self.fx.kit, self.fx.endpoint)[0]['endpoint'])

    def test_a_source_name_of_the_claude_route_is_not_shared(self):
        doc = P.load(self.fx.kit); doc['routes'][self.ident]['source_instance'] = 'codex-alpha'
        [entry] = [e for e in doc['projects'] if e['id'] == self.ident]
        self.assertEqual('codex-alpha-hook', P.codex_row(doc, entry)['source_instance'])

    def test_no_release_without_git_routing_while_capture_is_on(self):
        new = (ROOT / k.CODEX_CATCHER).read_bytes(); old = new.replace(MARKER, b'\n'); self.assertNotEqual(new, old)
        F = AR.T.fixture
        self.release_plan(None); self.release_plan(old)  # nothing is guarded while Codex capture is off
        self.enable(); files = {str(p): k.signature(p) for p in self.fx.kit.rglob('*') if p.is_file()}
        for catcher in (None, old):
            with self.assertRaisesRegex(ValueError, '^codex capture blocks this change$'): self.release_plan(catcher)
        self.release_plan(new)  # the folder of the release that the transaction was planned from
        with self.assertRaisesRegex(ValueError, '^codex capture blocks this change$'): F.u.rollback_plan(self.cfk, self.fx.kit, self.tx)
        r = subprocess.run([sys.executable, '-B', str(ROOT / 'tools/kit.py'), 'rollback', '--root', str(self.fx.kit), '--transaction', self.tx],
                           capture_output=True, text=True)
        reason = json.loads(r.stdout)['reason']
        self.assertEqual(1, r.returncode); self.assertIn('CODEX_CAPTURE_BLOCKS_THIS_CHANGE', reason); self.assertIn('project codex --disable --all', reason)
        self.assertEqual(files, {str(p): k.signature(p) for p in self.fx.kit.rglob('*') if p.is_file()})
        self.release(new + b'# a newer one\n', '4')  # one that has the line is welcome
        doc = json.loads(self.map.read_text()); self.disable()
        tx = self.release(old, '5'); second = self.release(new, '6'); k.atomic(self.map, k.encode(doc))
        with self.assertRaisesRegex(ValueError, 'codex capture blocks'): F.u.rollback_plan(self.cfk, self.fx.kit, second)
        marker = self.state / 'instruction-update-pending.json'; marker.write_text('{}')
        F.u.rollback_plan(self.cfk, self.fx.kit, second); marker.unlink()  # recovery of anything pending is never refused
        self.map.unlink(); self.assertEqual('PLANNED', F.u.rollback_plan(self.cfk, self.fx.kit, second)['status'])


class ReminderKeepsPlaces(unittest.TestCase):
    """The dashboard reminder in the same Codex file obeys the same rule; the Claude file keeps its behaviour."""

    def test_removal(self):
        for host, left in (('codex', [['a'], [], ['b']]), ('claude', [['a'], ['b']])):
            with self.subTest(host=host):
                command = f'python reminder --host {host}'
                group = lambda c: {'hooks': [{'type': 'command', 'command': c}]}
                doc = {'hooks': {'Stop': [group('a'), {'hooks': [P.reminder_handler(command)]}, group('b')]}}
                self.assertTrue(P.edit_reminder(doc, 'x', command, None))
                self.assertEqual(left, [[h['command'] for h in g['hooks']] for g in doc['hooks']['Stop']])
                doc = {'hooks': {'Stop': [group('a'), {'hooks': [P.reminder_handler(command)]}]}}
                P.edit_reminder(doc, 'x', command, None); self.assertEqual([group('a')], doc['hooks']['Stop'])


if __name__ == '__main__':
    unittest.main()
