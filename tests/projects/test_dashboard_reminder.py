"""Dashboard publish reminder (T36): the Stop hook script and its registration by `project dashboard`.

Disposable fixtures only: temporary Git repos, a temporary kit state and a temporary home. No host settings.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from native_trust import native_trust, restore_link, spoil_link, trust_link  # noqa: E402
SCRIPT = ROOT / 'tools/dashboard_reminder.py'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


T = load('reminder_projects_base', ROOT / 'tests/projects/test_projects.py')
P, k, git_init = T.P, T.k, T.git_init
GIT_ENV = {'PATH': '/usr/bin:/bin', 'HOME': '/', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
           'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid', 'GIT_COMMITTER_NAME': 't',
           'GIT_COMMITTER_EMAIL': 't@example.invalid'}


def commit(repo):
    subprocess.run(['/usr/bin/git', '-C', str(repo), 'commit', '-q', '--allow-empty', '-m', 'c'], check=True, env=GIT_ENV)
    return subprocess.run(['/usr/bin/git', '-C', str(repo), 'rev-parse', 'HEAD'], check=True, env=GIT_ENV,
                          capture_output=True, text=True).stdout.strip()


def claude_event(cwd, active=False):
    return {'session_id': 's1', 'transcript_path': '/example/t.jsonl', 'cwd': str(cwd), 'hook_event_name': 'Stop',
            'stop_hook_active': active}


def codex_event(cwd, active=False):
    return {'session_id': 's1', 'transcript_path': None, 'cwd': str(cwd), 'hook_event_name': 'Stop', 'model': 'm',
            'turn_id': 't1', 'stop_hook_active': active, 'last_assistant_message': 'done', 'permission_mode': 'default'}


class Hook(unittest.TestCase):
    """Acceptance 1-4: silent unless a dashboard project's HEAD moved; once per HEAD; fail-open."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.kit = self.base / 'kit'; self.state = self.kit / '.ai-factory-state'; self.state.mkdir(parents=True, mode=0o700)
        self.alpha = git_init(self.base / 'alpha'); self.head = commit(self.alpha)
        self.other = git_init(self.base / 'other'); commit(self.other)
        self.feed = self.base / 'feed'; self.feed.mkdir(mode=0o700)
        self.projects = self.base / 'dashboard-projects.json'
        self.projects.write_text(json.dumps([{'id': 'alpha', 'name': 'Alpha', 'root': str(self.alpha)}]))
        self.configure()

    def configure(self):
        cfg = self.state / 'dashboard.json'
        cfg.write_text(json.dumps({'schema': 1, 'source': '/example/src', 'projects': str(self.projects),
                                   'feed': str(self.feed), 'go': '/example/go'})); cfg.chmod(0o600)

    def publish(self, revision):
        (self.feed / 'alpha.json').write_text(json.dumps({'schema': 'factory-dashboard/status/1', 'project': 'alpha',
                                                          'revision': revision, 'title': 'Private record title'}))

    def merge_commit(self):
        other = commit(self.alpha)
        tree = subprocess.check_output(['/usr/bin/git', '-C', str(self.alpha), 'rev-parse', 'HEAD^{tree}'],
                                       env=GIT_ENV, text=True).strip()
        merged = subprocess.check_output(
            ['/usr/bin/git', '-C', str(self.alpha), 'commit-tree', tree, '-p', other, '-p', self.head, '-m', 'merge'],
            env=GIT_ENV, text=True).strip()
        subprocess.run(['/usr/bin/git', '-C', str(self.alpha), 'update-ref', 'HEAD', merged], env=GIT_ENV, check=True)
        return merged

    def hook(self, event, host='claude', raw=None, timeout=30):
        data = raw if raw is not None else json.dumps(event).encode()
        r = subprocess.run([sys.executable, '-I', '-B', str(SCRIPT), '--kit', str(self.kit), '--host', host],
                           input=data, capture_output=True, timeout=timeout)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual(b'', r.stderr)
        return r.stdout.decode()

    def blocks(self, out):
        lines = out.splitlines()
        self.assertEqual(1, len(lines), out)
        doc = json.loads(lines[0])
        self.assertEqual({'decision', 'reason'}, set(doc)); self.assertEqual('block', doc['decision'])
        return doc['reason']

    def test_1_silent_outside_the_dashboard(self):
        self.assertEqual('', self.hook(claude_event(self.other)))           # not a dashboard project
        self.assertEqual('', self.hook(claude_event(self.base)))            # not a Git checkout
        (self.state / 'dashboard.json').unlink()
        self.assertEqual('', self.hook(claude_event(self.alpha)))           # no dashboard on this host
        self.assertFalse((self.state / 'dashboard-reminded.json').exists())

    def test_codify_when_head_is_already_published(self):
        self.publish(self.head)
        reason = self.blocks(self.hook(claude_event(self.alpha)))
        self.assertIn('codify', reason)
        self.assertIn('task record', reason)
        self.assertIn('ADR draft <path>', reason)
        self.assertIn('no ADR candidates: <reason>', reason)
        self.assertIn('no ADR candidates: integration commit', reason)
        self.assertNotIn('kit.py project status', reason)
        self.assertFalse((self.state / 'dashboard-reminded.json').exists())
        sub = self.alpha / 'sub'; sub.mkdir()
        self.assertEqual('', self.hook(claude_event(sub)))                  # a subdirectory resolves to the Git root
        new = commit(self.alpha)
        self.publish(new)
        self.assertIn(new[:12], self.blocks(self.hook(claude_event(sub))))
        self.assertEqual('', self.hook(claude_event(sub)))

    def test_publish_record_does_not_silence_codify(self):
        (self.state / 'dashboard-reminded.json').write_text(json.dumps({'schema': 1, 'heads': {'alpha': self.head}}))
        reason = self.blocks(self.hook(claude_event(self.alpha)))
        self.assertIn('codify', reason)
        self.assertNotIn('kit.py project status', reason)
        self.assertEqual('', self.hook(claude_event(self.alpha)))

    def test_concurrent_stops_share_one_combined_response(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            attempts = [executor.submit(self.hook, claude_event(self.alpha)) for _ in range(2)]
        outputs = [attempt.result() for attempt in attempts]
        self.assertEqual(1, outputs.count(''))
        reason = self.blocks(next(output for output in outputs if output))
        self.assertIn('kit.py project status', reason)
        self.assertIn('codify', reason)

    def test_contended_stop_returns_silently_and_leaves_both_channels_due(self):
        fd = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual('', self.hook(claude_event(self.alpha), timeout=3))
            self.assertFalse((self.state / 'dashboard-reminded.json').exists())
            self.assertFalse((self.state / 'codify-reminded.json').exists())
        finally:
            os.close(fd)
        reason = self.blocks(self.hook(claude_event(self.alpha)))
        self.assertIn('kit.py project status', reason)
        self.assertIn('codify', reason)

    def test_delayed_stop_cannot_replace_a_newer_reminded_head(self):
        event = claude_event(self.alpha)
        initial = self.blocks(self.hook(event))
        self.assertIn('kit.py project status', initial)
        self.assertIn('codify', initial)
        module = load('dashboard_reminder_delayed', SCRIPT)
        before_lock, resume = Event(), Event()
        flock = fcntl.flock

        def pause_before_lock(fd, operation):
            before_lock.set()
            if not resume.wait(timeout=5):
                raise TimeoutError('test did not release the delayed Stop')
            return flock(fd, operation)

        with ThreadPoolExecutor(max_workers=1) as executor, patch.object(fcntl, 'flock', side_effect=pause_before_lock):
            delayed = executor.submit(module.decide, self.kit, event)
            try:
                self.assertTrue(before_lock.wait(timeout=3))
                newer = commit(self.alpha)
                self.publish(newer)
                reason = self.blocks(self.hook(event, timeout=3))
                self.assertIn(f'codify run for commit {newer[:12]}', reason)
                self.assertNotIn('kit.py project status', reason)
            finally:
                resume.set()
            delayed_response = delayed.result(timeout=3)

        publish_head = json.loads((self.state / module.REMINDED).read_bytes())['heads']['alpha']
        codify_head = json.loads((self.state / module.CODIFY_REMINDED).read_bytes())['heads']['alpha']
        final_response = self.hook(event)
        self.assertEqual(self.head, publish_head)
        self.assertEqual((None, newer, ''), (delayed_response, codify_head, final_response))

    def test_merge_gets_only_the_publish_reminder(self):
        merged = self.merge_commit()
        reason = self.blocks(self.hook(claude_event(self.alpha)))
        self.assertIn(merged[:12], reason)
        self.assertIn('kit.py project status', reason)
        self.assertNotIn('codify', reason)
        self.assertFalse((self.state / 'codify-reminded.json').exists())
        self.publish(merged)
        self.assertEqual('', self.hook(claude_event(self.alpha)))

    def test_shallow_merge_leaves_codify_unmarked_and_publishing_independent(self):
        merged = self.merge_commit()
        shallow = self.base / 'shallow'
        subprocess.run(['/usr/bin/git', 'clone', '-q', '--depth=1', self.alpha.as_uri(), str(shallow)],
                       env=GIT_ENV, check=True)
        self.projects.write_text(json.dumps([{'id': 'alpha', 'root': str(shallow)}]))
        event = claude_event(shallow)
        self.publish(merged)
        self.assertEqual('', self.hook(event))
        self.assertFalse((self.state / 'codify-reminded.json').exists())

        self.publish(self.head)
        reason = self.blocks(self.hook(event))
        self.assertIn(merged[:12], reason)
        self.assertIn('kit.py project status', reason)
        self.assertNotIn('codify', reason)
        self.assertFalse((self.state / 'codify-reminded.json').exists())

        # The parent of a new ordinary commit in the same shallow clone is known.
        new = commit(shallow)
        self.publish(new)
        self.assertIn('codify', self.blocks(self.hook(event)))

    def test_codify_checks_the_resolved_head_and_has_its_own_record(self):
        self.publish(self.head)
        module = load('dashboard_reminder_reads', SCRIPT)
        with patch.object(module, 'read_json', wraps=module.read_json) as reads, \
             patch.object(module, 'write_private', wraps=module.write_private) as writes, \
             patch.object(module.subprocess, 'run', wraps=module.subprocess.run) as git:
            first = module.decide(self.kit, claude_event(self.alpha))
            self.assertIsNotNone(first)
            self.assertIn(f'codify run for commit {self.head[:12]}', first['reason'])
            record = Path(writes.call_args.args[0])
            self.assertEqual(self.state, record.parent)
            self.assertNotEqual('dashboard-reminded.json', record.name)
            self.assertEqual(0o600, record.stat().st_mode & 0o777)
            self.assertEqual({'alpha': self.head}, json.loads(record.read_bytes())['heads'])
            self.assertIsNone(module.decide(self.kit, claude_event(self.alpha)))
        self.assertEqual({self.state / 'dashboard.json', self.projects, self.feed / 'alpha.json', record},
                         {Path(call.args[0]) for call in reads.call_args_list})
        self.assertEqual(1, writes.call_count)
        commands = [call.args[0][3:] for call in git.call_args_list]
        self.assertEqual({'rev-parse'}, {command[0] for command in commands})
        observed = {'HEAD', f'{self.head}^2', '--is-shallow-repository'}
        self.assertTrue(all(observed.intersection(command) for command in commands), commands)
        self.assertTrue(observed.issubset(arg for command in commands for arg in command), commands)

    def test_3_once_per_head(self):
        self.publish(self.head)
        new = commit(self.alpha)
        reason = self.blocks(self.hook(claude_event(self.alpha)))
        self.assertIn(new[:12], reason); self.assertIn(self.head[:12], reason)
        self.assertNotIn(new, reason)                                       # short hashes only
        self.assertIn('kit.py project status', reason); self.assertIn('why no publish is needed', reason)
        self.assertIn('codify', reason)                                     # both due share one Stop response
        self.assertNotIn('Private record title', reason); self.assertNotIn(str(self.base), reason)
        self.assertEqual(0o600, (self.state / 'dashboard-reminded.json').stat().st_mode & 0o777)
        self.assertEqual('', self.hook(claude_event(self.alpha)))           # same HEAD: silent
        newer = commit(self.alpha)
        self.assertIn(newer[:12], self.blocks(self.hook(claude_event(self.alpha))))
        self.assertEqual('', self.hook(claude_event(self.alpha)))

    def test_3_never_published_counts_as_moved(self):
        self.assertIn('never published', self.blocks(self.hook(claude_event(self.alpha))))

    def test_4_continued_stop_and_bad_input_are_silent(self):
        self.assertEqual('', self.hook(claude_event(self.alpha, active=True)))
        self.assertEqual('', self.hook(None, raw=b'{nope'))
        self.assertEqual('', self.hook(None, raw=b'[]'))
        self.assertEqual('', self.hook({'cwd': 'relative/path', 'stop_hook_active': False}))
        self.assertEqual('', self.hook({'cwd': str(self.alpha), 'stop_hook_active': 'yes'}))
        (self.state / 'dashboard.json').write_text('{broken')
        self.assertEqual('', self.hook(claude_event(self.alpha)))
        self.configure(); self.projects.write_text('not json')
        self.assertEqual('', self.hook(claude_event(self.alpha)))
        self.assertFalse((self.state / 'dashboard-reminded.json').exists())

    def test_4_unreadable_publish_state_leaves_codify_due(self):
        self.publish('b' * 40)
        (self.state / 'dashboard-reminded.json').write_text('{}'); (self.state / 'dashboard-reminded.json').chmod(0)
        self.addCleanup((self.state / 'dashboard-reminded.json').chmod, 0o600)
        if os.access(self.state / 'dashboard-reminded.json', os.R_OK): self.skipTest('running with read access to mode 000')
        reason = self.blocks(self.hook(claude_event(self.alpha)))
        self.assertIn('codify', reason)
        self.assertNotIn('kit.py project status', reason)

    def test_codex_shape(self):
        """Codex Stop input carries turn_id/last_assistant_message; Stop output must be JSON only (no plain text)."""
        self.assertEqual('', self.hook(codex_event(self.alpha, active=True), host='codex'))
        reason = self.blocks(self.hook(codex_event(self.alpha), host='codex'))
        self.assertIn('alpha', reason)
        self.assertNotIn('done', reason)                                    # no assistant text is echoed
        self.assertEqual('', self.hook(claude_event(self.alpha)))           # one reminder per HEAD across hosts


class Registration(T.Base):
    """Acceptance 5: `project dashboard --apply` registers the Stop hook for Claude and Codex; reruns NOOP."""

    def setUp(self):
        super().setUp()
        self.home = Path(self.cf.spec['home'])
        shutil.copy(SCRIPT, self.kit / P.REMINDER)
        self.project = git_init(self.cf.base / 'alpha')
        self.projects = self.cf.base / 'dash-projects.json'
        self.projects.write_text(json.dumps([{'id': 'alpha', 'name': 'Alpha', 'root': str(self.project)}]))
        self.feed = self.cf.base / 'feed'; self.feed.mkdir(mode=0o700)
        cfg = {'schema': 1, 'source': str(self.cf.base), 'projects': str(self.projects), 'feed': str(self.feed), 'go': '/example/go'}
        # The Go-backed config validation is covered by test_project_dashboard.py; here it is a fixed stub.
        for name, value in (('build_config', lambda args: cfg), ('validate_projects', lambda c: {'alpha': str(self.project)})):
            old = getattr(P.DB, name); setattr(P.DB, name, value); self.addCleanup(setattr, P.DB, name, old)
        self.settings = self.home / '.claude/settings.json'
        doc = json.loads(self.settings.read_text())
        doc['hooks']['PreToolUse'] = [{'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'owner-guard'}]}]
        doc['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': 'owner-stop'}]})
        doc['permissions'] = {'allow': ['Bash(ls:*)'], 'deny': []}
        doc['model'] = 'owner-choice'
        self.settings.write_bytes(k.encode(doc))
        self.codex = self.home / '.codex/hooks.json'; self.codex.parent.mkdir()
        self.codex.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'owner-codex'}]}]}}))
        self.before = {p: p.read_bytes() for p in (self.settings, self.codex)}
        self.record = self.kit / k.STATE / P.REMINDER_REG

    def dash(self, *extra):
        return self.run_cli('dashboard', '--source', 'x', '--projects', 'x', '--feed', 'x', *extra)

    def own(self, path):
        return [h for g in json.loads(path.read_text())['hooks'].get('Stop', []) for h in g['hooks']
                if P.REMINDER in h['command']]

    def without_own(self, path):
        doc = json.loads(path.read_text())
        doc['hooks']['Stop'] = [g for g in doc['hooks']['Stop'] if not any(P.REMINDER in h['command'] for h in g['hooks'])]
        return doc

    def test_binary_remove_is_one_guarded_write(self):
        config = self.kit / k.STATE / 'dashboard.json'
        self.dash('--apply')
        binary = self.cf.base / 'publisher'
        cfg = {'schema': 2, 'binary': str(binary), 'projects': str(self.projects), 'feed': str(self.feed)}
        for bad in (dict(cfg, binary='relative'), dict(cfg, projects='/a/../b'), dict(cfg, go='unexpected')):
            config.write_bytes(k.encode(bad))
            self.blocked('dashboard', '--remove', '--apply')
        config.write_bytes(k.encode(cfg))
        before = self.cf.snapshot()
        self.blocked('dashboard', '--remove', '--binary', str(binary), '--apply')
        self.ok('dashboard', '--remove')
        self.assertEqual(before, self.cf.snapshot())
        plan = P.reminder_plan

        def drift(*args):
            result = plan(*args)
            config.write_bytes(k.encode(dict(cfg, binary='/changed')))
            return result

        with patch.object(P, 'reminder_plan', side_effect=drift):
            self.blocked('dashboard', '--remove', '--apply')
        self.assertEqual('/changed', json.loads(config.read_bytes())['binary'])
        config.write_bytes(k.encode(cfg))
        P.FAULT = ('before-reminder-record', ValueError('injected'))
        self.blocked('dashboard', '--remove', '--apply')
        P.FAULT = None
        for path in (self.settings, self.codex):
            self.assertTrue(self.own(path))
        self.assertTrue(self.record.exists())
        self.assertEqual(cfg, json.loads(config.read_bytes()))
        self.ok('dashboard', '--remove', '--apply')
        self.assertFalse(config.exists())
        self.assertFalse(self.record.exists())
        for path in (self.settings, self.codex):
            self.assertFalse(self.own(path))
        self.assertTrue(self.feed.exists())

    @native_trust
    def test_binary_python_repair(self):
        binary = self.cf.base / 'publisher'
        cfg = {'schema': 2, 'binary': str(binary), 'projects': str(self.projects), 'feed': str(self.feed)}
        self.dash('--apply')
        config = self.kit / k.STATE / 'dashboard.json'
        config.write_bytes(k.encode(cfg))
        with patch.object(P.DB, 'build_config', return_value=cfg):
            out = self.ok('dashboard', '--binary', str(binary), '--projects', str(self.projects), '--feed', str(self.feed),
                          '--python', self.repair_python(), '--apply')
        self.assertEqual('APPLIED', out['status'])
        self.assertEqual(cfg, json.loads(config.read_bytes()))
        self.ok('dashboard', '--no-reminder', '--apply')
        self.assertTrue(config.exists())
        self.assertFalse(self.record.exists())

    def test_5_register_rerun_noop_and_owner_content_kept(self):
        plan = self.dash()
        self.assertTrue(plan['status'].startswith('PLANNED'))
        self.assertEqual({'claude': 'register', 'codex': 'register'}, {h: v['hook'] for h, v in plan['reminder']['hosts'].items()})
        self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})  # dry-run writes nothing
        self.assertFalse(self.record.exists())
        out = self.dash('--apply')
        self.assertEqual('APPLIED', out['status'], out)
        self.assertIn('--no-reminder', out['reminder']['remove_with'])
        self.assertIn('never writes Codex trust', out['reminder']['codex_trust'])
        for path, host in ((self.settings, 'claude'), (self.codex, 'codex')):
            own = self.own(path)
            self.assertEqual(1, len(own))
            self.assertEqual(15, own[0]['timeout'])
            self.assertTrue(own[0]['command'].endswith(f'--kit {self.kit} --host {host}'))
            # Codex lists hooks for trust review by label; Claude gets none.
            self.assertEqual('AI Factory dashboard reminder' if host == 'codex' else None, own[0].get('statusMessage'))
            self.assertEqual(json.loads(self.before[path]), self.without_own(path))  # everything else kept, same order
        stops = json.loads(self.settings.read_text())['hooks']['Stop']
        self.assertIn('owner-stop', json.dumps(stops[-2]))                     # appended after existing hooks
        self.assertEqual(0o600, self.record.stat().st_mode & 0o777)
        self.assertNotIn('trust', self.codex.read_text())
        after = {p: p.read_bytes() for p in (self.settings, self.codex, self.record)}
        again = self.dash('--apply')
        self.assertEqual('NOOP', again['status'], again)
        self.assertEqual({'claude': 'registered', 'codex': 'registered'}, {h: v['hook'] for h, v in again['reminder']['hosts'].items()})
        self.assertEqual(after, {p: p.read_bytes() for p in after})
        # The capture registration's own pin (its hook + the permissions section) is unchanged by the reminder.
        cc = load('reminder_connect_capture', self.cf.pkg / 'tools/connect-capture.py')
        raw = self.settings.read_bytes()
        self.assertTrue(cc.own_hook_present(raw, cc.command(cc.validate_spec(self.cf.spec))))
        self.assertEqual(cc.permissions_digest(self.before[self.settings]), cc.permissions_digest(raw))

    def test_5_owner_edits_elsewhere_keep_noop_and_bytes(self):
        self.dash('--apply')
        doc = json.loads(self.settings.read_text()); doc['model'] = 'changed-by-owner'
        raw = json.dumps(doc, indent=4).encode(); self.settings.write_bytes(raw)
        self.assertEqual('NOOP', self.dash('--apply')['status'])
        self.assertEqual(raw, self.settings.read_bytes())

    def test_5_remove_restores_owner_content(self):
        self.codex.unlink(); self.before.pop(self.codex)
        self.dash('--apply')
        self.assertEqual(1, len(self.own(self.codex)))
        out = self.dash('--no-reminder', '--apply')
        self.assertEqual('APPLIED', out['status'], out)
        self.assertEqual(json.loads(self.before[self.settings]), json.loads(self.settings.read_text()))
        self.assertFalse(self.codex.exists())                                 # created by the kit, removed with it
        self.assertFalse(self.record.exists())
        self.assertEqual('NOOP', self.dash('--no-reminder', '--apply')['status'])

    def test_5_drift_and_collision_block(self):
        self.dash('--apply')
        doc = json.loads(self.settings.read_text())
        doc['permissions']['allow'].append('Bash(rm:*)'); self.settings.write_bytes(k.encode(doc))
        self.assertIn('permissions', self.dash('--apply')['reason'])
        self.assertEqual('APPLIED', self.dash('--no-reminder', '--apply')['status'])   # removal stays possible
        self.assertEqual([], self.own(self.settings))
        doc = json.loads(self.codex.read_text())
        doc['hooks']['Stop'].append({'hooks': [P.reminder_handler(P.reminder_command(self.kit, 'codex'))]})
        self.codex.write_text(json.dumps(doc))
        self.assertIn('did not register', self.dash('--apply')['reason'])

    def test_5_changed_own_hook_blocks(self):
        self.dash('--apply')
        doc = json.loads(self.settings.read_text())
        for g in doc['hooks']['Stop']:
            for h in g['hooks']:
                if P.REMINDER in h['command']: h['timeout'] = 99
        self.settings.write_bytes(k.encode(doc))
        self.assertIn('was changed', self.dash('--apply')['reason'])

    @native_trust
    def test_reminder_defaults_to_approved_selector(self):
        python = self.repair_python()
        pin = {**k.interpreter_identity(python), 'approved_at': 'fixture'}
        k.atomic(self.kit / k.STATE / 'host.json', k.encode({'schema': 1, 'python': pin}))
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        for path in (self.settings, self.codex):
            self.assertEqual(python, shlex.split(self.own(path)[0]['command'])[0])
        out = self.dash('--python', str(Path(sys.executable).resolve()), '--apply')
        self.assertEqual('BLOCKED', out['status'])
        self.assertIn('differs', out['reason'])

    def test_pending_restore_before_refused_pinned_write(self):
        python = str(Path(sys.executable).resolve())
        pin = {'path': python, 'resolved': python, 'sha256': '0' * 64, 'approved_at': 'fixture'}
        P.FAULT = ('before-clear', T.Killed())
        with self.assertRaises(T.Killed): self.dash('--apply')
        P.FAULT = None
        marker = self.kit / k.STATE / P.MARKER
        self.assertTrue(marker.exists())
        k.atomic(self.kit / k.STATE / 'host.json', k.encode({'schema': 1, 'python': pin}))
        out = self.dash('--apply')
        self.assertEqual('BLOCKED', out['status'])
        self.assertIn('interpreter changed', out['reason'])
        self.assertFalse(marker.exists())
        self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})
        self.assertFalse(self.record.exists())

    def drift(self):
        python = shlex.split(self.own(self.settings)[0]['command'])[0]
        pin = {'path': python, 'resolved': str(Path(python).resolve()), 'sha256': '0' * 64, 'approved_at': 'fixture'}
        k.atomic(self.kit / k.STATE / 'host.json', k.encode({'schema': 1, 'python': pin}))

    def test_config_only_change_with_unchanged_reminders_succeeds_under_drift(self):
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        self.drift()
        hooks = {p: p.read_bytes() for p in (self.settings, self.codex, self.record)}
        cfg = dict(P.DB.build_config(None), feed=str(self.cf.base / 'other-feed'))
        with patch.object(P.DB, 'build_config', return_value=cfg):
            self.assertTrue(self.dash()['status'].startswith('PLANNED'))
            self.assertEqual('APPLIED', self.dash('--apply')['status'])
        self.assertEqual(hooks, {p: p.read_bytes() for p in hooks})
        self.assertEqual(cfg, json.loads((self.kit / k.STATE / P.DB.CONFIG).read_bytes()))

    def test_actual_reminder_write_is_refused_under_drift(self):
        hidden = self.codex.parent.with_name('codex-hidden'); self.codex.parent.rename(hidden)
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        hidden.rename(self.codex.parent)
        self.drift()
        files = {p: p.read_bytes() for p in (self.settings, self.codex, self.record)}
        for extra in ((), ('--apply',)):
            out = self.dash(*extra)
            self.assertEqual('BLOCKED', out['status'])
            self.assertIn('interpreter changed', out['reason'])
        self.assertEqual(files, {p: p.read_bytes() for p in files})

    @native_trust
    def test_reminder_record_cannot_republish_an_unapproved_retained_command(self):
        python = self.cf.spec['python']
        self.cf.approve(python)
        hidden = self.codex.parent.with_name('codex-hidden'); self.codex.parent.rename(hidden)
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        self.assertEqual(['claude'], [h['host'] for h in P.private_json(self.record)['hooks']])
        hidden.rename(self.codex.parent)
        replacement = self.repair_python()
        self.cf.approve(replacement)
        hidden = self.settings.parent.with_name('claude-hidden')
        for claude_present in (True, False):
            if not claude_present:
                self.settings.parent.rename(hidden)
            try:
                before = self.cf.snapshot()
                for extra in ((), ('--apply',)):
                    with self.subTest(claude_present=claude_present, apply=bool(extra)):
                        out = self.dash(*extra)
                        self.assertEqual('BLOCKED', out['status'], out)
                        self.assertIn('interpreter differs', out['reason'])
                        self.assertIn('--no-reminder --apply', out['reason'])
                        self.assertIn('--python', out['reason'])
                        self.assertEqual(before, self.cf.snapshot())
            finally:
                if not claude_present:
                    hidden.rename(self.settings.parent)
        self.assertEqual('APPLIED', self.dash('--no-reminder', '--apply')['status'])
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        for path in (self.settings, self.codex):
            self.assertEqual(replacement, shlex.split(self.own(path)[0]['command'])[0])

    def test_reminder_write_rechecks_pin_under_lock(self):
        hidden = self.codex.parent.with_name('codex-hidden'); self.codex.parent.rename(hidden)
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        hidden.rename(self.codex.parent)
        files = {p: p.read_bytes() for p in (self.settings, self.codex, self.record)}
        plan = P.reminder_plan

        def drifting(*a):
            result = plan(*a); self.drift(); return result  # Drift after planning, before the operation lock.
        with patch.object(P, 'reminder_plan', side_effect=drifting):
            out = self.dash('--apply')
        self.assertEqual('BLOCKED', out['status'])
        self.assertIn('interpreter changed', out['reason'])
        self.assertEqual(files, {p: p.read_bytes() for p in files})

    def test_failed_write_restores_every_file(self):
        P.FAULT = ('before-reminder-record', RuntimeError('fault'))
        with self.assertRaises(RuntimeError): self.dash('--apply')
        P.FAULT = None
        self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})
        self.assertFalse(self.record.exists())
        self.assertFalse((self.kit / k.STATE / 'dashboard.json').exists())

    def repair_python(self):
        # Use the same trusted executable through another spelling.
        link = self.cf.private / 'reminder-python'
        link.symlink_to(Path(sys.executable).resolve())
        trust_link(link)
        return str(link)

    @native_trust
    def test_python_repair_dry_run_preserves_all_files(self):
        self.dash('--apply')
        python = self.repair_python()
        self.assertNotEqual(self.own(self.settings)[0]['command'],
                            P.reminder_command(self.kit, 'claude', python))
        before = self.cf.snapshot()
        out = self.dash('--python', python)
        self.assertTrue(out['status'].startswith('PLANNED'), out)
        self.assertEqual(before, self.cf.snapshot())

    @native_trust
    def test_python_undo_dry_run_preserves_all_files(self):
        self.dash('--apply')
        out = self.dash('--python', self.repair_python(), '--apply')
        self.assertEqual('APPLIED', out['status'], out)
        op = out['op']
        receipt = self.kit / k.STATE / P.BACKUPS / op / 'op.json'
        self.assertEqual('APPLIED', P.private_json(receipt)['status'])
        self.assertFalse((self.kit / k.STATE / P.MARKER).exists())
        before = self.cf.snapshot()
        out = self.ok('dashboard', '--python-undo', op)
        self.assertTrue(out['status'].startswith('PLANNED'), out)
        self.assertEqual(before, self.cf.snapshot())

    @native_trust
    def test_python_undo_requires_approved_prior_interpreter(self):
        python = self.cf.spec['python']
        self.cf.approve(python)
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        paths = (self.settings, self.codex, self.record)
        original = self.snapshot(*paths)
        replacement = self.repair_python()
        self.cf.approve(replacement)
        repair = self.dash('--python', replacement, '--apply')
        self.assertEqual('APPLIED', repair['status'])
        for path in paths[:2]:
            self.assertEqual(replacement, shlex.split(self.own(path)[0]['command'])[0])
        before = self.cf.snapshot()
        for flags in ((), ('--apply',)):
            out = self.blocked('dashboard', '--python-undo', repair['op'], *flags)
            self.assertIn('interpreter differs', out['reason'])
            self.assertEqual(before, self.cf.snapshot())
        self.cf.approve(python)
        self.assertEqual('APPLIED', self.ok('dashboard', '--python-undo', repair['op'], '--apply')['status'])
        self.assertEqual(original, self.snapshot(*paths))

    @native_trust
    def test_python_repair_exact_undo_and_noop(self):
        self.dash('--apply')
        python = self.repair_python()
        expected = {}
        for path, host in ((self.settings, 'claude'), (self.codex, 'codex')):
            raw = json.dumps(json.loads(path.read_bytes()), indent=4, ensure_ascii=False).encode()
            raw = raw.replace(b'\n', b'\r\n') + b'\n\n'
            path.write_bytes(raw)
            old = json.dumps(self.own(path)[0]['command'], ensure_ascii=False).encode()
            new = json.dumps(P.reminder_command(self.kit, host, python), ensure_ascii=False).encode()
            self.assertEqual(1, raw.count(old))
            self.assertNotEqual(old, new)
            expected[path] = raw.replace(old, new, 1)
        paths = (self.settings, self.codex, self.record, self.kit / k.STATE / P.DB.CONFIG)
        before = self.snapshot(*paths)
        out = self.dash('--python', python, '--apply')
        self.assertEqual('APPLIED', out['status'], out)
        self.assertEqual(expected, {path: path.read_bytes() for path in expected})
        self.assertEqual('NOOP', self.dash('--python', python, '--apply')['status'])
        self.assertEqual('NOOP', self.dash('--apply')['status'])
        self.assertTrue(self.settings.read_bytes().endswith(b'\n\n'))
        self.assertEqual('APPLIED', self.ok('dashboard', '--python-undo', out['op'], '--apply')['status'])
        self.assertEqual(before, self.snapshot(*paths))

    def check_python_repair_size(self, host, size):
        self.dash('--apply')
        python = self.repair_python()
        path = {'claude': self.settings, 'codex': self.codex}[host]
        raw = path.read_bytes()
        old = json.dumps(self.own(path)[0]['command'], ensure_ascii=False).encode()
        new = json.dumps(P.reminder_command(self.kit, host, python), ensure_ascii=False).encode()
        self.assertEqual(1, raw.count(old))
        self.assertGreater(len(new), len(old))
        padding = size - len(raw) - (len(new) - len(old))
        self.assertGreater(padding, 0)
        raw += b' ' * padding
        self.assertLessEqual(len(raw), k.MAX)
        path.write_bytes(raw)
        expected = raw.replace(old, new, 1)
        self.assertEqual(size, len(expected))
        marker = self.kit / k.STATE / P.MARKER
        before = self.cf.snapshot()
        if size > k.MAX:
            for flags in ((), ('--apply',)):
                with self.subTest(flags=flags):
                    with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                            patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
                        out = self.dash('--python', python, *flags)
                        self.assertEqual('BLOCKED', out['status'], out)
                        self.assertIn('oversized reminder repair replacement', out['reason'])
                        atomic.assert_not_called()
                        write.assert_not_called()
                    self.assertFalse(marker.exists())
                    self.assertEqual(before, self.cf.snapshot())
        else:
            paths = (self.settings, self.codex, self.record, self.kit / k.STATE / P.DB.CONFIG)
            original = {item: k.signature(item) for item in paths}
            self.assertTrue(self.dash('--python', python)['status'].startswith('PLANNED'))
            self.assertEqual(before, self.cf.snapshot())
            out = self.dash('--python', python, '--apply')
            self.assertEqual('APPLIED', out['status'], out)
            self.assertEqual(expected, path.read_bytes())
            self.assertFalse(marker.exists())
            self.assertEqual('APPLIED', self.ok('dashboard', '--python-undo', out['op'], '--apply')['status'])
            self.assertEqual(original, {item: k.signature(item) for item in paths})
            self.assertEqual(raw, path.read_bytes())
            self.assertFalse(marker.exists())

    @native_trust
    def test_claude_python_repair_at_size_limit(self):
        self.check_python_repair_size('claude', k.MAX)

    @native_trust
    def test_codex_python_repair_at_size_limit(self):
        self.check_python_repair_size('codex', k.MAX)

    @native_trust
    def test_claude_python_repair_over_size_limit(self):
        self.check_python_repair_size('claude', k.MAX + 1)

    @native_trust
    def test_codex_python_repair_over_size_limit(self):
        self.check_python_repair_size('codex', k.MAX + 1)

    @native_trust
    def test_python_repair_collision_and_missing_host_no_writes(self):
        self.dash('--apply')
        python = self.repair_python()
        original = self.codex.read_bytes()
        doc = json.loads(original)
        doc['hooks']['SessionStart'] = [{'hooks': [P.reminder_handler(P.reminder_command(self.kit, 'claude', python))]}]
        self.codex.write_bytes(k.encode(doc))
        before = self.cf.snapshot()
        self.assertIn('already present', self.dash('--python', python, '--apply')['reason'])
        self.assertEqual(before, self.cf.snapshot())
        self.codex.unlink()
        before = self.cf.snapshot()
        self.assertEqual('BLOCKED', self.dash('--python', python, '--apply')['status'])
        self.assertEqual(before, self.cf.snapshot())

    @native_trust
    def test_python_repair_codex_command_collision_in_claude(self):
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        python = self.repair_python()
        doc = json.loads(self.settings.read_bytes())
        doc['hooks']['PreToolUse'].append({'hooks': [P.reminder_handler(
            P.reminder_command(self.kit, 'codex', python))]})
        self.settings.write_bytes(k.encode(doc))
        before = self.cf.snapshot()
        for extra in ((), ('--apply',)):
            with self.subTest(apply=bool(extra)):
                out = self.dash('--python', python, *extra)
                self.assertEqual(before, self.cf.snapshot())
                self.assertEqual('BLOCKED', out['status'], out)
                self.assertIn('already present', out['reason'])

    @native_trust
    def test_python_repair_refuses_single_registered_host(self):
        codex = self.codex.read_bytes()
        self.codex.unlink()
        self.codex.parent.rmdir()
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        self.assertEqual(['claude'], [h['host'] for h in P.private_json(self.record)['hooks']])
        self.codex.parent.mkdir()
        self.codex.write_bytes(codex)
        python = self.repair_python()
        before = self.cf.snapshot()
        for extra in ((), ('--apply',)):
            with self.subTest(apply=bool(extra)):
                out = self.dash('--python', python, *extra)
                self.assertEqual(before, self.cf.snapshot())
                self.assertEqual('BLOCKED', out['status'], out)
                self.assertIn('both recorded hosts', out['reason'])

    @native_trust
    def test_python_repair_foreign_edits_block_recovery_and_undo(self):
        self.dash('--apply')
        python = self.repair_python()
        P.FAULT = ('before-reminder-record', T.Killed())
        with self.assertRaises(T.Killed):
            self.dash('--python', python, '--apply')
        P.FAULT = None
        after = self.settings.read_bytes()
        self.settings.write_bytes(after + b' ')
        before = self.cf.snapshot()
        self.blocked('migrate', '--apply')
        self.assertEqual(before, self.cf.snapshot())
        self.settings.write_bytes(after)
        op = P.private_json(self.kit / k.STATE / P.MARKER)['op']
        self.ok('dashboard', '--python-undo', op, '--apply')
        out = self.dash('--python', python, '--apply')
        self.assertEqual('APPLIED', out['status'], out)
        self.codex.write_bytes(self.codex.read_bytes() + b' ')
        before = self.cf.snapshot()
        self.blocked('dashboard', '--python-undo', out['op'], '--apply')
        self.assertEqual(before, self.cf.snapshot())

    @native_trust
    def test_python_repair_home_binding_and_registration_drift(self):
        self.dash('--apply')
        python = self.repair_python()
        owner = self.home / P.HOME_OWNER
        owner.parent.mkdir(parents=True, exist_ok=True)
        original = self.snapshot(owner)
        k.atomic(owner, k.encode({'schema': 1, 'root': str(self.cf.base / 'other-kit')}))
        before = self.cf.snapshot()
        self.assertIn('home already bound', self.dash('--python', python, '--apply')['reason'])
        self.assertEqual(before, self.cf.snapshot())
        if original[str(owner)] is None:
            owner.unlink()
        else:
            k.atomic(owner, original[str(owner)])
        reg = self.kit / k.STATE / P.CAPTURE_REG
        raw = reg.read_bytes()
        doc = P.strict(raw)
        doc['spec']['home'] = str(self.cf.base / 'other-home')
        k.atomic(reg, k.encode(doc))
        before = self.cf.snapshot()
        self.assertIn('registrations name', self.dash('--python', python, '--apply')['reason'])
        self.assertEqual(before, self.cf.snapshot())
        k.atomic(reg, raw)

    @native_trust
    def test_python_undo_and_recovery_refuse_home_drift(self):
        self.dash('--apply')
        python = self.repair_python()
        owner = self.home / P.HOME_OWNER
        owner.parent.mkdir(parents=True, exist_ok=True)
        reg = self.kit / k.STATE / P.CAPTURE_REG
        marker = self.kit / k.STATE / P.MARKER
        for interrupted in (False, True):
            if interrupted:
                P.FAULT = ('before-reminder-record', T.Killed())
                with self.assertRaises(T.Killed):
                    self.dash('--python', python, '--apply')
                P.FAULT = None
                op = P.private_json(marker)['op']
            else:
                out = self.dash('--python', python, '--apply')
                self.assertEqual('APPLIED', out['status'], out)
                op = out['op']
            for path, reason in ((owner, 'home already bound'), (reg, 'registrations name')):
                with self.subTest(interrupted=interrupted, drift=path.name):
                    original = self.snapshot(path)[str(path)]
                    if path == owner:
                        doc = {'schema': 1, 'root': str(self.cf.base / 'other-kit')}
                    else:
                        doc = P.strict(original)
                        doc['spec']['home'] = str(self.cf.base / 'other-home')
                    k.atomic(path, k.encode(doc))
                    before = self.cf.snapshot()
                    commands = [('dashboard', '--python-undo', op, '--apply')]
                    if interrupted:
                        commands.append(('migrate', '--apply'))
                    for command in commands:
                        with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
                            self.assertIn(reason, self.blocked(*command)['reason'])
                            atomic.assert_not_called()
                            write.assert_not_called()
                        self.assertEqual(before, self.cf.snapshot())
                        self.assertEqual(interrupted, marker.exists())
                    if original is None:
                        path.unlink()
                    else:
                        k.atomic(path, original)
            self.ok('dashboard', '--python-undo', op, '--apply')

    @native_trust
    def test_python_repair_config_and_permission_drift(self):
        self.dash('--apply')
        python = self.repair_python()
        cfg = self.kit / k.STATE / P.DB.CONFIG
        original = cfg.read_bytes()
        k.atomic(cfg, k.encode({**P.strict(original), 'source': 'different'}))
        before = self.cf.snapshot()
        self.assertIn('unchanged saved configuration', self.dash('--python', python, '--apply')['reason'])
        self.assertEqual(before, self.cf.snapshot())
        k.atomic(cfg, original)
        doc = P.strict(self.settings.read_bytes())
        doc['permissions']['allow'].append('Read')
        k.atomic(self.settings, k.encode(doc))
        before = self.cf.snapshot()
        self.assertIn('permissions changed', self.dash('--python', python, '--apply')['reason'])
        self.assertEqual(before, self.cf.snapshot())

    @native_trust
    def test_python_repair_rechecks_under_lock(self):
        self.dash('--apply')
        python = self.repair_python()
        operation = P.operation
        owner = self.home / P.HOME_OWNER
        owner.parent.mkdir(parents=True, exist_ok=True)
        cfg = self.kit / k.STATE / P.DB.CONFIG
        reg = self.kit / k.STATE / P.CAPTURE_REG
        for fault in ('owner', 'registration', 'baseline', 'interpreter'):
            with self.subTest(fault=fault):
                original = self.snapshot(owner, reg, cfg)
                observed = None
                @contextmanager
                def drift(*args):
                    nonlocal observed
                    with operation(*args):
                        if fault == 'owner':
                            k.atomic(owner, k.encode({'schema': 1, 'root': str(self.cf.base / 'other-kit')}))
                        elif fault == 'registration':
                            doc = P.strict(reg.read_bytes())
                            doc['spec']['home'] = str(self.cf.base / 'other-home')
                            k.atomic(reg, k.encode(doc))
                        elif fault == 'baseline':
                            k.atomic(cfg, cfg.read_bytes() + b' ')
                        else:
                            spoil_link(python)
                        observed = self.cf.snapshot()
                        yield
                with patch.object(P, 'operation', drift):
                    self.assertEqual('BLOCKED', self.dash('--python', python, '--apply')['status'])
                self.assertEqual(observed, self.cf.snapshot())
                for path in (owner, reg, cfg):
                    if original[str(path)] is None:
                        if path.exists():
                            path.unlink()
                    else:
                        k.atomic(path, original[str(path)])
                restore_link(python)

    @native_trust
    def test_python_undo_refuses_changed_old_interpreter(self):
        self.dash('--apply')
        python = self.repair_python()
        out = self.dash('--python', python, '--apply')
        self.assertEqual('APPLIED', out['status'], out)
        signature = P.A.trust.interpreter_signature
        def changed(path):
            identity = signature(path)
            if path != python:
                identity['sha256'] = 'changed'
            return identity
        before = self.cf.snapshot()
        with patch.object(P.A.trust, 'interpreter_signature', changed):
            self.assertIn('interpreter identity changed', self.blocked('dashboard', '--python-undo', out['op'], '--apply')['reason'])
        self.assertEqual(before, self.cf.snapshot())

    def check_python_recovery_refuses_changed_old_interpreter(self, synchronous):
        self.dash('--apply')
        python = self.repair_python()
        marker = self.kit / k.STATE / P.MARKER
        paths = (self.settings, self.codex, self.record)
        original = self.snapshot(*paths)
        signature = P.A.trust.interpreter_signature
        checkpoint = P.checkpoint
        cut = None

        def changed(path):
            identity = signature(path)
            if cut is not None and path != python:
                identity['sha256'] = 'changed'
            return identity

        def interrupt(name):
            nonlocal cut
            if name == 'before-reminder-record':
                cut = self.cf.snapshot()
                if synchronous:
                    raise ValueError('fixture synchronous failure')
                raise T.Killed()
            checkpoint(name)

        with patch.object(P.A.trust, 'interpreter_signature', changed):
            with patch.object(P, 'checkpoint', interrupt):
                if synchronous:
                    out = self.dash('--python', python, '--apply')
                else:
                    with self.assertRaises(T.Killed):
                        self.dash('--python', python, '--apply')
            if not synchronous:
                out = self.run_cli('migrate', '--apply')
            self.assertEqual('BLOCKED', out['status'], out)
            self.assertIn('interpreter identity changed', out['reason'])
            self.assertIsNotNone(cut)
            self.assertEqual(cut, self.cf.snapshot())
            self.assertTrue(marker.exists())
            self.assertNotEqual(original, self.snapshot(*paths))
        self.ok('migrate', '--apply')
        self.assertFalse(marker.exists())
        self.assertEqual(original, self.snapshot(*paths))

    @native_trust
    def test_python_generic_recovery_refuses_changed_old_interpreter(self):
        self.check_python_recovery_refuses_changed_old_interpreter(synchronous=False)

    @native_trust
    def test_python_synchronous_recovery_refuses_changed_old_interpreter(self):
        self.check_python_recovery_refuses_changed_old_interpreter(synchronous=True)

    @native_trust
    def test_python_repair_synchronous_foreign_edit_preserved(self):
        self.dash('--apply')
        python = self.repair_python()
        checkpoint = P.checkpoint
        foreign = None
        def drift(name):
            nonlocal foreign
            if name == 'before-reminder-record':
                foreign = self.settings.read_bytes() + b' '
                self.settings.write_bytes(foreign)
                raise RuntimeError('fixture synchronous failure')
            checkpoint(name)
        with patch.object(P, 'checkpoint', drift):
            self.assertIn('foreign edit', self.dash('--python', python, '--apply')['reason'])
        self.assertEqual(foreign, self.settings.read_bytes())
        self.assertTrue((self.kit / k.STATE / P.MARKER).exists())

    @native_trust
    def test_python_repair_wrong_kind_blocks_generic_recovery(self):
        self.dash('--apply')
        python = self.repair_python()
        marker = self.kit / k.STATE / P.MARKER
        P.FAULT = ('before-reminder-record', T.Killed())
        with self.assertRaises(T.Killed):
            self.dash('--python', python, '--apply')
        P.FAULT = None
        op = P.private_json(marker)['op']
        receipt = self.kit / k.STATE / P.BACKUPS / op / 'op.json'
        original = receipt.read_bytes()
        record = P.strict(original)
        record['command'] = 'dashboard'
        k.atomic(receipt, k.encode(record))
        after = self.settings.read_bytes()
        self.settings.write_bytes(after + b' ')
        before = self.cf.snapshot()
        with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            out = self.run_cli('migrate', '--apply')
            self.assertEqual(before, self.cf.snapshot())
            self.assertTrue(marker.exists())
            self.assertEqual('BLOCKED', out['status'], out)
            atomic.assert_not_called()
            write.assert_not_called()
        k.atomic(receipt, original)
        self.settings.write_bytes(after)
        self.ok('dashboard', '--python-undo', op, '--apply')
        self.assertFalse(marker.exists())

    @native_trust
    def test_python_repair_wrong_kind_blocks_synchronous_recovery(self):
        self.dash('--apply')
        python = self.repair_python()
        marker = self.kit / k.STATE / P.MARKER
        checkpoint = P.checkpoint
        before = None

        def drift(name):
            nonlocal before
            if name == 'before-reminder-record':
                op = P.private_json(marker)['op']
                receipt = self.kit / k.STATE / P.BACKUPS / op / 'op.json'
                record = P.private_json(receipt)
                record['command'] = 'dashboard'
                k.atomic(receipt, k.encode(record))
                self.settings.write_bytes(self.settings.read_bytes() + b' ')
                before = self.cf.snapshot()
                raise ValueError('fixture synchronous failure')
            checkpoint(name)

        with patch.object(P, 'checkpoint', drift):
            out = self.dash('--python', python, '--apply')
        self.assertIsNotNone(before)
        self.assertEqual(before, self.cf.snapshot())
        self.assertTrue(marker.exists())
        self.assertEqual('BLOCKED', out['status'], out)

    def check_python_undo_mode_conflicts(self, pending):
        self.dash('--apply')
        python = self.repair_python()
        marker = self.kit / k.STATE / P.MARKER
        paths = (self.settings, self.codex, self.record, self.kit / k.STATE / P.DB.CONFIG)
        baseline = {p: k.signature(p) for p in paths}
        if pending:
            P.FAULT = ('before-clear', T.Killed())
            with self.assertRaises(T.Killed):
                self.dash('--python', python, '--apply')
            P.FAULT = None
            op = P.private_json(marker)['op']
        else:
            out = self.dash('--python', python, '--apply')
            self.assertEqual('APPLIED', out['status'], out)
            op = out['op']
        receipt = self.kit / k.STATE / P.BACKUPS / op / 'op.json'
        original = receipt.read_bytes()
        for path in (self.record, self.settings, self.codex, paths[-1]):
            record = P.strict(original)
            row = next(f for f in record['files'] if f['path'] == str(path))
            row['before']['mode'] ^= 0o040
            k.atomic(receipt, k.encode(record))
            before = self.cf.snapshot()
            commands = [('dashboard', '--python-undo', op), ('dashboard', '--python-undo', op, '--apply')]
            if pending:
                commands.insert(0, ('migrate', '--apply'))
            for command in commands:
                with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                        patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
                    out = self.run_cli(*command)
                    self.assertEqual(before, self.cf.snapshot(), (path, command))
                    self.assertEqual(pending, marker.exists())
                    self.assertEqual('BLOCKED', out['status'], out)
                    atomic.assert_not_called()
                    write.assert_not_called()
            k.atomic(receipt, original)
        self.assertEqual('APPLIED', self.ok('dashboard', '--python-undo', op, '--apply')['status'])
        self.assertEqual(baseline, {p: k.signature(p) for p in paths})
        self.assertEqual('UNDONE', P.private_json(receipt)['status'])
        self.assertFalse(marker.exists())
        self.assertEqual('NOOP', self.dash()['status'])

    @native_trust
    def test_python_completed_undo_refuses_mode_conflicts(self):
        self.check_python_undo_mode_conflicts(pending=False)

    @native_trust
    def test_python_pending_recovery_refuses_mode_conflicts(self):
        self.check_python_undo_mode_conflicts(pending=True)

    @native_trust
    def test_python_repair_checks_full_after_set(self):
        self.dash('--apply')
        python = self.repair_python()
        write = k.guarded_write
        foreign = None
        def drift(path, *args):
            nonlocal foreign
            write(path, *args)
            if path == self.record:
                foreign = self.settings.read_bytes() + b' '
                self.settings.write_bytes(foreign)
        with patch.object(k, 'guarded_write', drift):
            self.assertIn('foreign edit', self.dash('--python', python, '--apply')['reason'])
        self.assertEqual(foreign, self.settings.read_bytes())
        self.assertTrue((self.kit / k.STATE / P.MARKER).exists())

    @native_trust
    def test_python_undo_refuses_unrelated_pending_operation(self):
        self.cf.project_list()
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        repair = self.dash('--python', self.repair_python(), '--apply')
        self.assertEqual('APPLIED', repair['status'], repair)
        original_list = self.list_path.read_bytes()
        P.FAULT = ('before-clear', T.Killed())
        with self.assertRaises(T.Killed):
            self.ok('group', '--project', str(self.cf.project), '--group', 'pending', '--apply')
        P.FAULT = None
        marker = self.kit / k.STATE / P.MARKER
        pending = P.private_json(marker)['op']
        self.assertNotEqual(repair['op'], pending)
        self.assertEqual('group', P.private_json(self.kit / k.STATE / P.BACKUPS / pending / 'op.json')['command'])
        self.assertNotEqual(original_list, self.list_path.read_bytes())
        before = self.cf.snapshot()
        out = self.run_cli('dashboard', '--python-undo', repair['op'], '--apply')
        self.assertEqual(before, self.cf.snapshot())
        self.assertEqual({'op': pending}, P.private_json(marker))
        self.assertEqual('BLOCKED', out['status'], out)
        self.assertIn('another project operation is pending', out['reason'])

    @native_trust
    def test_python_undo_retained_after_ordinary_commits(self):
        self.cf.project_list()
        self.assertEqual('APPLIED', self.dash('--apply')['status'])
        paths = (self.settings, self.codex, self.record, self.kit / k.STATE / P.DB.CONFIG)
        before = self.snapshot(*paths)
        repair = self.dash('--python', self.repair_python(), '--apply')
        self.assertEqual('APPLIED', repair['status'], repair)
        backups = self.kit / k.STATE / P.BACKUPS
        receipt = backups / repair['op'] / 'op.json'
        saved = self.snapshot(*receipt.parent.iterdir())
        ordinary_ops = []
        for number in range(P.KEEP_BACKUPS + 1):
            out = self.ok('group', '--project', str(self.cf.project), '--group', f'group-{number}', '--apply')
            self.assertEqual('APPLIED', out['status'], out)
            ordinary_ops.append(out['op'])
        self.assertFalse((backups / ordinary_ops[0]).exists())  # pruning actually ran
        self.assertEqual(saved, self.snapshot(*(Path(path) for path in saved)))
        self.assertEqual('APPLIED', P.private_json(receipt)['status'])
        final_list = self.list_path.read_bytes()
        self.assertEqual('APPLIED', self.ok('dashboard', '--python-undo', repair['op'], '--apply')['status'])
        self.assertEqual(before, self.snapshot(*paths))
        self.assertEqual(final_list, self.list_path.read_bytes())

    @native_trust
    def test_python_undo_requires_completed_operation(self):
        self.dash('--apply')
        out = self.dash('--python', self.repair_python(), '--apply')
        self.assertEqual('APPLIED', out['status'], out)
        receipt = self.kit / k.STATE / P.BACKUPS / out['op'] / 'op.json'
        record = P.private_json(receipt)
        # A prepared orphan with coincidentally matching after bytes is not a completed operation.
        record['status'] = 'PREPARED'
        k.atomic(receipt, k.encode(record))
        before = self.cf.snapshot()
        self.assertIn('no completed operation', self.blocked('dashboard', '--python-undo', out['op'], '--apply')['reason'])
        self.assertEqual(before, self.cf.snapshot())

    @native_trust
    def test_python_undo_empty_id_refuses_setup_and_pending_recovery(self):
        self.dash('--apply')
        python = self.repair_python()
        marker = self.kit / k.STATE / P.MARKER
        for interrupted in (False, True):
            if interrupted:
                P.FAULT = ('before-reminder-record', T.Killed())
                with self.assertRaises(T.Killed):
                    self.dash('--python', python, '--apply')
                P.FAULT = None
            before = self.cf.snapshot()
            with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                    patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
                for args in ((), ('--source', 'x', '--projects', 'x', '--feed', 'x', '--no-reminder')):
                    with self.subTest(interrupted=interrupted, setup=bool(args)):
                        out = self.blocked('dashboard', '--python-undo', '', '--apply', *args)
                        self.assertIn('invalid dashboard repair operation id', out['reason'])
                atomic.assert_not_called()
                write.assert_not_called()
            self.assertEqual(before, self.cf.snapshot())
            self.assertEqual(interrupted, marker.exists())

    @native_trust
    def test_python_undo_incomplete_receipt_refuses_all_recovery(self):
        self.dash('--apply')
        python = self.repair_python()
        marker = self.kit / k.STATE / P.MARKER
        for interrupted in (False, True):
            if interrupted:
                P.FAULT = ('before-reminder-record', T.Killed())
                with self.assertRaises(T.Killed):
                    self.dash('--python', python, '--apply')
                P.FAULT = None
                op = P.private_json(marker)['op']
            else:
                out = self.dash('--python', python, '--apply')
                self.assertEqual('APPLIED', out['status'], out)
                op = out['op']
            receipt = self.kit / k.STATE / P.BACKUPS / op / 'op.json'
            original = receipt.read_bytes()
            for fault in ('claude', 'codex', 'registration', 'config', 'duplicate', 'interpreter', 'wrong interpreter'):
                with self.subTest(interrupted=interrupted, fault=fault):
                    record = P.strict(original)
                    paths = {'claude': self.settings, 'codex': self.codex, 'registration': self.record,
                             'config': self.kit / k.STATE / P.DB.CONFIG}
                    if fault in paths:
                        record['files'] = [f for f in record['files'] if f['path'] != str(paths[fault])]
                    elif fault == 'duplicate':
                        record['files'][-1] = record['files'][0]
                    elif fault == 'interpreter':
                        record['interpreters'].pop()
                    else:
                        record['interpreters'][0] = record['new_interpreter']
                    k.atomic(receipt, k.encode(record))
                    before = self.cf.snapshot()
                    commands = [('dashboard', '--python-undo', op, '--apply')]
                    if interrupted:
                        commands.append(('migrate', '--apply'))
                    for command in commands:
                        with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
                            self.assertIn('dashboard repair', self.blocked(*command)['reason'])
                            atomic.assert_not_called()
                            write.assert_not_called()
                        self.assertEqual(before, self.cf.snapshot())
                        self.assertEqual(interrupted, marker.exists())
            k.atomic(receipt, original)
            self.ok('dashboard', '--python-undo', op, '--apply')

    @native_trust
    def test_python_completed_undo_refuses_exact_before_hook(self):
        self.dash('--apply')
        original = self.codex.read_bytes()
        out = self.dash('--python', self.repair_python(), '--apply')
        self.assertEqual('APPLIED', out['status'], out)
        self.assertNotEqual(original, self.codex.read_bytes())
        self.codex.write_bytes(original)
        before = self.cf.snapshot()
        with patch.object(k, 'atomic', wraps=k.atomic) as atomic, \
                patch.object(k, 'guarded_write', wraps=k.guarded_write) as write:
            self.assertIn('foreign edit', self.blocked('dashboard', '--python-undo', out['op'], '--apply')['reason'])
            atomic.assert_not_called()
            write.assert_not_called()
        self.assertEqual(before, self.cf.snapshot())

    @native_trust
    def test_capture_dashboard_reverse_sequence(self):
        doc = json.loads(self.settings.read_bytes())
        doc.pop('permissions')  # restore the capture registration's original pin
        self.settings.write_bytes(k.encode(doc))
        self.dash('--apply')
        original = self.settings.read_bytes()
        link = self.cf.rebuild_spec()
        result = self.cf.rebuild_apply(self.cf.rebuild_plan())
        self.assertEqual('APPLIED', result['status'], result)
        rebuilt = self.settings.read_bytes()
        out = self.dash('--python', str(link), '--apply')
        self.assertEqual('APPLIED', out['status'], out)
        self.ok('dashboard', '--python-undo', out['op'], '--apply')
        self.assertEqual(rebuilt, self.settings.read_bytes())
        self.assertEqual('ROLLED_BACK', self.cf.rollback(result['transaction'])['status'])
        self.assertEqual(original, self.settings.read_bytes())

    def test_install_does_not_register(self):
        self.ok('migrate', '--apply')
        self.ok('install', '--project', str(self.project), '--no-capture', '--apply')
        self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})
        self.assertFalse(self.record.exists())


class NoNamedHome(T.Base):
    """Without a registration naming the home (and no --home), nothing outside the kit is written."""
    capture = False

    def test_skipped_with_note(self):
        projects = self.cf.base / 'p.json'; projects.write_text('[]')
        cfg = {'schema': 1, 'source': 'x', 'projects': str(projects), 'feed': 'x', 'go': '/example/go'}
        for name, value in (('build_config', lambda args: cfg), ('validate_projects', lambda c: {})):
            old = getattr(P.DB, name); setattr(P.DB, name, value); self.addCleanup(setattr, P.DB, name, old)
        out = self.run_cli('dashboard', '--source', 'x', '--projects', 'x', '--feed', 'x', '--apply')
        self.assertEqual('APPLIED', out['status'], out)
        self.assertEqual({}, out['reminder']['hosts'])
        self.assertIn('--home', out['reminder']['note'])
        self.assertFalse((self.kit / k.STATE / P.REMINDER_REG).exists())


if __name__ == '__main__':
    unittest.main()
