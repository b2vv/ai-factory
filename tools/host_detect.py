"""Read-only detection for `bootstrap_host.py setup` (T52 phase 2, S1 and S8a).

One row per module: state, reason and planned action. Nothing is written, locked or started. The only
processes are the Docker commands in DOCKER_ASKS and the listings of archive_init.Engine (closed stdin, short timeout,
local endpoints only), a version probe of the Python that would be pinned, `launchctl print` for the worker of a
project whose capture is wanted, and questions to launchctl or `systemctl --user` about the one capture worker of the kit;
the only requests are GETs to the archive endpoint recorded in archive.json or in the archive's own record. State files are read through the kit's own readers; a reader that fails gives a CONFLICT row and the
table goes on.
"""
import sys

sys.dont_write_bytecode = True

from contextvars import ContextVar
import errno
import json
import os
import pwd
import re
import shlex
import shutil
import socket
import subprocess
import urllib.parse
from pathlib import Path

import bootstrap_host as host
import bootstrap_steps as steps
import capture_update
import instruction_update
import interpreter_trust
import kit
import projects

archive = projects.A
why = host.why
# One detector for the table and for the commands that turn capture on.
exists, hook_commands, project_hooks = projects.exists, projects.hook_commands, projects.project_hooks
dashboard = projects.DB

CLONE = Path(__file__).resolve().parents[1]
ROOT = Path('/')  # tests replace it to describe another host
COMPONENTS = ('core', 'skills', 'capture-bridge', 'codex-capture', 'search-client')  # added to what is installed
# Programs may be missing from a non-login PATH.
EXTRA_BIN = ('/opt/homebrew/bin', '/usr/local/bin', '/Applications/Docker.app/Contents/Resources/bin')
HOME_BIN = ('.local/bin', '.claude/local', '.npm-global/bin')
PYTHON_PLACES = (Path('/usr/local/bin'), Path('/opt'))  # Linux; the home follows
PYTHONS = tuple('python3.%d' % n for n in range(20, 12, -1)) + ('python3',)
# Scripts that mark a capture or reminder hook, whoever registered it.
CLAUDE_HOOKS = projects.CLAUDE_HOOKS
CODEX_HOOKS = projects.CODEX_HOOKS
REMINDER_HOOKS = ('dashboard_reminder.py',)
DASHBOARD_PORT = 8732  # runtime/dashboard/README.md
HTTP_TIMEOUT = 5
DOCKER_TIMEOUT = 5

ACTIONS = {
    'PRESENT': 'none',
    'EXTERNAL': 'use it as it is; never recreate, move or change it',
    'MISSING': 'install',
    'OUTDATED': 'replace with the release of this clone',
    'STOPPED': 'start it; nothing second is installed',
    'PARTIAL': 'continue its recovery',
    'CONFLICT': 'look at the reason; this module and what needs it wait',
    'OFF': 'none',
    'WAITING_OWNER': 'owner step',
}
STEP_MODULES = {'export': 'kit', 'install': 'kit', 'python': 'python pin', 'seed': 'instructions'}  # the other steps are named as their row
NOT_YET = 'not installed by this command yet'
CAPTURE_OFF = 'listed with this capture not set up; name the project with --capture to turn it on'
CODEX_FOREIGN = 'not set up for this project; hooks that the kit did not register capture Codex here, so this command does not turn it on'
ARCHIVE_STEP = ('owner step: kit.py project archive --root KIT --endpoint http://127.0.0.1:PORT --operator-secret-file FILE '
                '--capture-dir DIR --search-dir DIR --search-routes KIT/%s --apply'
                % projects.A.SEARCH_CLIENT.replace('archive_search.py', 'search-routes.json'))
DROP = 'drop it with `kit.py project remove --id ID --apply` (`kit.py project list` shows the id)'
REINSTALL = ('owner step: `kit.py project remove`, then `kit.py project install` for this project; then name it with --capture again')
UNKNOWN_LISTING = 'whether this project is already listed is unknown: the project list cannot be read'
NEEDS = {
    'python pin': ('kit',), 'instructions': ('kit',), 'skills': ('kit',), 'agents': ('kit',), 'routing': ('kit',),
    'archive': ('kit',), 'archive configuration': ('archive',), 'project': ('archive configuration', 'project list'),
    'capture registration': ('instructions', 'project list'),
    'claude capture': ('archive configuration', 'project list', 'capture registration'),
    'codex capture': ('claude capture',),
    'capture worker': ('archive configuration', 'project list'),
    'search': ('archive configuration', 'project list'),
    'dashboard': ('kit', 'project list'),
}

# --- archive-like Docker objects: the exact match list -------------------------------------
# A container matches by the kit label, by image or name prefix, or as part of a Compose project that has
# all three archive services. A volume matches by the label, by name prefix or by such a project. A lone
# postgres or mongo is not a match; it is printed as a candidate, because an unknown name proves nothing.
ARCHIVE_LABEL = 'ai-factory.archive'  # set by archive_init.py on everything it creates
HOST_ENGINE = 'the engine of DOCKER_HOST'  # in place of a context name, when no context leads to it
ARCHIVE_NAME = re.compile(r'(?:ai-?)?factory-storage(?![a-z0-9])', re.I)
ARCHIVE_SERVICES = {'factory', 'postgres', 'mongo'}
# After `docker compose down` only the volumes remain: a project without containers whose volumes hold both
# databases counts as an archive too.
DATABASE_VOLUMES = {'postgres': re.compile(r'postgres|pg', re.I), 'mongo': re.compile('mongo', re.I)}
DASHBOARD_NAME = re.compile(r'factory-dashboard(?![a-z0-9])', re.I)
DATABASE_IMAGE = re.compile(r'(?:^|/)(?:postgres|mongo)(?:[:@]|$)')
COMPOSE = 'com.docker.compose.'
# Named fields only: container commands and environment can hold secrets, so neither is ever requested.
DOCKER_ASKS = {
    'contexts': ('context', 'ls', '--format', '{{.Name}}\t{{.DockerEndpoint}}'),
    'version': ('version', '--format', '{{.Server.Version}}'),
    'containers': ('ps', '-a', '--format', '{{.Names}}\t{{.Image}}\t{{.State}}\t{{.Label "%sproject"}}\t{{.Label "%sservice"}}\t{{.Label "%s"}}'
                   % (COMPOSE, COMPOSE, ARCHIVE_LABEL)),
    'volumes': ('volume', 'ls', '--format', '{{.Name}}\t{{.Label "%sproject"}}\t{{.Label "%s"}}' % (COMPOSE, ARCHIVE_LABEL)),
    # Only before an archive is created:
    'info': ('info', '--format', '{{.OperatingSystem}}\t{{.Architecture}}\t{{.ID}}\t{{.ServerVersion}}'),
    'Compose': ('compose', 'version'),
    'buildx': ('buildx', 'version'),
}


PRIVATE_WORD = re.compile('cred|secret|token|epoch', re.I)


class Text:
    """Printable text: no credential paths, ids or home prefix, one bounded line."""

    def __init__(self, home, root):
        self.prefixes = [(str(p), name) for p, name in ((root, '<kit>'), (CLONE, '<clone>'), (home, '~'))]

    def __call__(self, value):
        text = ' '.join(''.join(c if c.isprintable() else ' ' for c in str(value)).split())
        for prefix, name in self.prefixes:
            text = re.sub(re.escape(prefix) + r'(?![^/\s:;,\'")])', lambda _: name, text)
        text = re.sub(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', '<id>', text)
        text = re.sub(r'(/mnt/c/Users/)[^/]+', r'\1<user>', text)
        # Word by word: one pattern for the whole line is cubic in the slashes of a word.
        text = re.sub(r'\S+', lambda m: '<private path>' if PRIVATE_WORD.search(m[0].partition('/')[2]) else m[0], text)
        return text if len(text) <= 600 else text[:597] + '...'


def names(items, limit=5):
    items = list(items)
    return ', '.join(items[:limit]) + (' and %d more' % (len(items) - limit) if len(items) > limit else '')


# --- host facts ----------------------------------------------------------------------------

def is_wsl():
    try:
        return 'microsoft' in (ROOT / 'proc/version').read_text().lower()
    except (OSError, ValueError):
        return False


def search_path(home):
    return os.pathsep.join([os.environ.get('PATH', '')] + [str(Path(home) / d) for d in HOME_BIN] + list(EXTRA_BIN))


def windows_agents(name):
    """How an agent is installed on the Windows side of WSL, without the Windows user name."""
    places = (('npm', 'AppData/Roaming/npm/%s.cmd'), ('native', '.local/bin/%s.exe'), ('settings folder only', '.%s'))
    found = []
    try:
        users = sorted((ROOT / 'mnt/c/Users').iterdir())
    except OSError:
        return []
    for label, place in places:
        if any(os.path.lexists(user / (place % name)) for user in users):
            found.append(label)
    return found[:1] if found and found[0] != 'settings folder only' else found


def host_facts(home, docker):
    wsl = is_wsl()
    system = {'darwin': 'macOS'}.get(sys.platform, 'WSL2' if wsl else 'Linux' if sys.platform.startswith('linux') else sys.platform)
    facts = [('system', '%s, %s' % (system, os.uname().machine)), ('python running this', '%d.%d.%d' % sys.version_info[:3])]
    if system in ('Linux', 'WSL2'):
        facts.append(('systemd', 'running' if (ROOT / 'run/systemd/system').is_dir() else 'not running'))
        linger = ROOT / 'var/lib/systemd/linger' / pwd.getpwuid(os.getuid()).pw_name
        facts.append(('systemd lingering', 'on' if linger.exists() else 'off'))
    for name in ('claude', 'codex'):
        found = shutil.which(name, path=search_path(home))
        value = found or 'not found'
        if wsl:
            other = windows_agents(name)
            value += '; Windows side: ' + (', '.join(other) if other else 'not found')
        facts.append((name, value))
    if docker['problem']:
        facts.append(('docker', docker['problem']))
    for c in docker['contexts']:
        facts.append(('docker context ' + c['name'], c['answer'] + (' (chosen)' if c['name'] == docker['chosen'] else '')))
    return facts


# --- Docker --------------------------------------------------------------------------------

def local_endpoint(endpoint):
    """Only this machine is asked: another host is not ours to contact, and ssh would write known_hosts."""
    u = urllib.parse.urlsplit(endpoint)
    return u.scheme in ('unix', 'npipe') or (u.scheme in ('tcp', 'http') and u.hostname in ('127.0.0.1', '::1', 'localhost'))


isolate_docker = ContextVar('isolate_docker', default=False)


def run_docker(cli, home, args, context=None, data=None, limit=None, more=None, *, reader=None, writer=None):
    """The finished process, or None when it did not end in time. The engine is always the one of the named context:
    DOCKER_HOST and DOCKER_CONTEXT are not passed on."""
    env = {'PATH': search_path(home), 'HOME': str(home), 'LC_ALL': 'C', 'DOCKER_CLI_HINTS': 'false', **(more or {})}
    env.update({k: os.environ[k] for k in ('DOCKER_CONFIG',) if k in os.environ})
    source = {'stdin': subprocess.DEVNULL} if data is None else {'input': data}
    if reader is not None:
        source = {'stdin': reader}
    try:
        return subprocess.run([cli] + (['--context', context] if context else []) + list(map(str, args)), env=env, cwd='/',
                              stdout=writer or subprocess.PIPE, stderr=subprocess.PIPE, timeout=limit or DOCKER_TIMEOUT,
                              start_new_session=isolate_docker.get(), **source)
    except subprocess.TimeoutExpired:
        return None


def fields(r):
    """The lines of a listing, split at tabs, or None when the command did not succeed."""
    if r is None or r.returncode:
        return None
    return [line.split('\t') for line in r.stdout.decode('utf-8', 'replace').splitlines() if line.strip()]


def ask_docker(cli, home, ask, context=None):
    """Rows of one allow-listed read-only command, or None when it did not answer."""
    try:
        return fields(run_docker(cli, home, DOCKER_ASKS[ask], context))
    except OSError:
        return None


def archive_objects(containers, volumes):
    """(matches, candidates, dashboards) among one context's containers and volumes."""
    services = {}
    for name, image, state, project, service, label in containers:
        if project:
            services.setdefault(project, set()).add(service)
    stacks = {p for p, found in services.items() if ARCHIVE_SERVICES <= found}
    kept = {}
    for name, project, label in volumes:
        if project and project not in services:
            short = name[len(project) + 1:] if name.startswith(project + '_') else name
            kept.setdefault(project, set()).update(db for db, pattern in DATABASE_VOLUMES.items() if pattern.search(short))
    stacks |= {p for p, found in kept.items() if found == set(DATABASE_VOLUMES)}
    matches, candidates = [], []
    dashboards = [c[0] for c in containers if DASHBOARD_NAME.match(c[0]) or DASHBOARD_NAME.match(c[1].rsplit('/', 1)[-1])]
    for name, image, state, project, service, label in containers:
        if label or project in stacks or ARCHIVE_NAME.match(image.rsplit('/', 1)[-1]) or ARCHIVE_NAME.match(name):
            matches.append('container %s (%s)' % (name, state))
        elif DATABASE_IMAGE.search(image):
            candidates.append('container ' + name)
    for name, project, label in volumes:
        if label or project in stacks or ARCHIVE_NAME.match(name):
            matches.append('volume ' + name)
        elif not re.fullmatch('[0-9a-f]{64}', name):
            candidates.append('volume ' + name)
    return matches, candidates, dashboards


def ask_context(cli, home, name, endpoint):
    out = {'name': name, 'endpoint': endpoint, 'answered': False, 'matches': [], 'candidates': [], 'dashboards': []}
    if not local_endpoint(endpoint):
        return {**out, 'answer': 'not asked: no endpoint on this machine'}
    version = ask_docker(cli, home, 'version', name)
    containers = ask_docker(cli, home, 'containers', name) if version else None
    volumes = ask_docker(cli, home, 'volumes', name) if containers is not None else None
    if volumes is None or any(len(r) != 6 for r in containers) or any(len(r) != 3 for r in volumes):
        return {**out, 'answer': 'did not answer'}
    matches, candidates, dashboards = archive_objects(containers, volumes)
    return {**out, 'answered': True, 'answer': 'answered, engine ' + version[0][0], 'matches': matches,
            'candidates': candidates, 'dashboards': dashboards}


def docker_facts(home, chosen):
    out = {'problem': None, 'cli': None, 'contexts': [], 'chosen': chosen}
    out['cli'] = cli = shutil.which('docker', path=search_path(home))
    if not cli:
        return {**out, 'problem': 'no docker command found'}
    rows = ask_docker(cli, home, 'contexts')
    if not rows or any(len(r) != 2 for r in rows):
        return {**out, 'problem': 'the docker command did not list its contexts'}
    out['contexts'] = [ask_context(cli, home, name, endpoint) for name, endpoint in rows]
    if os.environ.get('DOCKER_HOST', '') not in ('', *[endpoint for _, endpoint in rows]):
        out['contexts'].append({**ask_context(cli, home, HOST_ENGINE, ''), 'answer': 'not asked: no context leads to it'})
    if chosen and chosen not in [name for name, _ in rows]:
        out['problem'] = 'context %s is not known to docker' % chosen
    return out


# --- interpreters and folders --------------------------------------------------------------

def python_problem(path):
    """Why this interpreter cannot be pinned, or None. The probe is the one `kit.py python set` runs; it writes nothing."""
    try:
        resolved = kit.interpreter_identity(path)['resolved']
    except (ValueError, OSError) as exc:
        return why(exc)
    try:
        r = subprocess.run([resolved, '-I', '-B', '-c', 'import sys; sys.exit(0 if sys.version_info >= (3, 13) else 1)'],
                           env={}, stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        return '%s could not be started (%s)' % (path, type(exc).__name__)
    return None if r.returncode == 0 else '%s is not Python 3.13 or newer' % path


def folder_problem(path):
    """Why a folder cannot be registered, or None. Git is not started: `project install` holds the full proof."""
    if not path.is_dir():
        return 'the folder does not exist'
    if str(path.resolve()) != str(path):
        return 'the path goes through a symbolic link'
    if not exists(path / '.git'):
        return 'the folder is not a Git checkout root'
    if not (path / '.git').is_dir():
        return 'a linked worktree; give its main checkout'
    return None


def same_folder(path):
    """One key for every spelling of a folder (symbolic link, letter case)."""
    try:
        s = os.stat(path)
    except OSError:
        return str(path)
    return s.st_dev, s.st_ino


# --- the survey ----------------------------------------------------------------------------

class Survey:
    def __init__(self, home, root, wanted, context, capture=(), python=None, new_archive=False, archive_port=None):
        self.home, self.root = Path(os.path.abspath(home)), Path(os.path.abspath(root))
        self.wanted, self.context = [Path(os.path.abspath(p)) for p in wanted], context
        self.state = self.root / kit.STATE
        self.text = Text(self.home, self.root)
        self.rows = []
        self.doc = None            # the validated project list
        self.doc_error = None
        self.config = None         # archive.json with a usable endpoint
        self.config_error = None
        self.grants = {}           # project id -> problems found by the archive probe
        self.checking = False
        self.unconfirmed = set()
        self.archive_state = 'CONFLICT'
        self.new_archive, self.archive_port = new_archive, archive_port
        self.own_archive = None    # archive_init.probe: the archive this command created or may create
        self.locked = None         # why the kit's records cannot be read at all
        self.capture, self.interpreter = list(capture), python
        self.captured = set()      # folder keys of the projects whose capture is wanted
        self.interpreter_problem = None
        self.registration = {'problem': 'the capture registration was not read', 'command': None, 'foreign': []}
        self.codex = None          # projects.codex_health: the kit's own Codex capture, None when it is off
        self.codex_error = None    # why its record or the Codex hooks file cannot be read
        self.codex_foreign = []    # user-level Codex capture hooks the kit did not register
        self.unserved = False      # captured turns that no worker sends, or a worker of the kit that needs a hand
        self.settings_problem = None
        self.unwritable = None     # why the capture hook cannot be written into the user's settings, when it is needed
        self.unfinished = None     # id of the outermost unfinished capture registration
        self.stopped = None        # (step, sentence): where an unfinished phase 1 run stopped
        self.interrupted = False   # a project write stopped; the list is read as its restore will leave it
        self.unfinished_installs, self.enrolment_error = [], None
        self.waiting = set()       # new projects whose own row waits for the owner
        self.docker = None         # docker facts of an earlier survey in the same run
        self.managed_dashboard, self.cards = None, []
        self.dashboard_configured = False
        self.notes = []
        self.waits = []
        self.hook_matches = False
        self.archive_fault = False
        self.dashboard_optional = False

    def add(self, module, state, reason, action=None, project=None):
        row = {'module': module, 'state': state, 'reason': self.text(reason), 'action': self.text(action or ACTIONS[state])}
        if project is not None:
            row['project'] = self.text(project)
        self.rows.append(row)

    def guard(self, module, check, *args, project=None):
        if self.locked:
            return self.add(module, 'CONFLICT', self.locked, project=project)
        try:
            check(*args)
        except Exception as exc:  # one module's failure is a row, never the end of the table
            self.add(module, 'CONFLICT', why(exc), project=project)

    def record(self, name, value):
        """`value` as read from a state file; a file that exists without a record in it is not an absent file."""
        if value is None and exists(self.state / name):
            raise ValueError(name + ' exists but holds no record')
        return value

    def check_readable(self):
        for folder in (self.root, self.state):
            try:
                os.listdir(folder)
                os.stat(os.path.join(folder, '.'))  # listing alone does not prove that the entries can be opened
            except FileNotFoundError:
                return
            except OSError as exc:
                self.locked = 'the kit folder cannot be read: ' + why(exc)

    def run(self, defer_dashboard=False):
        self.check_readable()
        try:
            docker = self.docker = self.docker or docker_facts(self.home, self.context)
        except Exception as exc:
            docker = {'problem': 'docker check failed: ' + why(exc), 'cli': None, 'contexts': [], 'chosen': self.context}
        try:
            self.interrupted = exists(self.state / projects.MARKER)
            if self.interrupted:
                raw = self.restored(projects.LIST)
                self.doc = None if raw is None else projects.validate(projects.strict(raw))
            else:
                self.doc = self.record(projects.LIST, projects.load(self.root))
            if not self.interrupted:
                self.lost_list()
        except Exception as exc:
            self.doc_error = why(exc)
        try:
            self.unfinished_installs = self.enrolments()
        except Exception as exc:
            self.enrolment_error = why(exc)
        unknown = self.wanted_captures()
        for module, check in (('kit', self.kit), ('python pin', self.python), ('instructions', self.instructions),
                              ('skills', self.skills), ('agents', self.agents), ('routing', self.routing)):
            self.guard(module, check)
        self.name_stop()
        self.guard('archive', self.archive, docker)
        self.guard('archive configuration', self.archive_configuration)
        self.guard('project list', self.projects)
        for name in unknown:
            self.add('project', 'CONFLICT', UNKNOWN_LISTING if self.doc_error else 'no listed project has this name',
                     'give the folder of the project with --project', project=name)
        self.guard('capture registration', self.capture_registration)
        self.guard('claude capture', self.claude_capture)
        self.guard('codex capture', self.codex_capture)
        self.guard('capture worker', self.capture_worker)
        self.guard('search', self.search)
        self.guard('handoff', self.handoff)
        if not defer_dashboard:
            self.guard('dashboard', self.dashboard, docker)
        self.block_dependants()
        try:
            facts = host_facts(self.home, docker)
        except Exception as exc:
            facts = [('host', 'not read: ' + why(exc))]
        self.add_notes(dict(facts))
        return {'status': 'OK', 'host': [{'fact': self.text(n), 'value': self.text(v)} for n, v in facts], 'modules': self.rows,
                'notes': [self.text(n) for n in self.notes]}

    def add_notes(self, facts):
        # A pending capture registration may still own its temporary files; its rollback comes first.
        left = [] if self.locked or self.unfinished else host.leftovers(self.root, self.home)
        if left:
            self.notes.append('temporary files of an interrupted write, to check and remove by hand: ' + names(left))
        if 'not found; Windows side: ' in facts.get('claude', '') and not facts['claude'].endswith('not found'):
            self.waits.append('Claude Code was found only on the Windows side: its sessions there do not run the hooks of this home, '
                              'so nothing of them is captured')
        worker = next((r['state'] for r in self.rows if r['module'] == 'capture worker'), None)
        on = any(e['capabilities']['capture']['channel'] == 'global' for e in self.entries())
        if self.config and self.config['worker'] == {'kind': 'none'} and (on or self.captured) and worker not in ('PRESENT', 'EXTERNAL'):
            self.waits.append('worker kind none: until a worker runs, each turn sends one queued item, so a backlog does not shrink by itself')
        if facts.get('systemd lingering') == 'off' and worker in ('PRESENT', 'MISSING', 'STOPPED', 'PARTIAL', 'OUTDATED'):
            self.waits.append('systemd lingering is off: the capture worker stops when your last session ends; `loginctl enable-linger` keeps it running')

        self.notes.extend(self.waits)

    def restored(self, name):
        """The bytes of a state file after the restore of the interrupted write, so that the preview knows what follows it."""
        folder = self.state / projects.BACKUPS / projects.private_json(self.state / projects.MARKER)['op']
        for entry in projects.private_json(folder / 'op.json').get('files', []):
            if Path(entry['path']) == self.state / name:
                return None if entry['before'] is None else kit.regular(folder / entry['before']['sha256'])
        return kit.regular(self.state / name)

    def enrolments(self):
        """Installs that asked the archive for something and did not finish; one whose id is listed is finished."""
        if not self.interrupted:
            rows = projects.enrolments(self.root, self.doc)
            self.record(projects.ENROLMENTS, projects.private_json(self.state / projects.ENROLMENTS))  # `null` is no record
            return rows
        raw = self.restored(projects.ENROLMENTS)  # bytes the kit checked before it backed them up
        listed = {e['id'] for e in self.entries()}
        return [row for row in (projects.strict(raw)['enrolments'] if raw else []) if row['id'] not in listed]

    def enrolment(self, path):
        """The unfinished install of this folder, or None."""
        return next((row for row in self.unfinished_installs if same_folder(row['root']) == same_folder(path)), None)

    def new_name(self, path):
        """The name a new project gets; an unfinished install keeps the one it started with."""
        row = self.enrolment(path)
        return row['name'] if row else path.name

    def lost_list(self):
        """An absent project list with traces of one is unknown, not empty."""
        if self.doc is not None:
            return
        contracts = self.state / 'search-contracts'
        routes = kit.regular(self.root / archive.SEARCH_CLIENT.replace('archive_search.py', 'search-routes.json'))
        found = [name for name, here in (
            ('search routes', archive.routes_doc(routes)['projects']),
            ('search contracts', exists(contracts) and os.listdir(contracts)),
            ('a capture registration', exists(self.state / projects.CAPTURE_REG)),
            ('a kept backup of it', any(Path(f['path']) == self.state / projects.LIST and f['before'] is not None
                                        for f in self.backed_up()))) if here]
        if found:
            raise ValueError('it is absent, but these belong to listed projects: ' + ', '.join(found)
                             + '; restore it, or run `kit.py project migrate`')

    def wanted_captures(self):
        """Resolve --capture names and folders. A folder that is not listed is a new project. Returns unknown names."""
        listed, unknown = {e['name']: Path(e['root']) for e in self.entries()}, []
        for value in self.capture:
            if value in listed:
                self.captured.add(same_folder(listed[value]))
            elif os.sep in value:
                self.wanted.append(Path(os.path.abspath(value)))
            else:
                unknown.append(value)
        self.captured.update(same_folder(p) for p in self.wanted)
        return unknown

    def block_dependants(self):
        conflicts = {r['module'] for r in self.rows if 'project' not in r and (r['state'] == 'CONFLICT' or (
            r['module'] in ('archive', 'archive configuration') and r['state'] not in ('PRESENT', 'EXTERNAL')))}

        def blockers(module):
            for need in NEEDS.get(module, ()):
                if need in conflicts:
                    yield need
                yield from blockers(need)
        for row in self.rows:
            found = list(dict.fromkeys(blockers(row['module'])))
            if found and row['state'] in ('MISSING', 'OUTDATED', 'PARTIAL') and row['module'] not in ('archive', 'archive configuration'):
                row['action'] = 'waits for: ' + ', '.join(found)

    def entries(self):
        return self.doc['projects'] if self.doc else []

    def new_projects(self):
        listed = {same_folder(e['root']) for e in self.entries()}
        new = {}
        for p in self.wanted:
            new.setdefault(same_folder(p), p)
        return [p for key, p in new.items() if key not in listed]

    # --- phase 1 modules ---

    def kit(self):
        problems = host.on_drive(host.kit_places(self.home, self.root))
        if problems:
            return self.add('kit', 'CONFLICT', '; '.join(problems))
        state = host.kit_state(self.root)
        run = host.load_run(self.root)
        steps_done = run is None or all(v in ('DONE', 'SKIPPED') for v in run['steps'].values())
        self.stopped = None if steps_done else host.stopped_step(run)
        if state == 'recover' or (not steps_done and state != 'other'):
            return self.add('kit', 'PARTIAL', 'an install or update of this kit was interrupted')
        if state == 'fresh':
            return self.add('kit', 'MISSING', 'no kit at the given folder')
        left = host.kit_strays(self.root) if state == 'other' else []
        if left:
            return self.add('kit', 'CONFLICT', 'temporary files of an interrupted write are in the way: ' + names(left),
                            'check that they are temporary files, remove them, then run setup again')
        if state == 'other':
            return self.add('kit', 'CONFLICT', 'the folder is not empty and its kit records are missing or contradictory')
        installed = kit.current(self.root)
        drift = [n for n, recorded in sorted(installed['files'].items()) if kit.signature(self.root / n) != recorded]
        if drift:
            return self.add('kit', 'CONFLICT', '%d installed files differ from the kit record: %s' % (len(drift), names(drift, 3)))
        manifest = json.loads((CLONE / 'release-manifest.json').read_text())
        have = host.installed_components(self.root)
        clone = {f['path']: f['sha256'] for f in manifest['files'] if f['component'] in have}
        clone.update({n: host.sha256_file(CLONE / n) for n in ('release-manifest.json', 'checksums.sha256')})
        files = {n: s['sha256'] for n, s in installed['files'].items()}
        changed = sum(files.get(n) != clone.get(n) for n in set(files) | set(clone))
        absent = [c for c in COMPONENTS if c not in have]
        reasons = (['%d files differ from this clone' % changed] if changed else []) + (
            ['components not installed: ' + ', '.join(absent)] if absent else []) + [
            kit.package_step(c) for c in have if c in kit.RETIRED] + [
            'component %s was removed' % c for c in have if c in kit.REMOVED]
        if reasons:
            return self.add('kit', 'OUTDATED', '; '.join(reasons))
        self.add('kit', 'PRESENT', 'same files as this clone, records match')

    def name_stop(self):
        """The kit row and the row of the module whose step stopped say where and why."""
        if self.stopped is None:
            return
        step, sentence = self.stopped
        for row in self.rows:
            if row['module'] in ('kit', STEP_MODULES.get(step, step)):
                row['reason'] = self.text(row['reason'] + '; ' + sentence)

    def python(self):
        """Also decides self.interpreter: the Python the actions use, or None with the reason in the row."""
        given, self.interpreter = self.interpreter, None
        pin = kit.read_pin(self.root)
        if pin is not None:
            try:
                kit.approved_interpreter(self.root)
            except (ValueError, OSError) as exc:
                return self.add('python pin', 'CONFLICT', why(exc), 'review it, then `kit.py python set`')
            if given is not None and str(given) != pin['path']:
                return self.add('python pin', 'CONFLICT', '--python differs from the pinned interpreter',
                                'leave --python out, or change the pin with `kit.py python set`')
            self.interpreter = pin['path']
            return self.add('python pin', 'PRESENT', 'the pinned interpreter is unchanged')
        run = host.load_run(self.root)
        if given is None and run is not None and host.open_run(run):
            given = (run['inputs'].get('python') or {}).get('path')  # an unfinished run is continued with its own interpreter
        recorded = self.recorded_interpreters()
        if recorded and set(recorded) != {str(given)}:
            action = ('give the recorded one with --python ' + recorded[0] if len(recorded) == 1 else
                      'rebuild those registrations with one interpreter first; a pin refuses every other one')
            return self.add('python pin', 'WAITING_OWNER', 'no pin, and registrations of this kit already use: ' + ', '.join(recorded), action)
        refused = None
        for name in PYTHONS if given is None else (str(given),):
            found = shutil.which(name, path=search_path(self.home)) if given is None else name
            if not found or (given is None and not re.search(r'python3\.(1[3-9]|[2-9]\d)$', os.path.realpath(found))):
                continue
            problem = python_problem(found)
            if problem is None:
                self.interpreter = found
                return self.add('python pin', 'MISSING', 'no pin; %s can be pinned' % found)
            refused = refused or problem
        reason = 'no pin and no Python 3.13 or newer found' if refused is None else 'no pin; refused: ' + refused
        action = 'install Python 3.13 or newer' + ('' if refused is None else ' at a path that passes the trust check')
        if sys.platform.startswith('linux'):
            action = 'install Python 3.13 or newer ' + self.python_place()
        self.add('python pin', 'WAITING_OWNER', reason, action)

    def recorded_interpreters(self):
        """Interpreters that capture (Claude Code and Codex), its workers or the reminder of this kit were registered with."""
        found = set()
        registration = projects.private_json(self.state / projects.CAPTURE_REG)
        if registration is not None:
            found.add(registration['spec']['python'])
        config = projects.private_json(self.state / archive.CONFIG)
        if config is not None and config['worker'].get('python'):
            found.add(config['worker']['python'])
        worker = projects.private_json(self.state / archive.WORKERS)
        if worker is not None:
            found.add(worker['python'])
        codex = projects.private_json(self.state / projects.CODEX_STATE)
        if codex is not None:
            found.update(map(projects.codex_python, codex['hook']['commands'].values()))
        for f in ('.claude/settings.json', '.codex/hooks.json'):
            for command in hook_commands(self.home / f, *CLAUDE_HOOKS, *REMINDER_HOOKS):
                first = shlex.split(command)[0]
                if str(self.root) + os.sep in command and Path(first).name.startswith('python'):
                    found.add(first)
        return sorted(found)

    def python_place(self):
        """Linux: where the owner can install Python. Only a folder that passes the trust walk now is named."""
        for folder in PYTHON_PLACES + (self.home / '.local', self.home):
            try:
                interpreter_trust.trusted_folder(folder)
            except (ValueError, OSError):
                continue
            return ('in or below %s: this folder passes the trust check now; keep new folders there writable only by you '
                    'or root, then run setup again to check the interpreter itself' % folder)
        return ('at a path where every folder is owned by root or you, not writable by group or others, and without an '
                'ACL; none of the usual folders passes now')

    def instructions(self):
        instruction_update.check_home(kit, self.home, self.root)
        recovery = instruction_update.recovery_state(kit, self.root)
        if recovery['state'] == 'PENDING' and not host.capture_transaction(self.root, recovery['id']):
            run = host.load_run(self.root)
            if run is None or not host.open_run(run):
                return self.add('instructions', 'CONFLICT', 'an instruction update that this command did not start was interrupted',
                                'roll it back: kit.py rollback --root KIT --transaction ' + recovery['id'])
            return self.add('instructions', 'PARTIAL', 'an instruction update was interrupted')
        if recovery['state'] == 'AMBIGUOUS':
            return self.add('instructions', 'CONFLICT', 'the instruction update records are contradictory')
        registration = instruction_update.private_json(kit, self.state / projects.INSTRUCTION_REG)
        if registration is None:
            foreign = host.foreign_entries(self.home)
            if foreign:
                return self.add('instructions', 'CONFLICT', 'entry files not written by the kit: ' + names(map(str, foreign)),
                                'they are never overwritten; use the reviewed migration in docs/reference/managed-kit-connections/migration.md '
                                '(`kit.py update --instruction-spec`) or move them aside')
            return self.add('instructions', 'MISSING', 'no global entry files')
        if registration['spec'].get('home') != str(self.home):
            return self.add('instructions', 'CONFLICT', 'the kit is registered for another home')
        _, targets = instruction_update.validate_spec(kit, self.root, registration['spec'])
        plan = instruction_update.host_plan(kit, self.root, targets, registered=True)
        if any(e['before'] != e['after'] for e in plan):
            return self.add('instructions', 'OUTDATED', 'registered entry files differ from what this clone writes')
        self.add('instructions', 'PRESENT', '%d registered entries match' % len(plan))

    def skills(self):
        plan = steps.plan_skills(kit, self.root, self.home)
        if plan['status'] == 'BLOCKED':
            return self.add('skills', 'CONFLICT', 'shared folder: %s, Claude link: %s' % (plan['shared'], plan['link']))
        if (plan['shared'], plan['link']) != ('dir', 'ok'):
            return self.add('skills', 'MISSING', 'shared folder: %s, Claude link: %s' % (plan['shared'], plan['link']))
        count, aliases, unlinked = steps.skill_problems(self.root, self.home)
        taken = [n for n in unlinked if os.path.lexists(self.home / '.agents/skills' / n)]
        if taken:
            return self.add('skills', 'CONFLICT', '%d names hold something other than this kit\'s skill: %s' % (len(taken), names(taken)))
        if unlinked or not count:
            return self.add('skills', 'PARTIAL', '%d of %d skills are not linked' % (len(unlinked), count + aliases) if count
                            else 'the shared folder exists but the kit has no skills')
        self.add('skills', 'PRESENT', '%d skills and %d aliases linked' % (count, aliases))

    def agents(self):
        folder = self.home / '.claude/agents'
        owned = steps.load_owned(kit, self.root)
        found = {n: steps.recorded_state(kit, owned, folder / n) or ('foreign' if os.path.lexists(folder / n) else 'absent')
                 for n in steps.AGENT_FILES}
        seen = set(found.values())
        if 'changed' in seen:
            return self.add('agents', 'CONFLICT', 'installed agent files were replaced: ' + names(n for n, s in found.items() if s == 'changed'))
        if 'staged' in seen:
            return self.add('agents', 'PARTIAL', 'an agent file was not published')
        if seen == {'published'}:
            return self.add('agents', 'PRESENT', '%d owner agents, records match' % len(found))
        if seen == {'foreign'}:
            return self.add('agents', 'EXTERNAL', '%d owner agents exist, not installed by the kit' % len(found))
        self.add('agents', 'WAITING_OWNER', 'not installed: ' + names(n for n, s in found.items() if s == 'absent'),
                 'optional: give the private agents folder to phase1 with --agents')

    def routing(self):
        plan = steps.plan_routing(kit, self.root)
        if plan['status'] == 'CREATE':
            return self.add('routing', 'MISSING', 'no model routing file')
        unbound = sorted(r for r, s in plan['roles'].items() if s != 'CONFIGURED')
        if unbound:
            return self.add('routing', 'CONFLICT', 'roles without a model: ' + ', '.join(unbound))
        if plan['status'] == 'DIFFERENT':
            return self.add('routing', 'EXTERNAL', 'every role has a model; the file differs from the preset and is kept')
        self.add('routing', 'PRESENT', 'matches the preset')

    # --- archive ---

    def archive_evidence(self):
        """What says an archive was connected to this kit. Anything unreadable counts as evidence."""
        found = []

        def look(label, check):
            try:
                if check():
                    found.append(label)
            except Exception:
                found.append(label + ' (unreadable)')
        if self.doc_error:
            found.append('the project list (unreadable)')
        look('archive records in the project list', lambda: any('archive' in e for e in self.entries()))
        look('capture routes in the project list', lambda: self.doc and self.doc['routes'])
        look('an interrupted project write', lambda: exists(self.state / projects.MARKER))
        look('backups of archive files', self.archive_backups)
        look('a capture registration', lambda: exists(self.state / projects.CAPTURE_REG))
        look('search routes', lambda: archive.routes_doc(kit.regular(self.root / archive.SEARCH_CLIENT.replace(
            'archive_search.py', 'search-routes.json')))['projects'])
        contracts = self.state / 'search-contracts'
        look('search contracts', lambda: exists(contracts) and os.listdir(contracts))
        look('Claude capture hooks', lambda: hook_commands(self.home / '.claude/settings.json', *CLAUDE_HOOKS))
        look('Codex capture hooks', lambda: hook_commands(self.home / '.codex/hooks.json', *CODEX_HOOKS))
        if sys.platform == 'darwin':
            agents = self.home / 'Library/LaunchAgents'
            look('capture LaunchAgents', lambda: exists(agents) and any(
                n.startswith(archive.LABEL.format(name='')) for n in os.listdir(agents)))
        return found

    def archive_backups(self):
        """Whether a kept project write touched the archive configuration, search routes or search contracts."""
        return any(path.name in (archive.CONFIG, 'search-routes.json') or path.parent.name == 'search-contracts'
                   for path in (Path(f['path']) for f in self.backed_up()))

    def backed_up(self):
        """File entries of every kept project write. A folder without op.json is a write that stopped before it began."""
        folder = self.state / projects.BACKUPS
        for op in sorted(os.listdir(folder)) if exists(folder) else []:
            if re.fullmatch('[0-9a-f]{32}', op) and exists(folder / op / 'op.json'):
                yield from projects.private_json(folder / op / 'op.json')['files']

    def archive(self, docker):
        path = self.state / archive.CONFIG
        try:
            config = self.record(archive.CONFIG, projects.private_json(path))
            if config is not None:
                archive.check_endpoint(config)
        except Exception as exc:
            self.config_error = why(exc)
            return self.add('archive', 'CONFLICT', 'archive.json cannot be used: ' + self.config_error)
        self.config = config
        import archive_init  # it imports this module
        found = self.own_archive = archive_init.probe(self.home, self.root, () if config is not None else self.archive_evidence(),
                                                      self.context, self.new_archive, self.archive_port, docker)
        if config is not None and (self.new_archive and found is None or self.archive_port not in (
                None, urllib.parse.urlsplit(config['endpoint']).port)):  # repeating the command that created it is no mistake
            self.notes.append('--new-archive and --archive-port do nothing here: this kit is already connected to an archive')
        if found is None:
            return self.recorded_archive()
        if found['state'] == 'PRESENT' and config is not None:
            return self.check_grants('PRESENT', archive.Server(config, timeout=HTTP_TIMEOUT), [found['reason']])
        self.archive_state = found['state']
        action = found.get('action') or {'create': 'create it', 'finish': 'finish it, or delete it and create it again', 'start': 'start it'}.get(found['do'])
        if found['refused']:
            action = 'left out: see the reasons'
        elif found['state'] == 'CONFLICT' and config is None:
            action = 'if this is your archive, record it with `kit.py project archive`; otherwise look at the reason'
        self.add('archive', found['state'], '; '.join([found['reason'], *found['notes']]), action)

    def recorded_archive(self):
        """An archive in archive.json without a record of this command is EXTERNAL."""
        port = urllib.parse.urlsplit(self.config['endpoint']).port
        server = archive.Server(self.config, timeout=HTTP_TIMEOUT)
        try:
            code, report = server.request('GET', '/health')
        except archive.Blocked:
            self.archive_state = 'STOPPED'
            return self.add('archive', 'STOPPED', 'recorded on port %d, does not answer' % port,
                            'start the existing archive; a second one is never installed')
        except Exception:
            code, report = 200, None
        # Credentials are sent only after the answer looks like the archive's own health report.
        flags = ('mongo_enabled', 'mongo_up', 'postgres_enabled', 'postgres_up', 'capture_enabled', 'registry_blocked')
        if code != 200 or not isinstance(report, dict) or not isinstance(report.get('mode'), str) \
                or any(type(report.get(f)) is not bool for f in flags):
            return self.add('archive', 'CONFLICT', 'port %d answers (HTTP %d), but not with an archive health report' % (port, code))
        if report['registry_blocked'] or (report.get('ingestion') or {}).get('blocked'):
            return self.add('archive', 'CONFLICT', 'answers on port %d, but reports itself blocked' % port)
        notes = ['answers on port %d, mode %s' % (port, report['mode'])]
        notes += [db + ' is down' for db in ('mongo', 'postgres') if report[db + '_enabled'] and not report[db + '_up']]
        if not report['capture_enabled']:
            notes.append('capture is disabled in the server')
        self.archive_fault = len(notes) > 1
        self.check_grants('EXTERNAL', server, notes)

    def check_grants(self, state, server, notes):
        """The row of an archive that works: do the recorded grants work too?"""
        self.unconfirmed.clear()
        for e in self.entries():
            if 'archive' in e:
                try:
                    self.grants[e['id']] = archive.probe(server, e['id'], e['archive'], setup=not self.checking)
                except archive.GrantUnavailable:
                    self.unconfirmed.add(e['id'])
                    self.grants[e['id']] = [archive.GRANT_TIMEOUT]
                except Exception as exc:
                    self.grants[e['id']] = ['grant check failed: ' + why(exc)]
        good = sum(not problems for problems in self.grants.values())
        if self.unconfirmed:
            self.archive_state = state
            notes.append(archive.GRANT_TIMEOUT + ' for ' + names(e['name'] for e in self.entries() if e['id'] in self.unconfirmed))
            if good + len(self.unconfirmed) < len(self.grants):
                return self.add('archive', 'CONFLICT', '; '.join(notes + ['some recorded grants failed validation']))
            return self.add('archive', 'WAITING_OWNER', '; '.join(notes), archive.RETRY_GRANTS)
        if self.grants and not good:
            return self.add('archive', 'CONFLICT', '; '.join(notes + ['none of the %d recorded projects has a working grant' % len(self.grants)]))
        notes.append('grants confirmed for %d of %d recorded projects' % (good, len(self.grants)) if self.grants else
                     'no recorded grant, so access is not proven')
        self.archive_state = state
        self.add('archive', state, '; '.join(notes))

    def archive_configuration(self):
        if sys.platform.startswith('linux') and not (self.config_error or self.doc_error):
            problems = host.on_drive(host.secret_places(self.root))
            if problems:
                return self.add('archive configuration', 'CONFLICT', '; '.join(problems))
        if self.config_error:
            return self.add('archive configuration', 'CONFLICT', self.config_error)
        if self.config is None:
            if self.archive_state == 'CONFLICT':
                return self.add('archive configuration', 'CONFLICT', 'absent, and the archive state is unclear', 'when the archive row is settled, ' + ARCHIVE_STEP)
            return self.add('archive configuration', 'MISSING', 'no archive.json',
                            ARCHIVE_STEP if self.archive_state == 'WAITING_OWNER' else 'connect this kit when the archive works')
        try:
            archive.check_config(self.root, self.config)
        except Exception as exc:
            return self.add('archive configuration', 'CONFLICT', why(exc))
        self.add('archive configuration', 'PRESENT', 'valid; worker kind: ' + self.config['worker']['kind'])

    def without_archive(self):
        """The state and reason of a recorded capture or search route whose archive gave no answer, or None."""
        if self.archive_state in ('EXTERNAL', 'PRESENT'):
            return None
        return ('STOPPED', 'recorded; the archive does not answer') if self.archive_state == 'STOPPED' else (
            'CONFLICT', 'recorded; the archive state is unclear')

    # --- projects ---

    def projects(self):
        if self.doc_error:
            self.add('project list', 'CONFLICT', 'projects.json cannot be used: ' + self.doc_error)
        elif os.path.lexists(self.state / projects.MARKER):
            self.add('project list', 'PARTIAL', 'a project write was interrupted', 'the next `kit.py project` write restores it')
        elif self.enrolment_error and not self.entries():
            self.add('project list', 'CONFLICT', self.enrolment_error)
        elif not self.entries() and not self.wanted:
            self.add('project list', 'MISSING', 'no project is registered', 'name at least one with --project PATH')
        elif not self.entries():
            self.add('project list', 'MISSING', 'no project is registered')
        else:
            self.add('project list', 'PRESENT', '%d registered' % len(self.entries()) + (
                '; ' + self.enrolment_error if self.enrolment_error else ''))
        for e in self.entries():
            self.guard('project', self.checkout, Path(e['root']), e['name'], True, project=e['name'])
        for p in self.new_projects():
            self.guard('project', self.checkout, p, self.new_name(p), False, project=self.new_name(p))
        named = {same_folder(p) for p in self.new_projects()}
        listed = {same_folder(e['root']) for e in self.entries()}
        for row in self.unfinished_installs:
            if same_folder(row['root']) in listed:
                self.notes.append('an unfinished install of the listed project %s is recorded under another id; %s' % (row['name'], DROP))
            elif same_folder(row['root']) not in named:
                self.add('project', 'PARTIAL', 'its install was interrupted; it was not named here, so nothing is done with it',
                         'finish it by naming its folder with --project, or ' + DROP, row['name'])

    def checkout(self, path, name, listed):
        problem = folder_problem(path)
        if problem:
            return self.add('project', 'CONFLICT', problem, project=name)
        if not listed and self.doc_error:
            return self.add('project', 'CONFLICT', UNKNOWN_LISTING, project=name)
        if not listed and self.enrolment_error:
            return self.add('project', 'CONFLICT', self.enrolment_error, project=name)
        started = None if listed else self.enrolment(path)
        taken = [e['name'] for e in self.entries()] + [self.new_name(p) for p in self.new_projects() if p != path] + [
            row['name'] for row in self.unfinished_installs if row is not started]
        if not listed and (name in taken or not projects.NAME.fullmatch(name)):
            return self.add('project', 'CONFLICT', 'its folder name is %s' % ('taken by another project' if name in taken else 'not a valid project name'),
                            'owner step: `kit.py project install --name NAME` for it, then name it here again', name)
        try:
            kind = interpreter_trust.drive_mount(path)
            unproven = 'on %s: kit writes there are not proven yet' % host.mount_name(kind) if kind else None
        except OSError as exc:
            unproven = 'its file system cannot be determined, so kit writes there are not proven: ' + why(exc)
        if not listed and unproven:
            self.waiting.add(same_folder(path))
            return self.add('project', 'WAITING_OWNER', 'not in the project list; ' + unproven,
                            'prove kit writes on this file system first, or use a checkout on the Linux file system', project=name)
        if started:
            return self.add('project', 'PARTIAL', 'its install was interrupted', 'repeat the same `kit.py project install`', name)
        if not listed:
            return self.add('project', 'MISSING', 'not in the project list', project=name)
        self.add('project', 'PRESENT', 'registered, checkout present; its managed block is not compared here'
                 + ('; ' + unproven if unproven else ''), project=name)

    # --- capture ---

    def new_capture(self, module, check, *args):
        """Capture rows of the projects given with --project that are not listed yet."""
        def one(p):
            problem = (UNKNOWN_LISTING if self.doc_error else self.enrolment_error) or folder_problem(p)
            if problem:
                return self.add(module, 'CONFLICT', problem, project=self.new_name(p))
            if same_folder(p) in self.waiting:
                return self.add(module, 'WAITING_OWNER', 'kit writes in this project are not proven yet', 'waits for: project', project=self.new_name(p))
            check(p, *args)
        for p in self.new_projects():
            self.guard(module, one, p, project=self.new_name(p))

    def unfinished_capture(self):
        """The outermost capture transaction that did not finish: (id or None, whether one exists). None as id: a kit
        update owns it. Without a marker only what refuses a new registration counts; other receipts are history."""
        ended = ('APPLIED', 'ROLLED_BACK')
        marker = projects.private_json(self.state / instruction_update.PENDING)
        for path in sorted((self.state / instruction_update.RECEIPTS).glob('*.json')):
            if host.capture_transaction(self.root, path.stem) and (
                    marker == {'id': path.stem} or instruction_update.read_receipt(kit, path)['status'] not in ended):
                return path.stem, True
        inner = projects.private_json(self.state / capture_update.PENDING)
        if marker is not None:
            return None, inner is not None
        registered = exists(self.state / projects.CAPTURE_REG)
        for path in sorted((self.state / capture_update.RECEIPTS).glob('*.json')):
            if inner == {'id': path.stem} or (not registered and kit.read_tx(path)['status'] not in ended):
                return path.stem, True
        return None, inner is not None

    def claude_registration(self):
        """(problem or None, registered hook command or None) of the kit's global Claude capture."""
        registration = self.record(projects.CAPTURE_REG, projects.private_json(self.state / projects.CAPTURE_REG))
        if registration is None:
            return None, None
        connector = projects._load('_detect_connect_capture', CLONE / 'tools/connect-capture.py')
        paths = connector.validate_spec(registration['spec'], check_interpreter=False)
        record = connector.current(paths)
        if record is None:
            return 'the capture registration has no record', None
        if not self.interrupted:  # the restore puts the mapping back with the list
            projects.check_mapping(self.root, projects.capture_context(self.root), self.doc)
        self.hook_matches = (paths['managed_root'] == self.root and paths['home'] == self.home
                             and record['command'] == connector.command(paths))
        return None, record['command']

    def capture_registration(self):
        """The kit's one global Claude Code Stop hook with its mapping."""
        self.unfinished, partial = self.unfinished_capture()
        if partial:
            self.registration['problem'] = 'its registration was interrupted'
            return self.add('capture registration', 'PARTIAL', 'a capture registration or its update was interrupted',
                            'roll it back, then register again' if self.unfinished else 'continue the kit update that owns it')
        try:
            problem, command = self.claude_registration()
        except Exception as exc:
            problem, command = why(exc), None
        settings = self.home / '.claude/settings.json'
        foreign = [c for c in hook_commands(settings, *CLAUDE_HOOKS) if c != command]
        if not problem and command is None and exists(settings):
            try:  # the writer is stricter than the reader: it takes no blank file and no "hooks" that is not an object
                projects.hook_doc(kit.regular(settings))
            except ValueError as exc:
                problem = self.settings_problem = ('the capture hook cannot be written into %s (%s): write {} into a blank file, or '
                                                   'remove the empty "hooks" key' % (settings, why(exc)))
        self.registration = {'problem': problem, 'command': command, 'foreign': foreign}
        if problem:
            return self.add('capture registration', 'CONFLICT', problem)
        if foreign:
            return self.add('capture registration', 'EXTERNAL', '%d user-level capture hooks the kit did not register' % len(foreign))
        if command:
            return self.add('capture registration', 'PRESENT', 'the hook is registered and its mapping matches the project list')
        self.add('capture registration', 'MISSING', 'no global capture hook',
                 'install' if self.captured else 'registered with the first project whose capture is wanted')

    def claude_capture(self):
        problem, command, foreign = (self.registration[n] for n in ('problem', 'command', 'foreign'))
        if not self.entries() and not self.new_projects():
            if self.doc_error:
                self.add('claude capture', 'CONFLICT', 'the project list cannot be read')
            else:
                self.add('claude capture', 'MISSING', 'no project yet')
        for e in self.entries():
            self.guard('claude capture', self.claude_project, e, problem, command, project=e['name'])
        self.new_capture('claude capture', self.claude_new)

    def claude_new(self, p):
        if project_hooks(p, *CLAUDE_HOOKS):
            self.note_own_hook(self.new_name(p))
            return self.add('claude capture', 'EXTERNAL', 'captured by the project\'s own hook', project=self.new_name(p))
        self.claude_wanted(self.new_name(p), 'a new project gets capture on')

    def note_own_hook(self, name):
        self.notes.append('project %s was named, but it has its own Claude capture hook, so nothing is turned on for it; whether that '
                          'hook works is not checked' % name)

    def claude_wanted(self, name, reason):
        """Capture that is not on yet and is asked for."""
        self.unwritable = self.settings_problem
        if self.registration['foreign'] or (self.registration['problem'] and not self.partial_registration()):
            return self.add('claude capture', 'CONFLICT', 'user-level capture is unclear, so this project may be captured already', project=name)
        self.add('claude capture', 'MISSING', reason, project=name)

    def partial_registration(self):
        return any(r['module'] == 'capture registration' and r['state'] == 'PARTIAL' for r in self.rows)

    def claude_project(self, e, problem, command):
        capture, name = e['capabilities']['capture'], e['name']
        local = e['id'] in projects.local_hook_ids(Path(e['root']))
        wanted = same_folder(e['root']) in self.captured
        own = capture['channel'] != 'global' and local or not capture['enabled'] and bool(project_hooks(e['root'], *CLAUDE_HOOKS))
        if own and wanted:
            self.note_own_hook(name)
        if capture['channel'] != 'global' and local:
            return self.add('claude capture', 'EXTERNAL', 'captured by the project\'s own hook', project=name)
        if own:  # also one the kit has no record of
            return self.add('claude capture', 'EXTERNAL', 'the project has its own capture hook; remove that hook first to capture it '
                            'through the kit', project=name)
        if not capture['enabled'] and not wanted:
            return self.add('claude capture', 'OFF', CAPTURE_OFF, project=name)
        if not capture['enabled'] and 'archive' not in e:
            return self.add('claude capture', 'CONFLICT', 'listed without archive access, so capture cannot be turned on', REINSTALL, name)
        if not capture['enabled']:
            return self.claude_wanted(name, 'capture is off and was asked for')
        if capture['channel'] == 'project-local':
            return self.add('claude capture', 'CONFLICT', 'recorded as a project hook, but the hook is absent', project=name)
        if problem or command is None:
            return self.add('claude capture', 'CONFLICT', 'enabled, but the global hook is ' + ('unclear' if problem else 'not registered'), project=name)
        if e['id'] in self.unconfirmed:
            return self.add('claude capture', 'WAITING_OWNER', archive.GRANT_TIMEOUT, archive.RETRY_GRANTS, name)
        broken = [p for p in self.grants.get(e['id'], []) if not p.startswith('search')]
        if broken:
            return self.add('claude capture', 'CONFLICT', '; '.join(broken), project=name)
        gone = self.without_archive()
        if gone:
            return self.add('claude capture', *gone, project=name)
        worker = e['archive']['worker'] if wanted and 'archive' in e else None
        if worker and not archive.worker_loaded(worker):
            return self.add('claude capture', 'PARTIAL', 'capture is on, but its worker is not loaded', 'start the worker', name)
        self.add('claude capture', 'PRESENT', 'hook and route match; ' + (
            'its worker is loaded' if worker else 'whether the worker runs is not checked'), project=name)

    def codex_mapping(self, commands):
        """Mapping rows named by the hooks, or None when a hook does not show its mapping file."""
        catcher = projects._load('_detect_codex_catcher', CLONE / 'runtime/storage/deploy/codex-capture/codex_capture_catcher.py')
        rows = []
        for command in commands:
            files = [t.split('=', 1)[1] for t in shlex.split(command) if t.startswith('AF_CODEX_CATCHER_MAP=')]
            if not files:
                return catcher, None
            rows += catcher.load_mapping(files[0])
        unique = {r['root']: r for r in rows}
        return catcher, sorted(unique.values(), key=lambda r: -len(r['root']))

    def codex_installed(self):
        """Whether this home uses Codex. Phase 1 and the kit's hook writers create ~/.codex themselves, so the folder alone, or
        with only their files in it, proves nothing. In WSL a program of the Windows side reads the hooks of its own home."""
        found = shutil.which('codex', path=search_path(self.home))
        if found and not (is_wsl() and found.startswith('/mnt/')):
            return True
        folder = self.home / '.codex'
        return exists(folder) and bool(set(os.listdir(folder)) - {'AGENTS.md', 'hooks.json', '.DS_Store'})

    def codex_state(self):
        """Reads the kit's own Codex capture. An interrupted write is read as its restore will leave it."""
        try:
            if self.interrupted:
                raw = self.restored(projects.CODEX_STATE)
                ids = projects.codex_ids(projects.strict(raw)) if raw else set()
                self.codex = raw and {'projects': [e['name'] for e in self.entries() if e['id'] in ids], 'stale': 0, 'problem': None,
                                      'fix': None, 'not_run': list(projects.CODEX_EVENTS)}
                # The stopped write may have put the kit's hooks there already; its restore takes them back.
                self.codex_foreign = [c for c in hook_commands(self.home / '.codex/hooks.json', *CODEX_HOOKS)
                                      if not projects.codex_by_kit(self.root, self.home, c)]
            else:
                self.codex = projects.codex_health(self.root, self.doc)
                self.codex_foreign = projects.codex_foreign(projects.codex_record(self.root), self.home)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.codex_error = why(exc)

    def codex_capture(self):
        self.codex_state()
        commands = self.codex_foreign
        catcher, rows = self.codex_mapping(commands) if commands else (None, [])
        if self.codex_error:
            self.add('codex capture', 'CONFLICT', self.codex_error)
        elif commands:
            listed = {e['root'] for e in self.entries()}
            other = len([r for r in rows or [] if r['root'] not in listed])
            self.add('codex capture', 'EXTERNAL', 'user-level hooks the kit did not register; ' + (
                'their mapping file is not visible in the command' if rows is None else
                '%d mapping rows, %d outside the project list' % (len(rows), other)))
        elif self.codex and not self.codex['projects']:
            self.add('codex capture', 'CONFLICT', self.codex['problem'] or 'its hooks are registered, but no project is captured', self.codex['fix'])
        elif not self.entries() and not self.new_projects():
            if self.doc_error:
                self.add('codex capture', 'CONFLICT', 'the project list cannot be read')
            else:
                self.add('codex capture', 'MISSING', 'no project yet')
        if self.codex and self.codex['stale']:
            self.notes.append('%d Codex mapping rows belong to projects that are not in the list any more; the next write of the list drops them'
                              % self.codex['stale'])
        for e in self.entries():
            self.guard('codex capture', self.codex_project, Path(e['root']), e['name'], e, catcher, rows, project=e['name'])
        self.new_capture('codex capture', lambda p: self.codex_project(p, self.new_name(p), None, catcher, rows))

    def codex_own(self, name):
        """Whether the kit's own Codex capture has this listed project."""
        return self.codex is not None and name in self.codex['projects']

    def codex_project(self, root, name, e, catcher, rows):
        foreign = hook_commands(root / '.codex/hooks.json', *CODEX_HOOKS) or (rows and catcher.select_project(str(root), rows))
        own = e is not None and self.codex_own(name)
        if foreign and own:
            return self.add('codex capture', 'CONFLICT', 'captured by the kit and by a hook the kit did not register: every turn is captured '
                            'twice; remove one of the two', project=name)
        if foreign:
            return self.add('codex capture', 'EXTERNAL', 'captured by hooks the kit did not register', project=name)
        if rows is None and not own:
            return self.add('codex capture', 'CONFLICT', 'a hook exists, but which projects it captures is not visible', project=name)
        if self.codex_error:
            return self.add('codex capture', 'CONFLICT', 'whether Codex is captured here already cannot be read', project=name)
        if own:
            return self.codex_enabled(e)
        if self.codex_foreign:
            return self.add('codex capture', 'OFF' if e else 'MISSING', CODEX_FOREIGN, 'none', name)
        if e and same_folder(root) not in self.captured:
            return self.add('codex capture', 'OFF', CAPTURE_OFF, project=name)
        if not self.codex_installed():
            return self.add('codex capture', 'OFF', 'Codex was not found for this home: no codex command, and nothing of Codex in ~/.codex', project=name)
        claude = next((r['state'] for r in self.rows if r['module'] == 'claude capture' and r.get('project') == self.text(name)), None)
        if claude == 'EXTERNAL' or (e and 'archive' not in e):
            return self.add('codex capture', 'OFF', 'the kit does not manage Claude capture for this project, so there is no capture '
                            'credential that Codex capture could use', project=name)
        self.add('codex capture', 'MISSING', ('off, and it was asked for' if e else 'a new project gets it on') + self.codex_elsewhere(), project=name)

    def codex_elsewhere(self):
        folder = os.environ.get('CODEX_HOME')
        if not folder or os.path.realpath(folder) == os.path.realpath(self.home / '.codex'):
            return ''
        return '; CODEX_HOME is set to %s: Codex reads its hooks in that folder and never runs the ones in ~/.codex' % folder

    def codex_enabled(self, e):
        """The row of a project that the kit captures. It works once both hooks have run: Codex trust itself is not readable."""
        name = e['name']
        if self.codex['problem']:
            return self.add('codex capture', 'CONFLICT', self.codex['problem'], self.codex['fix'], name)
        if e['id'] in self.unconfirmed:
            return self.add('codex capture', 'WAITING_OWNER', archive.GRANT_TIMEOUT, archive.RETRY_GRANTS, name)
        broken = [p for p in self.grants.get(e['id'], []) if not p.startswith('search')]
        if broken:
            return self.add('codex capture', 'CONFLICT', '; '.join(broken), project=name)
        gone = self.without_archive()
        if gone:
            return self.add('codex capture', *gone, project=name)
        if self.codex['not_run']:
            return self.add('codex capture', 'WAITING_OWNER', 'its hooks are registered, but not run yet: ' + ', '.join(self.codex['not_run'])
                            + self.codex_elsewhere(), 'owner step: ' + projects.CODEX_TRUST, name)
        self.add('codex capture', 'PRESENT', 'both hooks have run; whether Codex still trusts them is not readable' + self.codex_elsewhere(), project=name)

    def per_project_workers(self):
        """Whether each project has a worker of its own for Claude Code. Without archive.json: what setup will record."""
        return self.config['worker']['kind'] == 'launchd' if self.config else sys.platform == 'darwin'

    def capture_worker(self):
        """The one worker of the kit: wanted when a capture of the kit has queued turns that nothing else sends."""
        claude = [] if self.per_project_workers() else [e for e in self.entries() if e['capabilities']['capture']['channel'] == 'global']
        served = [e for e in claude if self.config and archive.worker_serves(self.config['endpoint'], e['id'], self.doc['routes'][e['id']])]
        coming = [r for r in self.rows if 'project' in r and r['state'] == 'MISSING' and r['action'] != 'none' and (
            r['module'] == 'codex capture' or r['module'] == 'claude capture' and not self.per_project_workers())]
        codex = bool(self.codex and self.codex['projects'])
        path = archive.worker_file(archive.worker_kind(), self.home)
        if self.interrupted:  # its restore puts the file and the record back together
            raw = self.restored(archive.WORKERS)
            record = None if raw is None else archive.check_worker(projects.strict(raw))
            raw = None if projects.worker_link(path) else self.restored(path)
        else:
            record, raw = projects.worker_record(self.root), projects.worker_raw(path)
        sign = record is None and archive.worker_sign(self.state)  # it serves every queue, also those that come
        self.unserved = record is not None or not sign and (codex or len(served) < len(claude))
        if not self.unserved and (sign or not coming):
            if claude or codex or coming:
                return self.add('capture worker', 'EXTERNAL', 'a worker that this kit did not install sends the queued turns')
            return self.add('capture worker', 'OFF', 'nothing that this kit captures needs it' + (
                ': each project has its own worker for Claude Code' if self.per_project_workers() and self.entries() else ''))
        state, reason, action = projects.worker_state(self.root, self.home, record, raw)
        self.add('capture worker', 'WAITING_OWNER' if state == 'SILENT' else state, reason, action)  # starting it again would not help

    # --- search, leftover handoff hooks, dashboard ---

    def search(self):
        enrolled = [e for e in self.entries() if 'archive' in e]
        if self.doc_error:
            return self.add('search', 'CONFLICT', 'the project list cannot be read')
        scope = ' Other routes were not checked.'
        if not enrolled and self.entries():
            if self.checking:
                return self.add('search', 'OFF', 'No setup-managed search grants.' + scope)
            return self.add('search', 'OFF', 'no listed project has search access; a later version of this command turns it on per project')
        client = self.root / archive.SEARCH_CLIENT
        routes = archive.routes_doc(kit.regular(client.with_name('search-routes.json')))['projects']
        if not enrolled:
            return self.add('search', 'CONFLICT', 'search routes exist, but no project is listed') if routes else self.add(
                'search', 'MISSING', 'no project yet')
        if not client.is_file():
            return self.add('search', 'CONFLICT', 'projects have search access, but the search client is not installed')
        broken = [e['name'] for e in enrolled if e['archive']['alias'] not in routes
                  or any(p.startswith(('search', 'grant', 'a credential')) for p in self.grants.get(e['id'], []))]
        if broken:
            return self.add('search', 'CONFLICT', 'route, file or grant is not valid for: ' + names(broken))
        gone = self.without_archive()
        if gone:
            return self.add('search', *gone)
        if self.unconfirmed:
            return self.add('search', 'WAITING_OWNER', archive.GRANT_TIMEOUT + '.' + scope, archive.RETRY_GRANTS)
        rest = [e['name'] for e in self.entries() if 'archive' not in e]
        if self.checking:
            reason = 'Valid setup-managed search routes and grants for %d projects.' % len(enrolled)
            if rest:
                reason += ' No setup-managed search grants for ' + names(rest) + '.'
            return self.add('search', 'PRESENT', reason + scope)
        self.add('search', 'PRESENT', 'route and grant valid for %d projects' % len(enrolled) + (
            '; off for: %s (a later version of this command turns it on per project)' % names(rest) if rest else ''))

    def handoff(self):
        """The native handoff was removed. No row, unless hooks still run its scripts from this kit."""
        try:
            found = projects.handoff_hooks(self.root, self.home)
        except Exception:
            if not any(n.startswith(kit.HANDOFF_DIRS) for n in kit.current(self.root)['files']):
                return  # nothing left to delete, so this unreadable file concerns only the rows that need it
            raise
        if found:
            self.add('handoff', 'CONFLICT', 'the native handoff was removed, but hooks still run its scripts from this kit: ' + ', '.join(found),
                     'remove these hooks by hand: docs/reference/managed-kit-connections/handoff.md, "The removed native handoff"')

    def any_project_hooks(self, *needles):
        found = False
        for name, root in [(e['name'], e['root']) for e in self.entries()] + [
                (self.new_name(p), p) for p in self.new_projects() if not folder_problem(p)]:
            try:
                found = bool(project_hooks(root, *needles)) or found
            except Exception as exc:
                raise ValueError('the hook files of project %s cannot be read: %s' % (name, why(exc))) from exc
        return found

    def dashboard_traces(self, docker):
        found = ['a reminder record'] if exists(self.state / projects.REMINDER_REG) else []
        if any(hook_commands(self.home / f, *REMINDER_HOOKS) for f in ('.claude/settings.json', '.codex/hooks.json')) \
                or self.any_project_hooks(*REMINDER_HOOKS):
            found.append('reminder hooks')
        found += ['container %s in context %s' % (name, c['name']) for c in docker['contexts'] for name in c['dashboards']]
        listener = port_problem(DASHBOARD_PORT)
        return found + ([listener] if listener else [])

    def dashboard(self, docker, installs=()):
        import dashboard_init as init
        folder = self.home / init.FOLDER
        recorded = exists(folder / init.RECORD)
        if self.doc_error:
            if recorded:
                self.managed_dashboard = init.archive.row('CONFLICT', self.doc_error)
            return self.add('dashboard', 'CONFLICT', 'the project list cannot be read')
        configured = exists(self.state / dashboard.CONFIG)
        self.dashboard_optional = not recorded and not configured
        if self.dashboard_optional:
            traces = self.dashboard_traces(docker)
            if traces:
                return self.add('dashboard', 'CONFLICT', 'the kit has no dashboard configuration, but found: ' + names(traces),
                                'record it with `kit.py project dashboard`; no second dashboard is created')
        entries, skipped = planned_cards(self.entries(), installs, configured)
        engine = (self.own_archive or {}).get('target')
        if recorded:
            engine = None
        elif engine is None and entries and not configured:
            try:
                engine = init.archive.available_record(init.archive.folder_of(self.home))
            except (ValueError, OSError) as exc:
                return self.add('dashboard', 'CONFLICT', why(exc))
        found = init.probe(self.home, self.root, CLONE, entries, self.context, docker, engine)
        if found:
            if configured:
                try:
                    config = projects.private_json(self.state / dashboard.CONFIG)
                    self.dashboard_configured = config == init.configuration(folder, self.root)
                except (ValueError, OSError):
                    self.dashboard_configured = False  # probe reports invalid configuration
            if not recorded and found['do'] == 'ensure':
                silent = [c['name'] for c in docker['contexts'] if not c['answered']]
                if silent:
                    self.notes.append('Docker contexts not searched for a dashboard: ' + ', '.join(silent))
            self.managed_dashboard = found
            self.cards = entries
            self.notes.extend(skipped)
            for path, cap in entries:
                self.notes.append('dashboard card %s for %s' % (cap['id'], path))
            reason = '; '.join([found['reason'], *found['notes']])
            action = {'ensure': 'create or refresh the dashboard', 'remove': 'remove the empty dashboard container'}.get(found['do'])
            if found['state'] == 'WAITING_OWNER':
                action = 'run setup again after the Docker step, or use --no-dashboard'
            if not entries and found['state'] in ('MISSING', 'STOPPED') and not found['do']:
                action = 'none'
            self.add('dashboard', found['state'], reason, action)
            return
        self.record(dashboard.CONFIG, dashboard.load_config(self.root, projects.private_json))
        projects.check_dashboard(self.root, self.doc)
        off = [e['name'] for e in self.entries() if 'dashboard' not in e['capabilities']]
        self.add('dashboard', 'PRESENT', 'configured; whether it runs is not recorded' + ('; off for: ' + names(off) if off else ''))



def planned_cards(listed, installs, configured):
    """Reserve existing ids and aliases before allocating any new ones, in project list order."""
    existing = dict(projects.dashboard_entries({'projects': listed}))
    used = {cap['id'] for cap in existing.values()}
    used.update(alias['id'] for cap in existing.values() for alias in cap.get('aliases', []))
    entries, skipped = [], []
    roots = {e['root'] for e in listed}
    candidates = [(e['name'], e['root']) for e in listed]
    candidates.extend(installs)
    for name, path in candidates:
        if path in existing:
            entries.append((path, existing[path]))
            continue
        if configured and path in roots:
            skipped.append('dashboard off for ' + name)
            continue
        base = re.sub('[^a-z0-9]', '-', name.lower()).lstrip('-')[:63] or 'project'
        ident, n = base, 1
        while ident in used:
            n += 1
            suffix = '-%d' % n
            ident = base[:63 - len(suffix)] + suffix
        cap = dict(id=ident, name=name)
        try:
            dashboard.check_capabilities([*existing.items(), (path, cap)])
        except ValueError as exc:
            skipped.append('no dashboard card for %s: %s' % (name, exc))
            continue
        used.add(ident)
        existing[path] = cap
        entries.append((path, cap))
    return entries, skipped


def port_problem(port):
    """Why the loopback port cannot be called free, or None. Binding and closing sends nothing to a listener.

    SO_REUSEADDR: closed connections of an earlier server (TIME_WAIT) do not count. With it macOS lets a loopback address be bound
    beside a wildcard listener, so there the wildcard is tried too. Linux refuses the loopback address then, and would refuse the
    wildcard also beside a listener on another address of this machine, which does no harm."""
    wildcards = ((socket.AF_INET, '0.0.0.0'), (socket.AF_INET6, '::')) if sys.platform == 'darwin' else ()
    for family, address in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET6, '::1'), *wildcards):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6:
                    s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                s.bind((address, port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return 'port %d is in use by something the kit has no record of' % port
            if family == socket.AF_INET6 and exc.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
                continue  # this host has no IPv6 loopback
            return 'whether port %d is free could not be checked: %s' % (port, why(exc))
    return None


def render(result):
    lines = ['Host']
    width = max(len(f['fact']) for f in result['host'])
    lines += ['  %-*s  %s' % (width, f['fact'], f['value']) for f in result['host']]
    rows = [(r['module'] + (' [%s]' % r['project'] if 'project' in r else ''), r) for r in result['modules']]
    width = max(len(name) for name, _ in rows)
    lines += ['', 'Modules']
    for name, r in rows:
        lines.append('  %-*s  %-13s  %s' % (width, name, r['state'], r['reason']))
        if r['action'] != 'none':
            lines.append('  %-*s  %-13s  -> %s' % (width, '', '', r['action']))
    if result['notes']:
        lines += ['', 'Notes'] + ['  - ' + note for note in result['notes']]
    return '\n'.join(lines)
