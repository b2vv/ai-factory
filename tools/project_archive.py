"""Archive access for `kit.py project install/remove` (T15 P6): grants, credential files, worker.

Used by tools/projects.py only. The archive configuration (`<kit>/.ai-factory-state/archive.json`,
0600) holds paths, never a secret. With it, installing a project mints the archive project,
turns on capture consent for Claude Code and Codex and issues two separate agent grants (capture-only and
search-only), writes their credential files 0600, adds a search route alias, a search contract
and a launchd worker. Secrets are generated in memory, sent only to the loopback archive and
written only to the 0600 credential files; nothing here prints them.
"""
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import time
from types import SimpleNamespace
import urllib.error
import urllib.parse
import urllib.request

_trust_spec = importlib.util.spec_from_file_location('_archive_interpreter_trust', Path(__file__).absolute().parent / 'interpreter_trust.py')
trust = importlib.util.module_from_spec(_trust_spec); _trust_spec.loader.exec_module(trust)

_kit_spec = importlib.util.spec_from_file_location('_archive_kit', Path(__file__).absolute().parent / 'kit.py')
kit_tools = importlib.util.module_from_spec(_kit_spec); _kit_spec.loader.exec_module(kit_tools)

CODEX_PROVIDER = 'codex-hook-v2'
CAPTURE_PROVIDERS = ('claude-code', CODEX_PROVIDER)

CONFIG = 'archive.json'
ENDPOINT = 'http://127.0.0.1:8780'
# The capture hooks accept exactly this form (capture_bridge.py ENDPOINT_FORM): they use the recorded string as is.
ENDPOINT_FORM = re.compile(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})')
LAUNCHCTL = '/bin/launchctl'  # tests replace it with a recording fake
SYSTEMCTL = '/usr/bin/systemctl'  # this one too, and the two folders
BOOTED = '/run/systemd/system'  # sd_booted(3): it exists while systemd is the init system
LINGER = '/var/lib/systemd/linger'
BRIDGE = 'runtime/storage/deploy/capture-bridge/capture_bridge.py'
SEARCH_CLIENT = 'runtime/storage/deploy/search-client/archive_search.py'
LABEL = 'local.ai-factory.capture.{name}'
TIMEOUT = 15
RECORD_KEYS = {'principals', 'alias', 'files', 'worker'}


class Blocked(ValueError):
    pass


# --- configuration -------------------------------------------------------------------------

def private_dir(path, label):
    s = path.stat() if path.is_dir() and not path.is_symlink() else None
    if s is None or s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) & 0o077:
        raise Blocked(f'{label} must be an existing private (0700) directory owned by you')


def private_file(path, label):
    try:
        s = os.lstat(path)
    except FileNotFoundError:
        raise Blocked(f'{label} is missing') from None
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) & 0o077:
        raise Blocked(f'{label} must be a private (0600) regular file owned by you')


def canonical(value, label):
    p = Path(value)
    if not p.is_absolute() or os.path.normpath(value) != value or str(p.resolve()) != value:
        raise Blocked(f'{label} must be an absolute canonical path')
    return p


def build_config(kit, args):
    worker = args.worker or ('launchd' if sys.platform == 'darwin' else 'none')
    cfg = {'schema': 1, 'endpoint': args.endpoint or ENDPOINT,
           'operator_secret_file': args.operator_secret_file, 'capture_dir': args.capture_dir,
           'search_dir': args.search_dir, 'search_routes': args.search_routes,
           'worker': {'kind': worker}}
    if worker == 'launchd':
        python = kit_tools.approved_interpreter(kit, args.python)
        if not (args.agents_dir and args.log_dir and python):
            raise Blocked('--worker launchd needs --agents-dir, --log-dir and --python')
        cfg['worker'].update(agents_dir=args.agents_dir, log_dir=args.log_dir, python=python)
    return check_config(kit, cfg)


def check_endpoint(cfg):
    """The shape and the endpoint only: enough to ask a recorded archive when another part of the record is broken."""
    if (not isinstance(cfg, dict) or set(cfg) != {'schema', 'endpoint', 'operator_secret_file', 'capture_dir',
                                                  'search_dir', 'search_routes', 'worker'}
            or cfg['schema'] != 1 or not isinstance(cfg['endpoint'], str)):
        raise Blocked('invalid archive configuration')
    form = ENDPOINT_FORM.fullmatch(cfg['endpoint'])
    if form is None or int(form.group(1)) > 65535:
        raise Blocked('archive endpoint must be http://127.0.0.1:<port>')
    return cfg['endpoint']


def check_config(kit, cfg):
    check_endpoint(cfg)
    private_file(canonical(cfg['operator_secret_file'], 'operator secret file'), 'operator secret file')
    private_dir(canonical(cfg['capture_dir'], 'capture dir'), 'capture dir')
    private_dir(canonical(cfg['search_dir'], 'search dir'), 'search dir')
    routes = canonical(cfg['search_routes'], 'search routes file')
    if routes != Path(kit) / SEARCH_CLIENT.replace('archive_search.py', 'search-routes.json'):
        # The client reads only the routes file next to itself (archive_search.py ROUTES).
        raise Blocked('search routes file must be search-routes.json next to the installed search client')
    w = cfg['worker']
    if not isinstance(w, dict) or w.get('kind') not in ('launchd', 'none'):
        raise Blocked('invalid worker configuration')
    if w['kind'] == 'launchd':
        if set(w) != {'kind', 'agents_dir', 'log_dir', 'python'}: raise Blocked('invalid worker configuration')
        if not canonical(w['agents_dir'], 'agents dir').is_dir(): raise Blocked('agents dir is missing')
        private_dir(canonical(w['log_dir'], 'log dir'), 'log dir')
        try: trust.trusted_interpreter(w['python'])
        except trust.InterpreterTrustError as exc: raise Blocked(str(exc)) from exc
    elif set(w) != {'kind'}:
        raise Blocked('invalid worker configuration')
    return cfg


def load_config(kit, private_json):
    cfg = private_json(Path(kit) / '.ai-factory-state' / CONFIG)
    return None if cfg is None else check_config(kit, cfg)


def queue_names(routes, endpoints, *, details=False):
    """Queue file names for the recorded routes and endpoints, using only the principal id from a credential.
    Values are endpoints by default, or (endpoint, project id, provider) with details.
    Match capture_bridge.run and codex_capture_catcher.queue_for.
    """
    names = {}
    for ident, route in routes:
        try:
            principal = json.loads(kit_tools.regular(Path(route['credential_file'])))['principal_id']
        except (OSError, ValueError, KeyError, TypeError):
            continue  # Its queues stay unidentified.
        for endpoint in endpoints:
            scope = {'endpoint': endpoint, 'project': ident, 'source': route['source_instance'], 'principal': f'agent:{principal}'}
            for provider, full in zip(CAPTURE_PROVIDERS, (scope, {'provider': 'codex-hook-v2', **scope})):
                name = hashlib.sha256(json.dumps(full, sort_keys=True).encode()).hexdigest() + '.sqlite3'
                names[name] = (endpoint, ident, provider) if details else endpoint
    return names


class ArchiveUnavailable(Blocked):
    """The project install plan could not reach the server."""


@lru_cache(maxsize=1)
def queue_rules():
    source = Path(__file__).resolve().parents[1] / Path(BRIDGE).with_name('capture_queue.py')
    spec = importlib.util.spec_from_file_location('_check_queue', source)
    queue = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(queue)
    return queue


def queue_snapshot(path, receipt=None):
    """Read only counts, pending age and optionally one receipt. Never recover a journal here."""
    if not os.path.lexists(path):
        return 0, 0, None, None
    if path.parent.resolve() != path.parent:
        raise ValueError('noncanonical queue path')
    queue = queue_rules()
    queue.private_path(path.parent, directory=True)
    queue.private_path(path)
    journal = Path(str(path) + '-journal')
    if os.path.lexists(journal):
        try:
            queue.private_path(journal)
        except (FileNotFoundError, ValueError):
            if os.path.lexists(journal): raise  # Only a vanished journal is safe to ignore.
    if any(os.path.lexists(str(path) + suffix) for suffix in ('-wal', '-shm')):
        raise ValueError('unexpected queue journal mode')
    for attempt in range(2):
        try:
            db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.1)
            try:
                db.execute('BEGIN')
                pending, blocked, oldest = db.execute(
                    "SELECT count(*), coalesce(sum(state='blocked'),0), min(case when state='pending' then created end) "
                    "FROM items WHERE state!='done'").fetchone()
                item = None
                if receipt:
                    item = db.execute("SELECT state, (SELECT count(*) FROM items WHERE state='pending' AND "
                                      "(created,id)<(q.created,q.id)) FROM items q WHERE id=?", (receipt,)).fetchone()
                return pending - blocked, blocked, None if oldest is None else max(0, int(time.time() - oldest)), item
            finally:
                db.close()
        except sqlite3.OperationalError as exc:
            if 'readonly' in str(exc) and Path(str(path) + '-journal').exists():
                raise Blocked('the next hook or worker recovers it') from None
            if 'locked' not in str(exc) and 'busy' not in str(exc):
                raise
            if attempt:
                raise Blocked('busy, look again') from None


def undelivered(directories, names):
    """{endpoint, or None when `names` does not know the queue: [waiting, blocked]} of these directories. Read-only."""
    found = {}
    for directory in sorted(set(map(str, directories))):
        if not os.path.lexists(directory): continue
        try:
            for path in sorted(Path(directory).iterdir()):
                if path.suffix != '.sqlite3': continue
                db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
                try:
                    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'").fetchone(): continue
                    total, blocked = db.execute("SELECT count(*), coalesce(sum(state='blocked'),0) FROM items "
                                                "WHERE state!='done'").fetchone()
                finally:
                    db.close()
                if total:
                    row = found.setdefault(names.get(path.name), [0, 0])
                    row[0] += total - blocked; row[1] += blocked
        except (OSError, sqlite3.Error) as exc:
            raise Blocked(f'capture queue directory {directory} cannot be read ({type(exc).__name__})') from None
    return found


# --- archive server ------------------------------------------------------------------------

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Credential headers go to the recorded endpoint only: a redirect is an error answer."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Server:
    """Loopback operator calls. The operator secret is read once, kept in memory, never printed."""

    def __init__(self, cfg, timeout=None):
        self.endpoint = cfg['endpoint']
        self.timeout = timeout or TIMEOUT
        self._secret_file = cfg['operator_secret_file']
        self._secret = None

    def _operator(self):
        if self._secret is None:
            private_file(Path(self._secret_file), 'operator secret file')
            try:
                doc = json.loads(Path(self._secret_file).read_bytes())
                value = doc['secret']
            except (ValueError, KeyError, TypeError):
                raise Blocked('operator secret file is not {"secret": ...} JSON') from None
            if not isinstance(value, str) or not value: raise Blocked('operator secret file has no secret')
            self._secret = value
        return self._secret

    def request(self, method, path, body=None, headers=None):
        req = urllib.request.Request(self.endpoint + path, method=method,
                                     data=None if body is None else json.dumps(body).encode())
        for key, value in (headers or {}).items(): req.add_header(key, value)
        if body is not None: req.add_header('Content-Type', 'application/json')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
        try:
            with opener.open(req, timeout=self.timeout) as r:
                raw = r.read(1 << 20)
                return r.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as e:
            raw = e.read(1 << 16)
            try: detail = json.loads(raw)
            except ValueError: detail = {}
            return e.code, detail if isinstance(detail, dict) else {}
        except (urllib.error.URLError, OSError) as e:
            raise ArchiveUnavailable(f'archive server is not reachable at {self.endpoint} ({type(e).__name__})') from None

    def operator(self, path, body):
        return self.request('POST', path, body, {'X-Operator-Secret': self._operator()})

    def health(self):
        code, _ = self.request('GET', '/health')
        if code != 200: raise Blocked(f'archive server /health answered {code}')

    def mint(self, ident, label, explicit):
        code, d = self.operator('/v1/projects', {'UUID': ident, 'Label': label})
        if code == 201:
            if d.get('record_times') is not True:
                print('This project lacks record times. Ask the archive operator to run the offline metadata upgrade.', file=sys.stderr)
            return 'minted'
        if code == 400 and 'already exists' in str(d.get('error', '')):
            if not explicit: raise Blocked('archive project id already exists; pass --id to reuse it deliberately')
            return 'existing'
        raise Blocked(f'minting the archive project failed (HTTP {code})')

    def consent(self, ident, providers=CAPTURE_PROVIDERS):
        # Every capture provider the kit wires: Claude Code hooks and the Codex v2 hook snapshots
        # (server internal/capture CodexSnapshotProvider). Consent is per provider.
        for provider in providers:
            code, _ = self.operator('/v1/consent', {'Project': ident, 'Provider': provider,
                                                    'Capability': 'capture', 'Enabled': True})
            if code != 200: raise Blocked(f'turning on {provider} capture consent failed (HTTP {code})')

    def grant(self, principal, ident, op, secret):
        code, d = self.operator('/v1/grants', {'principal_id': principal, 'kind': 'agent', 'projects': [ident],
                                               'ops': [op], 'secret': secret})
        epoch = d.get('epoch')
        if code != 201 or type(epoch) is not int or epoch <= 0 or d.get('principal_id') != principal:
            raise Blocked(f'issuing the {op} grant failed (HTTP {code})')
        return epoch

    def revoke(self, principal, may_be_absent=False):
        """True when a grant was revoked; False when `may_be_absent` and the server never had one."""
        code, d = self.operator('/v1/grants/revoke', {'principal_id': principal})
        if may_be_absent and code == 400 and d.get('error') == 'registry: no such grant': return False
        if code != 200: raise Blocked(f'revoking {principal} failed (HTTP {code}); it may still be live')
        return True

    def whoami_status(self, ident, op, principal, epoch, secret):
        code, _ = self.request('GET', '/v1/whoami?' + urllib.parse.urlencode({'project': ident, 'op': op}),
                               headers={'X-Principal-Id': principal, 'X-Grant-Epoch': str(epoch), 'X-Secret': secret})
        return code

    def whoami(self, ident, op, principal, epoch, secret):
        return self.whoami_status(ident, op, principal, epoch, secret) == 200


# --- files ----------------------------------------------------------------------------------

def plan_files(cfg, kit, ident, name, capture):
    files = {'search_secret': str(Path(cfg['search_dir']) / f'{name}.search.secret'),
             'search_epoch': str(Path(cfg['search_dir']) / f'{name}.search.epoch'),
             'search_contract': str(Path(kit) / '.ai-factory-state' / 'search-contracts' / f'{ident}.md')}
    if capture:
        files['capture_credential'] = str(Path(cfg['capture_dir']) / f'{name}.cred.json')
    worker = None
    if capture and cfg['worker']['kind'] == 'launchd':
        label = LABEL.format(name=name)
        files['plist'] = str(Path(cfg['worker']['agents_dir']) / f'{label}.plist')
        worker = label
    return files, worker


def principals(ident, capture):
    return {'search': f'p-{ident}-search'} | ({'capture': f'p-{ident}-capture'} if capture else {})


def new_record(ident, name, files, worker, capture):
    return {'principals': principals(ident, capture), 'alias': name, 'files': files, 'worker': worker}


def check_record(rec):
    if (not isinstance(rec, dict) or set(rec) != RECORD_KEYS or not isinstance(rec['principals'], dict)
            or not {'search'} <= set(rec['principals']) <= {'search', 'capture'}
            or not isinstance(rec['files'], dict) or not isinstance(rec['alias'], str)
            or (rec['worker'] is not None and not isinstance(rec['worker'], str))
            or ('capture' in rec['principals']) != ('capture_credential' in rec['files'])
            or (rec['worker'] is not None) != ('plist' in rec['files'])):
        raise Blocked('invalid archive record in the project list')
    return rec


def credential_bytes(principal, epoch, secret):
    return (json.dumps({'principal_id': principal, 'epoch': epoch, 'secret': secret}) + '\n').encode()


def routes_doc(raw):
    if raw is None: return {'version': 1, 'projects': {}}
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get('version') != 1 or not isinstance(doc.get('projects'), dict):
        raise Blocked('search routes file is not a version-1 routes document')
    return doc


def routes_with(raw, alias, route):
    doc = routes_doc(raw)
    if route is None: doc['projects'].pop(alias, None)
    else: doc['projects'][alias] = route
    return (json.dumps(doc, indent=2, ensure_ascii=False) + '\n').encode()


def search_route(cfg, ident, rec):
    port = urllib.parse.urlsplit(cfg['endpoint']).port
    return {'project_id': ident, 'principal_id': rec['principals']['search'], 'credential_format': 'split',
            'secret_file': rec['files']['search_secret'], 'epoch_file': rec['files']['search_epoch'], 'port': port}


def contract_bytes(kit, alias):
    client = Path(kit) / SEARCH_CLIENT
    return (f'# Conversation-archive search (read-only)\n\n'
            f'Search this project\'s captured conversations with the installed search client:\n\n'
            f'    python3 -I {client} {alias} \'<terms>\'\n\n'
            f'For the newest captures, add `--recent --max-hits 10`. This skips rows without a capture time. '
            f'Run an ordinary search before reporting no matches. See `{Path(kit) / "rules/archive-search.md"}`.\n\n'
            f'Add `--cursor <next_cursor>` to continue the same query. Repeat `--recent` when resuming a recent search. '
            f'The alias `{alias}` selects a '
            f'search-only grant; the client reads its own route and credential files. Never pass, print or '
            f'substitute any secret, and never use the operator or capture credential for search. Zero hits '
            f'prove nothing about completeness. Generated by `kit.py project install`.\n').encode()


def plist_bytes(cfg, kit, ident, route, rec, name):
    w = cfg['worker']
    doc = {'Label': rec['worker'],
           'ProgramArguments': [w['python'], '-I', '-B', str(Path(kit) / BRIDGE), '--worker'],
           'EnvironmentVariables': {'AF_CAPTURE_PROJECT': ident, 'AF_CAPTURE_SOURCE': route['source_instance'],
                                    'AF_CAPTURE_AGENT_CREDENTIAL_FILE': route['credential_file'],
                                    'AF_CAPTURE_QUEUE_DIR': route['queue_dir'],
                                    'AF_CAPTURE_ENDPOINT': cfg['endpoint']},
           'StandardErrorPath': str(Path(w['log_dir']) / f'{name}.capture-worker.log'),
           'Umask': 63, 'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 30, 'ProcessType': 'Background'}
    return plistlib.dumps(doc, sort_keys=True)


# --- launchd --------------------------------------------------------------------------------

def launchctl(*args):
    r = subprocess.run([LAUNCHCTL, *args], capture_output=True, text=True, timeout=30)
    return r.returncode


def domain():
    return f'gui/{os.getuid()}'


def worker_loaded(label):
    return launchctl('print', f'{domain()}/{label}') == 0


def bootstrap(plist):
    return launchctl('bootstrap', domain(), plist) == 0


def bootout(label):
    if not worker_loaded(label): return True
    return launchctl('bootout', f'{domain()}/{label}') == 0


# --- the one worker of the kit (T52 S6): a systemd user service, or a LaunchAgent on macOS ------------------------------
# What systemctl does with these calls is known from its manual pages only; no real systemd was used (NOT_TESTED).

WORKERS = 'workers.json'
WORKER = 'runtime/storage/deploy/capture-bridge/capture_worker.py'
UNIT = 'ai-factory-capture.service'
WORKER_LABEL = 'local.ai-factory.capture-worker'  # LABEL needs a dot after `capture`, so no project can get this one
WORKER_SIGN = 'capture'  # `capture.worker` in the state folder: capture_worker.py touches it (SIGN there)
WORKER_STOP = 90  # seconds a worker may need to finish its item (capture_worker.py ROW_DEADLINE) before it is killed
STOP_WAIT = WORKER_STOP + 10  # until launchd has let go of it
UP = ('active', 'reloading', 'refreshing', 'activating', 'deactivating')  # words of `systemctl is-active` for a unit with a process or a planned start


def worker_kind():
    return 'launchd' if sys.platform == 'darwin' else 'systemd'


def worker_file(kind, home):
    return Path(home) / ('Library/LaunchAgents/%s.plist' % WORKER_LABEL if kind == 'launchd' else '.config/systemd/user/' + UNIT)


def systemd_word(value):
    """One argument of ExecStart (systemd.service(5), "Command lines"): quoted, without specifiers and variables."""
    value = str(value)
    if any(ord(c) < 32 or ord(c) == 127 for c in value): raise Blocked('a path with a control character cannot be written into a systemd unit')
    for char, escaped in (('\\', '\\\\'), ('"', '\\"'), ('%', '%%'), ('$', '$$')): value = value.replace(char, escaped)
    return f'"{value}"'


def worker_bytes(kind, kit, python):
    argv = [str(python), '-I', '-B', str(Path(kit) / WORKER), '--kit', str(kit)]
    if kind == 'launchd':
        doc = {'Label': WORKER_LABEL, 'ProgramArguments': argv, 'StandardErrorPath': str(Path(kit) / '.ai-factory-state' / 'capture-worker.log'),
               'Umask': 63, 'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 30, 'ExitTimeOut': WORKER_STOP, 'ProcessType': 'Background'}
        return plistlib.dumps(doc, sort_keys=True)
    if any(c in argv[0] for c in '\\"\'$'):  # systemd takes no variable escape and no such character in the program itself
        raise Blocked(f'systemd cannot start an interpreter with a quote, a backslash or $ in its path: {argv[0]}')
    return ('# Written by `kit.py project worker`; remove it with `kit.py project worker --remove`.\n'
            '[Unit]\nDescription=AI Factory capture worker\n\n'
            '[Service]\nType=exec\nExecStart=' + ' '.join(map(systemd_word, argv)) + '\nRestart=always\nRestartSec=30\nUMask=0077\n'
            f'TimeoutStopSec={WORKER_STOP}\n\n[Install]\nWantedBy=default.target\n').encode()


def check_worker(record):
    """The record {schema, kind, file, sha256, python, started}: `started` is false from the write of the file until the
    supervisor has taken it, so that a stop in between is seen and finished by the same command."""
    if (not isinstance(record, dict) or set(record) != {'schema', 'kind', 'file', 'sha256', 'python', 'started'} or record['schema'] != 1
            or type(record['started']) is not bool or any(not isinstance(record[key], str) for key in ('kind', 'file', 'sha256', 'python'))
            or record['kind'] not in ('launchd', 'systemd') or not Path(record['file']).is_absolute()
            or not record['file'].endswith(str(worker_file(record['kind'], '/')))):
        raise Blocked(f'the record of the capture worker ({WORKERS}) cannot be used: correct it, or move it away and remove the service '
                      f'{UNIT} or the LaunchAgent {WORKER_LABEL} by hand')
    return record


def worker_home(record):
    return Path(record['file']).parents[2 if record['kind'] == 'launchd' else 3]


def systemctl(*args):
    """(exit code, first word of the answer) of `systemctl --user`."""
    env = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'HOME': login_home(),
           'XDG_RUNTIME_DIR': os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'}  # setup starts this with a small environment
    if os.environ.get('DBUS_SESSION_BUS_ADDRESS'): env['DBUS_SESSION_BUS_ADDRESS'] = os.environ['DBUS_SESSION_BUS_ADDRESS']
    try:
        r = subprocess.run([SYSTEMCTL, '--user', *args], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=WORKER_STOP + 30)
    except (OSError, subprocess.TimeoutExpired):
        return 127, ''
    return r.returncode, (r.stdout.split() or [''])[0]


def login_home():
    return pwd.getpwuid(os.getuid()).pw_dir


def lingering():
    return os.path.exists(os.path.join(LINGER, pwd.getpwuid(os.getuid()).pw_name))


def supervisor_problem(kind, home):
    """(state for the setup table, why the supervisor cannot take a worker for this home, what the owner can do), or None."""
    by_hand = 'or supervise `capture_worker.py --kit <kit>` yourself'
    if kind == 'launchd': return None
    if os.path.realpath(login_home()) != os.path.realpath(home):
        return ('CONFLICT', 'the systemd user manager belongs to the login home of this user, and this is another home',
                'run this as the user of that home, ' + by_hand)
    if not os.path.isdir(BOOTED):
        return ('WAITING_OWNER', 'systemd is not running, so nothing can start the worker',
                'in WSL2 write the two lines `[boot]` and `systemd=true` into /etc/wsl.conf, run `wsl --shutdown` in Windows, then repeat; '
                'elsewhere use a system that runs systemd, ' + by_hand)
    if systemctl('show', '--property=Version')[0] != 0:
        return ('WAITING_OWNER', 'the systemd user manager does not answer',
                'log in as this user in a session of its own (not through su or sudo), then repeat, ' + by_hand)
    return None


def worker_up(kind):
    """Whether the supervisor has the worker: it runs, or it is about to be started again (after a kit update it ends itself)."""
    if kind == 'launchd': return worker_loaded(WORKER_LABEL)
    return systemctl('is-active', UNIT)[1] in UP


def worker_at_login(kind):
    return kind == 'launchd' or systemctl('is-enabled', UNIT)[0] == 0


def bootout_worker():
    """launchctl may answer before a worker that finishes its item is gone; the same label is refused until then."""
    if not worker_loaded(WORKER_LABEL): return True
    try: launchctl('bootout', f'{domain()}/{WORKER_LABEL}')
    except subprocess.TimeoutExpired: pass
    end = time.monotonic() + STOP_WAIT
    while worker_loaded(WORKER_LABEL):
        if time.monotonic() > end: return False
        time.sleep(.2)
    return True


def worker_start(kind, path):
    """Make the supervisor run the file as it is now. Every call may be repeated. Returns what failed, or None."""
    if kind == 'launchd':
        if not bootout_worker(): return 'launchctl bootout'
        return None if bootstrap(str(path)) else 'launchctl bootstrap'
    for args in (('daemon-reload',), ('enable', UNIT), ('restart', UNIT), ('is-active', UNIT)):
        if systemctl(*args)[0] != 0: return 'systemctl --user ' + ' '.join(args)
    return None


def worker_stop(kind, path):
    """Stop it and forget its start at login, before its file goes. Repeatable. Returns what failed, or None."""
    if kind == 'launchd': return None if bootout_worker() else 'launchctl bootout'
    link = Path(path).parent / 'default.target.wants' / UNIT  # what `enable` creates
    if os.path.isdir(BOOTED):
        if systemctl('is-active', UNIT)[1] in UP and systemctl('stop', UNIT)[0] != 0: return 'systemctl --user stop ' + UNIT
        if os.path.lexists(path) and systemctl('disable', UNIT)[0] != 0: return 'systemctl --user disable ' + UNIT
    if link.is_symlink(): link.unlink()  # systemd does not run, or the unit file was gone
    return None


def load_bridge():
    spec = importlib.util.spec_from_file_location('_archive_bridge', Path(__file__).absolute().parent.parent / BRIDGE)
    bridge = importlib.util.module_from_spec(spec); spec.loader.exec_module(bridge)
    return bridge


def bridge_present():
    try: os.lstat(Path(__file__).absolute().parent.parent / BRIDGE)
    except FileNotFoundError: return False
    return True


def worker_sign(state):
    """Whether a capture_worker.py of the kit with this state folder, whoever supervises it, gave a sign of life in the last three minutes."""
    if not bridge_present(): return False
    return load_bridge().worker_alive(SimpleNamespace(path=Path(state) / WORKER_SIGN))


def worker_silent(state):
    """No sign of life after the grace period, or None if these tools lack the bridge."""
    try: started = os.lstat(Path(state) / WORKERS).st_mtime
    except FileNotFoundError: return False
    if not bridge_present(): return None
    return time.time() - started > load_bridge().WORKER_HEARTBEAT_FRESH and not worker_sign(state)


def worker_serves(endpoint, ident, route):
    """Whether a worker, whoever supervises it, sent a fresh sign of life for the Claude queue of this route."""
    bridge = load_bridge()
    return any(bridge.worker_alive(SimpleNamespace(path=Path(route['queue_dir']) / name)) for name in queue_names([(ident, route)], [endpoint]))


# --- probes of an existing enrollment ------------------------------------------------------

def read_search(rec):
    def line(path):
        private_file(Path(path), 'search credential file')
        raw = Path(path).read_bytes()
        return raw[:-1].decode('ascii') if raw.endswith(b'\n') else raw.decode('ascii')
    return int(line(rec['files']['search_epoch'])), line(rec['files']['search_secret'])


def read_capture(rec):
    path = Path(rec['files']['capture_credential'])
    private_file(path, 'capture credential file')
    d = json.loads(path.read_bytes())
    return d['principal_id'], d['epoch'], d['secret']


class GrantUnavailable(ArchiveUnavailable):
    """Health answered but the grant request did not."""


GRANT_TIMEOUT = 'the archive answers, but the grant check got no answer'
RETRY_GRANTS = 'run check again to retry the grant check'


def probe(server, ident, rec, *, setup=False):
    """Problems with a recorded enrollment: missing files or a grant the server no longer accepts."""
    problems = []
    for role, path in sorted(rec['files'].items()):
        if not os.path.lexists(path): problems.append(f'{role} file is missing')
    if problems: return problems
    try:
        epoch, secret = read_search(rec)
        if not server.whoami(ident, 'search', rec['principals']['search'], epoch, secret):
            problems.append(f"search grant {rec['principals']['search']} is not accepted (revoked or replaced)")
        if 'capture' in rec['principals']:
            principal, epoch, secret = read_capture(rec)
            if principal != rec['principals']['capture'] or not server.whoami(ident, 'capture', principal, epoch, secret):
                problems.append(f"capture grant {rec['principals']['capture']} is not accepted (revoked or replaced)")
    except ArchiveUnavailable as e:
        if setup:
            problems.append(f'a credential file is unreadable ({type(e).__name__})')
        elif problems:
            problems.append(GRANT_TIMEOUT)
        else:
            raise GrantUnavailable(GRANT_TIMEOUT) from None
    except (ValueError, KeyError, TypeError, UnicodeError) as e:
        problems.append(f'a credential file is unreadable ({type(e).__name__})')
    return problems


def new_secret():
    return secrets.token_urlsafe(32)
