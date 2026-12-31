"""`bootstrap_host.py setup`: the preview and `--apply` (T52 phase 2, S8a).

The loop detects, runs the first listed action that is still needed and detects again. It keeps no state of its own:
truth is each tool's own receipt or pending file, so the same command continues after a stop anywhere. Every change goes
through the tool that owns it: the phase 1 steps, archive_init, `kit.py update --capture-spec`, `kit.py rollback` and
`kit.py project`.
"""
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace

sys.dont_write_bytecode = True

import archive_init
import bootstrap_host as host
import dashboard_init
import export_release
import host_detect as detect
import instruction_update
import kit
import projects

FOLDER = '.ai-factory-host'  # in the home: private, outside the kit and every managed folder
GOOD = ('PRESENT', 'EXTERNAL')
SETTLED = {'codex': 'WAITING_OWNER', 'worker': 'WAITING_OWNER'}  # the end of an action that leaves only a step of the owner
PHASE1 = {'kit': 'install', 'python pin': 'python', 'instructions': 'seed', 'skills': 'skills', 'routing': 'routing'}
CLOSE_SESSIONS = ('before --apply, close every running Claude Code and Codex session of this home, the one running setup included: '
                  'a session that writes its settings meanwhile stops the capture registration and its rollback')


class Stop(Exception):
    """The run ends here with this reason."""


def git(*args):
    """One read-only question about the clone, or None."""
    env = {'PATH': '/usr/bin:/bin', 'HOME': '/', 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
           'GIT_OPTIONAL_LOCKS': '0', 'GIT_TERMINAL_PROMPT': '0', 'GIT_NO_LAZY_FETCH': '1'}
    try:
        r = subprocess.run(['/usr/bin/git', '-C', str(detect.CLONE), *args], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def commit_of(manifest):
    """The oldest commit in the clone's history with these release-manifest.json bytes, or None."""
    if not os.path.lexists(detect.CLONE / '.git'):  # git would answer for a folder above the clone
        return None
    blob = hashlib.sha1(b'blob %d\0' % len(manifest) + manifest).hexdigest()
    found = git('log', '--format=%H', '--find-object=' + blob, 'HEAD', '--', 'release-manifest.json')
    return found.split()[-1] if found else None  # the last commit of the list brought these bytes in


def identities(root):
    """The clone, the installed release, and whether the clone's history holds the installed release."""
    manifest = (detect.CLONE / 'release-manifest.json').read_bytes()
    listed = json.loads(manifest)

    def content_of(folder, manifest):
        names = {str(kit.relative(f['path'])) for f in manifest['files']} | {'release-manifest.json', 'checksums.sha256'}
        return [(str(folder / name), host.sha256_file(detect.CLONE / folder / name)) for name in sorted(names)]

    content = content_of(Path(), listed)
    package = archive_init.storage_manifest()
    if package.is_file():
        content.extend(content_of(archive_init.STORAGE, kit.read_json(package)))
    checkout = os.path.lexists(detect.CLONE / '.git')
    clone = {'version': listed['version'], 'commit': (git('rev-parse', 'HEAD') if checkout else None) or 'unknown',
             'release': hashlib.sha256(manifest).hexdigest(), 'content': hashlib.sha256(json.dumps(content).encode()).hexdigest()}
    path = Path(root) / 'release-manifest.json'
    if not host.installed_components(root) or not path.exists():
        return {'clone': clone, 'installed': None, 'relation': 'no kit is installed'}
    raw = path.read_bytes()
    try:
        version = json.loads(raw)['version']
    except (ValueError, KeyError, TypeError):
        version = 'unreadable'
    installed = {'version': version, 'release': hashlib.sha256(raw).hexdigest()}
    if raw == manifest:
        relation = 'the installed release is the one of this clone'
    else:
        known = commit_of(raw)
        relation = 'the installed release is an ancestor of this clone' if known else (
            'the installed release is not in the history of this clone, or that is unknown: this clone may be older or a different line')
    return {'clone': clone, 'installed': installed, 'relation': relation}


def dashboard_pointer(folder):
    current = kit.regular(folder / 'AGENTS.local.md')
    return projects.connection().prior_dashboard(current.decode() if current else '')


class Setup:
    def __init__(self, a):
        self.a = a
        self.home, self.root = Path(os.path.abspath(a.home)), Path(os.path.abspath(a.kit))
        self.base = self.home / FOLDER
        self.package, self.spec, self.registration = (self.base / n for n in ('release', 'capture-spec.json', 'capture-registration'))
        self.kit = self.root / 'tools/kit.py'
        self.env = {'CODEX_HOME': str(self.home / '.codex')}
        self.text = detect.Text(self.home, self.root)
        self.docker = None
        self.checked = None  # project rows of the last kit command
        self.pointer_attempts = set()
        self.run_notes = []  # messages that must survive re-detection

    # --- what is needed ---

    def look(self):
        """Detect; sets the table, the actions still needed in their order and why nothing may run."""
        self.s = s = detect.Survey(self.home, self.root, self.a.project, self.a.context, self.a.capture, self.a.python,
                                   self.a.new_archive, self.a.archive_port)
        s.docker = self.docker
        self.table = s.run(defer_dashboard=True)
        self.docker = s.docker
        self.actions, self.reasons, self.left_out = [], [], []
        try:
            planned = self.plan()
        except Exception as exc:  # an unreadable record: its row says more; the table stays
            planned = False
            self.actions, self.reasons = [], ['nothing can run: ' + host.why(exc)]
        if self.a.no_dashboard:
            if any(a['kind'] == 'install' for a in self.actions):
                self.table['notes'].append('Projects added with --no-dashboard stay off an existing dashboard. To add a card, run '
                                           'kit.py project install --root KIT --project PATH --dashboard-id ID --apply, then run setup again.')
            s.add('dashboard', 'OFF', '--no-dashboard')
        else:
            installs = [(a['project'], str(a['folder'])) for a in self.actions if a['kind'] == 'install']
            s.guard('dashboard', s.dashboard, s.docker, installs)
            self.table['notes'] = [self.text(n) for n in s.notes]
            if planned:
                self.dashboard_actions()
            elif s.managed_dashboard:
                self.row('dashboard')['action'] = 'resolve the setup blockers first'
        for row in s.rows:
            if row['state'] in ('MISSING', 'OUTDATED', 'PARTIAL') and row['module'] in self.left_out:
                row['action'] = 'left out: see the reasons'
        return self.actions

    def row(self, module, project=None):
        name = None if project is None else self.text(project)
        found = [r for r in self.s.rows if r['module'] == module and r.get('project') == name]
        return found[0] if len(found) == 1 else {'state': 'CONFLICT', 'reason': 'no single row', 'action': ''}

    def state(self, module, project=None):
        return self.row(module, project)['state']

    def add(self, kind, what, modules, project=None, folder=None, target=None):
        self.actions.append({'kind': kind, 'modules': modules, 'what': what, 'folder': folder, 'project': project, 'target': target})
        for module in modules:
            row = self.row(module, project)
            if row['action'].startswith('waits for: '):
                row['action'] = 'after the actions listed before it'

    def plan(self):
        s = self.s
        if s.own_archive and s.own_archive['refused']:
            self.reasons.append('nothing can run: ' + s.own_archive['refused'])
            return
        if self.state('python pin') not in ('PRESENT', 'MISSING') or s.interpreter is None:
            self.reasons.append('no action before the Python is settled: ' + self.row('python pin')['reason'])
            return
        if host.inside_same(self.base, self.root) or host.inside_same(self.root, self.base):
            self.reasons.append('the kit folder overlaps ~/%s, which setup needs for itself' % FOLDER)
            return
        problem = self.base_problem()
        if problem:
            self.reasons.append(problem)
            return
        if s.unwritable:  # the run would stop at the registration, after the steps before it
            self.reasons.append('nothing can run: ' + s.unwritable)
            return
        if s.unfinished:
            self.add('rollback', 'roll back the interrupted capture registration %s' % s.unfinished, ['capture registration'])
        run = host.load_run(self.root)
        run = run if run is not None and host.open_run(run) else None
        restore = os.path.lexists(self.root / kit.STATE / projects.MARKER)
        if restore and run is None:
            self.restore()
        if not self.phase1_actions(run):
            self.actions = []
            return
        if restore and run is not None:
            self.restore()
        self.archive_actions()
        self.project_actions()
        return True

    def restore(self):
        self.add('restore', 'restore the interrupted project write from its backup', ['project list'])

    def phase1_actions(self, run):
        """One action for every phase 1 module that is due. False: a common reason blocks all steps."""
        s, rows = self.s, {m: self.state(m) for m in PHASE1}
        due = {m for m, state in rows.items() if state in ('MISSING', 'OUTDATED', 'PARTIAL')}
        routed = host.instruction_routed(SimpleNamespace(kit=self.root))
        registered = projects.private_json(self.root / kit.STATE / projects.INSTRUCTION_REG)
        if run is not None:  # finish what it began, except what is in conflict now
            due |= {m for m, step in PHASE1.items() if run['steps'].get(step) != 'SKIPPED' and rows[m] != 'CONFLICT'}
        if 'kit' in due and routed and rows['instructions'] == 'CONFLICT':
            due.discard('kit')
            self.left_out.append('kit')
            self.reasons.append('the kit is not replaced: with registered instructions its update goes through them, and they are in conflict')
        if rows['kit'] == 'CONFLICT' or (run is not None and 'kit' not in due):
            self.left_out += sorted(due)
            if rows['kit'] == 'CONFLICT':
                self.reasons.append('the kit is in conflict, so nothing is installed into it: ' + self.row('kit')['reason'])
            return True
        if not due:
            return True
        if 'kit' in due and rows['skills'] != 'CONFLICT':
            due.add('skills')  # a new release can bring new skills
        a = SimpleNamespace(home=self.home, kit=self.root, source=detect.CLONE, python=s.interpreter, agents=None)
        if run is not None and not s.unfinished:
            differs = self.other_inputs(run, a)
            if differs:
                self.reasons += differs
                return False
        if not s.unfinished:  # its rollback changes what preflight reads; the next round asks again
            refused = host.preflight(a)[0]
            common = [r for r in refused if not isinstance(r, host.ModuleReason)]
            if common:
                self.reasons += ['nothing can run: ' + r for r in common]
                return False
            for reason in refused:
                if reason.module in due:
                    due.discard(reason.module)
                    self.left_out.append(reason.module)
                    self.reasons.append('%s left out: %s' % (reason.module, reason))
        if not due:
            return True
        steps = {PHASE1[m] for m in due}
        if registered is not None and rows['instructions'] == 'OUTDATED':
            steps.add('install')  # the update writes registered entries
        if registered is not None and registered['spec'] != host.seed_spec(a):
            steps.discard('seed')  # another registration owns the entries; it is left as it is
        if steps & {'install', 'seed'}:
            steps.add('export')
        verbs = {'kit': ('replace the installed kit with' if host.installed_components(self.root) else 'install') + ' the release of this clone, components: '
                 + ', '.join(host.selection(self.root, detect.COMPONENTS)),
                 'python pin': 'pin ' + s.interpreter, 'instructions': 'write the global entry files', 'skills': 'link the skills',
                 'routing': 'write the model routing preset'}
        modules = [m for m in PHASE1 if m in due]
        self.add('phase1', ('continue the interrupted run: ' if run is not None else '') + '; '.join(verbs[m] for m in modules), modules)
        self.steps, self.arguments = tuple(x for x in host.STEPS if x in steps), a
        return True

    def other_inputs(self, run, a):
        """Why this command cannot continue the unfinished run, and how to finish that run; [] when it can."""
        now, then = host.collect_inputs(a), run.get('inputs', {})
        out = []
        if then.get('release') != now['release']:
            name, command = self.recorded_release(run)
            out.append('an unfinished run was started from another release (%s): check that release out in the clone, run %s there to '
                       'finish it, then return to this one' % (name, command))
        python = then.get('python') or {}
        if python != now['python']:
            out.append('the program behind --python %s changed since the unfinished run began: put that program back to finish the run'
                       % python['path'] if python.get('path') == now['python']['path'] else
                       'an unfinished run was started with another Python: finish it with --python %s' % python.get('path'))
        if then.get('agents'):
            out.append('an unfinished run of `phase1 --agents` can only be finished by that command')
        if out and self.nothing_pending():
            out.append('no kit or instruction transaction of that run is pending, so you can also move <kit>/%s/%s away and run setup again'
                       % (kit.STATE, host.RUN))
        return out

    def recorded_release(self, run):
        """(the release an unfinished run was started from, as the owner can find it; the command that finishes it there)."""
        wanted, commit = str(run['inputs'].get('release')), None
        phase1 = '`bootstrap_host.py phase1 --python %s`' % (run['inputs'].get('python') or {}).get('path')
        command = 'setup (or %s, when that release has no `setup --apply`)' % phase1
        try:
            package = Path(run['package'])
            raw = (package / 'release-manifest.json').read_bytes()
            if hashlib.sha256(raw).hexdigest() == wanted:
                commit = commit_of(raw)
                command = 'setup' if (package / 'tools/setup_host.py').is_file() else phase1
        except (OSError, KeyError, TypeError):
            pass
        return ('commit %s, ' % commit[:12] if commit else '') + 'release-manifest.json with sha256 ' + wanted[:12], command

    def nothing_pending(self):
        try:
            tool = kit.recovery_state(self.root, history=host.install_history(self.root))
            entries = instruction_update.recovery_state(kit, self.root)
        except (OSError, ValueError, KeyError, TypeError):
            return False
        return all(x['state'] in ('CLEAN', 'COMMITTED', 'ROLLED_BACK') and not x['unproven'] for x in (tool, entries))

    def ready(self, module, project=None):
        """What this module (of one project) needs that is not good and will not be after the actions listed so far."""
        listed = {m for a in self.actions if project is None or a['project'] in (None, project) for m in a['modules']}

        def good(name):
            if name == 'project list':
                return self.state(name) == 'PRESENT' or bool(listed & {'project list', 'project'})
            if name == 'claude capture':
                return self.state(name, project) == 'PRESENT' or name in listed
            return (self.state(name) in GOOD and name not in self.left_out) or name in listed
        needs, todo = set(), [module]
        while todo:
            for need in detect.NEEDS.get(todo.pop(), ()):
                if need not in needs:
                    needs.add(need); todo.append(need)
        if module == 'project':
            needs.discard('project list')  # the first project creates it
        missing = sorted(n for n in needs if not good(n))
        return missing

    def archive_actions(self):
        """Create, finish or start the archive of this command, then connect the kit to it."""
        found = self.s.own_archive  # None: an archive of the owner, or nothing is known
        if found is None or not (found['do'] or self.state('archive') in GOOD):
            return
        connect = self.state('archive configuration') == 'MISSING' or (  # or the restore listed before takes archive.json back
            any(a['kind'] == 'restore' for a in self.actions) and self.s.restored(projects.A.CONFIG) is None)
        waits = self.ready('archive')
        if found['do'] in ('create', 'finish') and not archive_init.storage_manifest().is_file():
            reason = 'the storage package is missing: run setup from a checkout of the repository'
            self.reasons.append(reason)
            waits.append(reason)
        if waits:
            for module in ['archive'] * bool(found['do']) + ['archive configuration'] * connect:
                self.row(module)['action'] = 'waits for: ' + ', '.join(waits)
            return
        what = {'create': 'create a new, empty archive in Docker context %(context)s on port %(port)d; this needs the network; '
                          'run bootstrap_host.py backup afterwards',
                'finish': 'finish the interrupted archive in Docker context %(context)s on port %(recorded_port)d; if it does not start, delete its '
                          'containers and volumes (nothing was stored in it) and create it again on port %(port)d',
                'start': 'start the archive in Docker context %(context)s on port %(port)d again'}
        if found['do']:
            self.add(found['do'], '; '.join([what[found['do']] % found['target'], *found['notes']]), ['archive'], target=found['target'])
        if connect:
            self.add('configure', 'connect this kit to the archive', ['archive configuration'])

    def project_actions(self):
        s = self.s
        listed = [(e['name'], Path(e['root']), True) for e in s.entries()]
        wanted = [x for x in listed if detect.same_folder(x[1]) in s.captured] + [(s.new_name(p), p, False) for p in s.new_projects()]
        for name, folder, here in wanted:
            if here or self.state('project', name) not in ('MISSING', 'PARTIAL'):
                continue
            waits = self.ready('project')
            if waits:
                self.row('project', name)['action'] = 'waits for: ' + ', '.join(waits)
                continue
            self.add('install', 'finish its interrupted install' if s.enrolment(folder) else
                     'add the project to the list, with archive search and without capture yet', ['project'], name, folder)
        added = {a['folder'] for a in self.actions if a['kind'] == 'install'}
        due = [(name, folder) for name, folder, here in wanted if self.state('claude capture', name) in ('MISSING', 'PARTIAL')
               and (folder in added or (here and self.state('project', name) == 'PRESENT'))]
        if due:
            self.claude_actions(due)
        for name, folder, here in wanted:
            if self.state('codex capture', name) != 'MISSING' or s.codex_foreign:
                continue
            waits = self.ready('codex capture', name)
            if waits:
                self.row('codex capture', name)['action'] = 'waits for: ' + ', '.join(waits)
            else:
                self.add('codex', 'turn Codex capture on with two hooks of the kit in ~/.codex/hooks.json, which run only after you trust them '
                         'in Codex', ['codex capture'], name, folder)
        self.worker_action()

    def dashboard_actions(self):
        """Approve ids on installs first. Then reconcile the final list and add missing pointers."""
        s = self.s
        found = s.managed_dashboard
        if not found:
            return
        row = self.row('dashboard')
        missing = self.ready('dashboard' if s.cards else 'python pin') if found['do'] else []
        creating = found['do'] == 'ensure' and not missing
        if creating or s.dashboard_configured:
            cards = dict(s.cards)
            for action in self.actions:
                if action['kind'] == 'install' and str(action['folder']) in cards:
                    action['target'] = cards[str(action['folder'])]
                    action['what'] += ' with dashboard id ' + action['target']['id']
        if found['state'] == 'CONFLICT':
            row['action'] = 'resolve the conflict and run setup again'
            return
        if missing:
            row['action'] = 'waits for: ' + ', '.join(missing)
            return
        if found['do']:
            target = found['target']
            what = 'remove the dashboard container in ' + target['context']
            if s.cards:
                count = '1 card' if len(s.cards) == 1 else '%d cards' % len(s.cards)
                what = ('serve http://127.0.0.1:%d in Docker context %s with %s (%s)' %
                        (dashboard_init.PORT, target['context'], count, ', '.join(target['ids'])))
                if not s.dashboard_configured:
                    what += '; register one Stop reminder in Claude Code and Codex'
                    self.table['notes'].append('Creating the dashboard again restores cards turned off earlier.')
                what += '; skip with --no-dashboard'
                what = '; '.join([what, *found['notes']])
            self.add('dashboard', what, ['dashboard'], target=target)
        if not s.cards or (found['state'] != 'PRESENT' and found['do'] != 'ensure'):
            return
        installing = {a['folder'] for a in self.actions if a['kind'] == 'install'}
        restoring = any(a['kind'] == 'restore' for a in self.actions)
        for path, cap in s.cards:
            folder = Path(path)
            if s.dashboard_configured and folder in installing:
                continue  # that install writes the pointer itself
            try:
                if detect.folder_problem(folder) or detect.interpreter_trust.drive_mount(folder):
                    self.table['notes'].append('dashboard pointer skipped for %s: missing main checkout or drive mount' % path)
                    continue
                if not restoring and dashboard_pointer(folder) == cap['id']:
                    continue
            except (OSError, ValueError):
                pass  # let the guarded install explain the refusal
            if folder not in self.pointer_attempts:
                self.add('pointer', 'refresh the managed block as `project install` does, adding dashboard id ' + cap['id'],
                         [], cap['name'], folder, cap['id'])

    def worker_action(self):
        """Last: one worker for everything the kit captures, when a queue is there or comes with the actions before it."""
        s = self.s
        if self.state('capture worker') not in ('MISSING', 'STOPPED', 'PARTIAL', 'OUTDATED'):
            return
        coming = any(a['kind'] == 'codex' or a['kind'] == 'enable' and not s.per_project_workers() for a in self.actions)
        waits = self.ready('capture worker') if s.unserved or coming else ['claude capture']
        if waits:
            self.row('capture worker')['action'] = 'waits for: ' + ', '.join(waits)
            return
        self.add('worker', 'have one worker of the kit run as a %s; it sends the queued turns when no new turn comes' % (
            'systemd user service' if projects.A.worker_kind() == 'systemd' else 'LaunchAgent'), ['capture worker'])

    def claude_actions(self, due):
        s = self.s
        waits = self.ready('capture registration')
        if self.state('capture registration') in ('MISSING', 'PARTIAL') and (self.state('capture registration') == 'MISSING' or s.unfinished):
            if waits or self.ready('project'):
                self.row('capture registration')['action'] = 'waits for: ' + ', '.join(waits or self.ready('project'))
            else:
                self.add('register', 'register the global Claude Code capture hook in ~/.claude/settings.json', ['capture registration'])
        for name, folder in due:
            waits = self.ready('claude capture')
            if waits:
                self.row('claude capture', name)['action'] = 'waits for: ' + ', '.join(waits)
            else:
                self.add('enable', 'turn Claude Code capture on', ['claude capture'], name, folder)

    # --- the actions ---

    def base_problem(self):
        """Why ~/.ai-factory-host cannot be used, or None. Setup replaces the release folder, so nothing else may be there."""
        name = '~/' + FOLDER
        if not os.path.lexists(self.base):
            return None
        if self.base.is_symlink():
            return name + ' is a symbolic link; setup needs a folder of its own there'
        try:
            projects.A.private_dir(self.base, name)
        except ValueError as exc:
            return str(exc)
        kinds = {self.package.name: stat.S_ISDIR, 'release.new': stat.S_ISDIR, 'release.old': stat.S_ISDIR, self.registration.name: stat.S_ISDIR,
                 self.spec.name: stat.S_ISREG}
        foreign = [n for n in sorted(os.listdir(self.base)) if not n.startswith('.kit-') and n != '.DS_Store' and not (
            n in kinds and kinds[n](os.lstat(self.base / n).st_mode))]
        if self.package.name not in foreign and self.package.is_dir() and os.listdir(self.package) \
                and not (self.package / 'release-manifest.json').is_file():
            foreign.append(self.package.name)
        return '%s holds something setup did not put there: %s; move it away' % (name, detect.names(foreign)) if foreign else None

    def private_base(self):
        if not os.path.lexists(self.base):
            self.base.mkdir(mode=0o700)
        problem = self.base_problem()
        if problem:
            raise Stop(problem)

    @staticmethod
    def release_id(folder):
        """The release identity a receipt records, or None when the folder is not a complete release."""
        try:
            return kit.digest(kit.encode(kit.payload(folder, [])[0]))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def release(self, needed=None):
        """The release of this clone at its fixed path; `needed` names the release an open transaction was planned from.

        An open transaction reads this folder when it is rolled back, so it is replaced only by another release and
        exported again to the same path when it is lost."""
        self.private_base()
        fresh, old = self.base / 'release.new', self.base / 'release.old'
        for folder in (fresh, old):  # left by a run that was stopped below
            if os.path.lexists(folder):
                shutil.rmtree(folder)
        own = kit.digest(kit.encode(kit.read_json(detect.CLONE / 'release-manifest.json')))
        if self.release_id(self.package) == (needed or own):
            return self.package
        if needed not in (None, own):
            raise Stop('the release folder of the interrupted registration is lost, and this clone holds another release: '
                       'run setup from a clone of the release with manifest identity ' + needed[:12])
        export_release.export(detect.CLONE, fresh)
        # The folder at the fixed name is always complete or absent: a half-written or half-deleted one has a name of its own.
        if os.path.lexists(self.package):
            os.rename(self.package, old)
        os.rename(fresh, self.package)
        if os.path.lexists(old):
            shutil.rmtree(old)
        return self.package

    def do_phase1(self, action):
        inputs = host.collect_inputs(self.arguments)
        out, rows = host.run_steps(self.arguments, inputs, host.selection(self.root, detect.COMPONENTS), self.steps, self.release)
        self.checked = rows or self.checked
        if out['status'] == 'BLOCKED':
            raise Stop('step %s: %s' % (out['step'], out['reason']))

    def do_rollback(self, action):
        ident, state = self.s.unfinished, self.root / kit.STATE
        outer = state / instruction_update.RECEIPTS / (ident + '.json')
        if outer.exists():
            plan, marker = instruction_update.read_receipt(kit, outer)['plan'], instruction_update.PENDING
            plan = plan['base']
        else:
            marker = detect.capture_update.PENDING
            plan = kit.read_tx(state / detect.capture_update.RECEIPTS / (ident + '.json'))['plan']
        if Path(plan['package']) == self.package:
            self.release(plan['release_sha256'])
        elif not Path(plan['package']).is_dir():
            raise Stop('the registration was planned from the release folder %s, which is gone: put that release back there' % plan['package'])
        host.roll_back(self.kit, SimpleNamespace(kit=self.root, home=self.home), ident, marker)

    def do_archive(self, action):
        kind = action['kind']
        try:
            if kind in ('create', 'finish'):
                self.private_base()
                # An interrupted build may leave its export. Older setups ignore .kit-*.
                with archive_init.locked(self.home) as archive_folder:
                    for folder in self.base.glob('.kit-storage-*'):
                        if stat.S_ISDIR(folder.lstat().st_mode):
                            shutil.rmtree(folder)
                    with tempfile.TemporaryDirectory(dir=self.base, prefix='.kit-storage-') as tmp:
                        package = Path(tmp) / 'package'
                        export_release.export(detect.CLONE, package, 'storage')
                        build = archive_init.create_locked if kind == 'create' else archive_init.finish_locked
                        out = build(self.home, archive_folder, self.root, package, action['target'])
            else:
                out = archive_init.start(self.home, self.root, action['target'])
        except (Stop, ValueError):  # a refusal, with its text
            raise
        except Exception as exc:
            raise Stop('%s of the archive ended with an unexpected error: %s' % (kind, host.why(exc))) from exc
        finally:
            self.docker = None  # what the contexts hold is another list now
        self.run_notes += out['notes']

    do_create = do_finish = do_start = do_archive

    def do_configure(self, action):
        argv = archive_init.configure_arguments(self.home, self.root, self.s.interpreter)
        if '--agents-dir' in argv:
            Path(argv[argv.index('--agents-dir') + 1]).mkdir(parents=True, exist_ok=True)  # a new Mac home has none
        _, out = host.run_child([self.kit, *argv], self.home, self.env)
        if out.get('status') not in ('APPLIED', 'NOOP'):
            raise Stop(str(out.get('reason') or out.get('status')))

    def do_restore(self, action):
        # Every `kit.py project` write command first restores an interrupted write. This one names no listed project, so it
        # writes nothing else; its own refusal is expected.
        _, out = host.run_child([self.kit, 'project', 'group', '--root', self.root, '--project', self.root / kit.STATE,
                                 '--ungroup', '--apply'], self.home, self.env)
        if os.path.lexists(self.root / kit.STATE / projects.MARKER):
            raise Stop('the interrupted project write was not restored: %s' % out.get('reason'))

    def project(self, command, folder, *options):
        """Plan, then apply one `kit.py project` command. Its statuses are its own: PLANNED comes with a remark."""
        argv = [self.kit, 'project', command, '--root', self.root, '--project', folder, *options]
        _, plan = host.run_child(argv, self.home, self.env)
        if plan.get('status') == 'NOOP':
            return
        if not str(plan.get('status')).startswith('PLANNED'):
            raise Stop(str(plan.get('reason') or plan.get('status')))
        _, out = host.run_child(argv + ['--apply'] + (['--plan-id', plan['plan_id']] if 'plan_id' in plan else []), self.home, self.env)
        if out.get('status') not in ('APPLIED', 'NOOP'):
            raise Stop(str(out.get('reason') or out.get('status')))

    def do_install(self, action):
        # An interrupted install is finished only by the options it started with; its record names what it asked for.
        started = self.s.enrolment(action['folder'])
        with_capture = started is not None and any(p.endswith('-capture') for p in started['principals'])
        options = [] if with_capture else ['--no-capture']
        if action['target']:
            options.extend(['--dashboard-id', action['target']['id'], '--dashboard-name', action['target']['name']])
        self.project('install', action['folder'], *options)

    def do_dashboard(self, action):
        entries = self.s.cards

        def apply(command, *options):
            _, out = host.run_child([self.kit, 'project', command, '--root', self.root, *options, '--apply'], self.home, self.env)
            if out.get('status') not in ('APPLIED', 'NOOP'):
                raise Stop('project %s: %s' % (command, out.get('reason') or out.get('conflicts') or out.get('status')))

        def configure(argv):
            data = projects.DB.generated_bytes(entries)
            if kit.regular(projects.dashboard_path(self.root)) != data:
                # ensure holds the dashboard lock and sweeps abandoned .kit-* files on retry.
                with tempfile.NamedTemporaryFile(dir=self.home / dashboard_init.FOLDER, prefix='.kit-') as source:
                    source.write(data)
                    source.flush()
                    apply('dashboard-import', '--from', source.name)
            wanted = dashboard_init.configuration(self.home / dashboard_init.FOLDER, self.root)
            if projects.private_json(self.root / kit.STATE / projects.DB.CONFIG) == wanted:
                return
            registered = detect.exists(self.root / kit.STATE / projects.REMINDER_REG)
            apply('dashboard', *argv, '--home', self.home)
            if not registered and detect.exists(self.root / kit.STATE / projects.REMINDER_REG):
                self.run_notes.append('Review and trust the new Stop reminder in Codex under /hooks.')

        try:
            dashboard_init.ensure(self.home, self.root, self.release(), entries, action['target'], configure)
        except dashboard_init.Blocked as exc:
            raise Stop(str(exc)) from exc
        finally:
            self.docker = None

    def do_pointer(self, action):
        folder = action['folder']
        self.pointer_attempts.add(folder)
        try:
            self.project('install', folder)
            if dashboard_pointer(folder) != action['target']:
                raise Stop('dashboard pointer still missing')
        except (Stop, host.StepError, OSError, ValueError, subprocess.SubprocessError) as exc:
            cmd = shlex.join(['python3', '-I', str(self.kit), 'project', 'install', '--root', str(self.root),
                              '--project', str(folder), '--apply'])
            self.run_notes.append('dashboard pointer: %s. Retry with %s' % (exc, cmd))
            return False

    def do_enable(self, action):
        self.project('capture', action['folder'], '--enable')

    def do_codex(self, action):
        self.project('codex', action['folder'], '--enable', '--home', self.home)

    def do_worker(self, action):
        argv = [self.kit, 'project', 'worker', '--root', self.root, '--install', '--home', self.home, '--apply']
        session = {n: os.environ[n] for n in ('XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS') if n in os.environ}  # how systemctl finds the user manager
        _, out = host.run_child(argv, self.home, {**self.env, **session})
        if out.get('status') not in ('APPLIED', 'NOOP'):
            raise Stop(str(out.get('reason') or out.get('status')))

    def do_register(self, action):
        package = self.release()
        kit.atomic(self.spec, kit.encode({
            'schema': 1, 'home': str(self.home), 'managed_root': str(self.root), 'python': self.s.interpreter, 'projects': [],
            'registration_root': str(self.registration), 'mapping_path': str(self.registration / 'map.json')}), mode=0o600)
        argv = [package / 'tools/kit.py', 'update', '--package', package, '--root', self.root, '--capture-spec', self.spec]
        for name in host.selection(self.root, ()):  # exactly what is installed: the kit part changes nothing
            argv += ['--component', name]
        ctx = {}
        try:
            host.two_phase(argv, self.home, execute=True, extra_env=self.env, ctx=ctx)
        finally:
            self.checked = ctx.get('projects') or self.checked

    # --- the command ---

    def report(self, **more):
        notes = self.table['notes'] + self.run_notes
        for row in self.checked or []:
            if isinstance(row, dict) and 'capture' in row:  # not a project
                notes.append('%s: %s -> %s' % ('capture worker' if row['capture'] == 'worker' else row['capture'] + ' capture',
                                               row['problem'], row['fix']))
            elif isinstance(row, dict) and row.get('status') in ('NEEDS_REPAIR', 'PROBLEM'):
                notes.append('project %s: %s; run `kit.py project install` for it%s' % (
                    row['project'], row['status'], ' after this is solved: ' + str(row['problem']) if 'problem' in row else ''))
        return {**self.table, 'notes': [self.text(n) for n in notes], 'reasons': [self.text(r) for r in self.reasons], **more}

    def public(self, action):
        out = {'kind': action['kind'], 'modules': action['modules'], 'what': self.text(action['what'])}
        return out if action['project'] is None else {**out, 'project': self.text(action['project'])}

    def waiting(self):
        """What this command asked for and cannot do now, with the reason."""
        out, s = [self.text(r) for r in self.reasons], self.s
        named = [e['name'] for e in s.entries() if detect.same_folder(e['root']) in s.captured] + [s.new_name(p) for p in s.new_projects()]
        archive = self.row('archive')
        own = s.own_archive and archive['state'] in ('PARTIAL', 'STOPPED')  # one of the owner that is stopped is not reported here
        if archive['state'] not in GOOD and (own or self.a.new_archive or (archive['state'] == 'WAITING_OWNER' and (s.captured or self.a.capture))):
            out.append('archive is %s: %s -> %s' % (archive['state'], archive['reason'], archive['action']))
        board = self.row('dashboard')
        if s.managed_dashboard and board['state'] != 'PRESENT' and (s.cards or board['state'] in ('CONFLICT', 'WAITING_OWNER')):
            out.append('dashboard is %s: %s -> %s' % (board['state'], board['reason'], board['action']))
        worker = self.row('capture worker')
        if worker['state'] not in (*GOOD, 'OFF') and (worker['state'] != 'MISSING' or s.captured or self.a.capture):
            out.append('capture worker is %s: %s -> %s' % (worker['state'], worker['reason'], worker['action']))
        for row in s.rows:
            asked = row.get('project') in map(self.text, named + self.a.capture) and row['module'] in ('project', 'claude capture', 'codex capture')
            if row['module'] == 'codex capture' and (row['state'] == 'OFF' or s.codex_foreign and row.get('project') not in map(
                    self.text, s.codex['projects'] if s.codex else ())):
                continue  # not wanted here, or the business of hooks the kit did not register
            if asked and row['state'] not in GOOD:
                out.append('%s [%s] is %s: %s -> %s' % (row['module'], row['project'], row['state'], row['reason'], row['action']))
        return list(dict.fromkeys(out))

    def allowed(self, action, listed):
        return any(all(action[k] == x[k] for k in ('kind', 'folder', 'target')) and set(action['modules']) <= set(x['modules'])
                   for x in listed)

    def identify(self):
        """The preview id: the inputs, the clone, the installed release and the action list."""
        self.releases = identities(self.root)
        a = self.a
        facts = {'home': str(self.home), 'kit': str(self.root), 'project': a.project, 'capture': a.capture, 'context': a.context,
                 'no_dashboard': a.no_dashboard, 'new_archive': a.new_archive, 'archive_port': a.archive_port,
                 'python': kit.interpreter_identity(self.s.interpreter) if self.actions else None,
                 'clone': self.releases['clone'], 'installed': self.releases['installed'],
                 'actions': [{**x, 'folder': str(x['folder'])} for x in self.actions]}
        return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()

    def run(self):
        """(report, exit code): 0 done or nothing to do, 1 stopped, 3 something asked for still waits."""
        listed = list(self.look())
        ident = self.identify()
        if listed:
            self.table['notes'].append(CLOSE_SESSIONS)
        if not self.a.apply:
            return self.report(status='PREVIEW', releases=self.releases, actions=[self.public(x) for x in listed], preview_id=ident), 0
        if not self.a.preview_id or not self.a.exclusive_window:
            return self.report(status='BLOCKED', done=[], stopped='--apply requires --preview-id and --exclusive-window'), 1
        if self.a.preview_id != ident:
            return self.report(status='BLOCKED', done=[], stopped='something changed since the preview; run a new preview'), 1
        done, stopped, known = [], None, list(self.reasons)
        while self.actions and stopped is None:
            action = self.actions[0]
            if not self.allowed(action, listed):
                stopped = 'a step that the preview did not list is needed now (%s); run a new preview' % self.text(action['what'])
                break
            try:
                completed = getattr(self, 'do_' + action['kind'])(action)
            except (Stop, host.StepError, ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                stopped = self.text(str(exc) if isinstance(exc, (Stop, host.StepError)) else host.why(exc))
            self.look()
            if stopped is None:
                stopped = self.unsettled(action)
            if stopped is None:
                if completed is not False:
                    done.append(self.public(action))
            else:
                stopped = '%s: %s' % (', '.join(action['modules']) + (' of ' + self.text(action['project']) if action['project'] else ''), stopped)
        new = [r for r in self.reasons if r not in known]
        if stopped is None and new and len(done) < len(listed):
            stopped = self.text('listed actions were left out: ' + '; '.join(new))
        if stopped:
            return self.report(status='BLOCKED', done=done, stopped=stopped), 1
        waiting = self.waiting()
        if waiting:
            return self.report(status='INCOMPLETE', done=done, waiting=waiting), 3
        return self.report(status='APPLIED' if done else 'NOOP', done=done), 0

    def unsettled(self, action):
        """Why a module is still not good after its action, or None."""
        if action['kind'] == 'dashboard' and not action['target']['ids']:
            if self.s.managed_dashboard and not self.s.managed_dashboard['do']:
                return None
        for module in action['modules']:
            row = self.row(module, action['project'])
            if row['state'] in GOOD or row['state'] == SETTLED.get(action['kind']) or (action['kind'] in ('rollback', 'restore') and row['state'] != 'PARTIAL'):
                continue
            return '%s is %s after its action: %s' % (module, row['state'], row['reason'])
        return None


def render(result):
    lines = [detect.render(result)]
    if result['reasons'] and 'waiting' not in result:
        lines += ['', 'Reasons'] + ['  - ' + r for r in result['reasons']]
    if 'releases' in result:
        r = result['releases']
        lines += ['', 'Releases', '  clone      %s, commit %s, manifest %s' % (r['clone']['version'], r['clone']['commit'][:12], r['clone']['release'][:12]),
                  '  installed  ' + ('none' if r['installed'] is None else '%s, manifest %s' % (r['installed']['version'], r['installed']['release'][:12])),
                  '  ' + r['relation']]
    steps = result['actions'] if 'actions' in result else result['done']
    lines += ['', 'Actions' if 'actions' in result else 'Done']
    lines += ['  %d. %s%s: %s' % (n, ', '.join(x['modules']) or 'project', ' [%s]' % x['project'] if 'project' in x else '', x['what'])
              for n, x in enumerate(steps, 1)] or ['  none']
    if result['status'] == 'PREVIEW':
        lines += ['', 'Nothing was changed.'] + (['To run these actions, repeat the command with: --apply --exclusive-window --preview-id '
                                                  + result['preview_id']] if steps else [])
    else:
        lines += ['', result['status'] + (': ' + result['stopped'] if 'stopped' in result else
                                          ': this still waits' if 'waiting' in result else '')]
        lines += ['  - ' + w for w in result.get('waiting', [])]
        if 'stopped' in result:
            lines.append('Run the same command without --apply for a new preview; it continues from here.')
    return '\n'.join(lines)
