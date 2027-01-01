#!/usr/bin/env python3
"""One list of connected projects in the managed kit: list, install, remove, migrate.

The list is host state, `<kit>/.ai-factory-state/projects.json` (0600), one entry per project.
Capture routing (the global hook's mapping file) is generated from it, so adding or removing a
project is one standard command and never a registration-scope change. Read-only by default;
every write needs --apply. A write takes the kit lock, backs up every file it may change, writes,
writes the list last and clears its marker; an interrupted write is restored from that backup by
the next write command. No secret values are printed; `list` prints no route or credential paths.
With an archive configuration (`project archive`), install also issues the project's archive
access (grants, credential files, search route and contract, worker) under the operator's
authority and remove revokes it; see tools/project_archive.py. Such an install first records its project id
(project-enrolments.json), so the same command finishes the same project after a stop; `remove` drops it. `project capture --enable` turns capture on
for a project installed without it, and `project codex` turns Codex capture on or off with the kit's own hooks
(codex-capture.json). `project worker` installs the one supervised worker that sends queued turns (workers.json). With a dashboard configuration
(`project dashboard`, which also registers the kit's publish reminder Stop hook for Claude Code and Codex,
tools/dashboard_reminder.py; `--no-reminder` removes it), `project status` publishes an agent's task status (tools/project_dashboard.py)
and install adds the publishing pointer to the project's managed block. `kit.py update` reports each listed project
through check_projects (read-only); `project group` sets an entry's group.
"""
import argparse
from contextlib import contextmanager, nullcontext, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import uuid
sys.dont_write_bytecode = True

HERE = Path(__file__).absolute().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


k = _load('_projects_kit', HERE / 'kit.py')
A = _load('_projects_archive', HERE / 'project_archive.py')
DB = _load('_projects_dashboard', HERE / 'project_dashboard.py')

LIST = 'projects.json'
MARKER = 'project-op-pending.json'
ENROLMENTS = 'project-enrolments.json'  # installs that asked the archive for something and are not in the list yet
BACKUPS = 'project-backups'
KEEP_BACKUPS = 20
CAPTURE_REG = 'capture-registration.json'
INSTRUCTION_REG = 'instruction-registration.json'
BUSY = ('pending.json', 'capture-update-pending.json', 'instruction-update-pending.json')
DISPATCH = 'runtime/storage/deploy/capture-bridge/claude_capture_dispatcher.py'
WRAPPER = 'claude-code-stop-hook.sh'
# Scripts that mark a Claude capture hook, whoever registered it, and the files of a project that can hold one.
CLAUDE_HOOKS = (WRAPPER, 'claude_capture_dispatcher.py', 'capture_bridge.py')
CODEX_HOOKS = ('codex-capture-hook.sh', 'codex_capture_catcher.py')
PROJECT_HOOK_FILES = ('.claude/settings.json', '.claude/settings.local.json', '.codex/hooks.json')
NAME = re.compile(r'[A-Za-z0-9_.-]{1,64}')
ROUTE_KEYS = {'source_instance', 'credential_file', 'queue_dir', 'status_file'}
ENTRY_KEYS = {'id', 'name', 'root', 'group', 'capabilities'}
CHANNELS = (None, 'global', 'project-local')
WORKER_INSTALL = '`kit.py project worker --install --apply`'
SUPERVISE = (f'this command starts no worker: install the one worker of this kit with {WORKER_INSTALL}, or supervise `capture_worker.py --kit <kit>` '
             'yourself. Without a worker each turn sends one queued item, so a backlog does not shrink by itself')
FAULT = None  # tests only: (checkpoint name, exception)


class Blocked(ValueError):
    pass


def checkpoint(name):
    if FAULT and FAULT[0] == name:
        raise FAULT[1]


def connection():
    previous = sys.modules.get('kit'); sys.modules['kit'] = k
    try:
        return _load('_projects_connection', HERE / 'connect-project.py')
    finally:
        if previous is None: del sys.modules['kit']
        else: sys.modules['kit'] = previous


def dispatcher(root):
    path = HERE.parent / DISPATCH
    if not path.exists(): path = Path(root) / DISPATCH
    if not path.exists(): raise Blocked('capture dispatcher is not installed')
    return _load('_projects_dispatch', path)


def strict(raw):
    def pairs(items):
        d = {}
        for key, value in items:
            if key in d: raise ValueError('duplicate key')
            d[key] = value
        return d
    return json.loads(raw, object_pairs_hook=pairs)


def private_json(path):
    raw = k.regular(path)
    if raw is None: return None
    s = path.stat()
    if s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) & 0o077:
        raise Blocked(f'{path.name} must be private (0600) and owned')
    return strict(raw)


def canonical_uuid(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value:
        raise Blocked('project id must be a canonical UUID')
    return value


def validate(doc):
    if not isinstance(doc, dict) or set(doc) != {'schema', 'projects', 'routes'} or doc['schema'] != 1:
        raise Blocked('unsupported project list')
    if not isinstance(doc['projects'], list) or not isinstance(doc['routes'], dict):
        raise Blocked('invalid project list')
    ids, roots, names, ports = set(), set(), set(), set()
    for e in doc['projects']:
        if not isinstance(e, dict) or not ENTRY_KEYS <= set(e) <= ENTRY_KEYS | {'history', 'archive'}:
            raise Blocked('invalid project entry')
        if 'archive' in e:
            rec = A.check_record(e['archive'])
            if ('capture' in rec['principals']) != (e['capabilities']['capture'].get('channel') == 'global'):
                raise Blocked('archive record and capture capability disagree')
        canonical_uuid(e['id'])
        if not isinstance(e['name'], str) or not NAME.fullmatch(e['name']): raise Blocked('invalid project name')
        if not isinstance(e['root'], str) or not Path(e['root']).is_absolute(): raise Blocked('invalid project root')
        if e['group'] is not None and (not isinstance(e['group'], str) or not NAME.fullmatch(e['group'])):
            raise Blocked('invalid group')
        cap = e['capabilities']
        if (not isinstance(cap, dict) or not {'capture'} <= set(cap) <= {'capture', 'dashboard', 'obsidian'} or not isinstance(cap['capture'], dict)
                or set(cap['capture']) != {'enabled', 'channel'} or type(cap['capture']['enabled']) is not bool
                or cap['capture']['channel'] not in CHANNELS
                or cap['capture']['enabled'] != (cap['capture']['channel'] is not None)):
            raise Blocked('invalid capabilities')
        if 'obsidian' in cap:
            obs = cap['obsidian']
            if (not isinstance(obs, dict) or set(obs) != {'vault', 'port'} or not isinstance(obs['vault'], str)
                    or not os.path.isabs(obs['vault']) or not OBSIDIAN_VAULT.fullmatch(obs['vault'])
                    or type(obs['port']) is not int or not 1024 <= obs['port'] <= 65535):
                raise Blocked('invalid obsidian capability')
            if obs['port'] in ports: raise Blocked(f"obsidian port {obs['port']} is recorded for two projects")
            ports.add(obs['port'])
        if e['id'] in ids or e['root'] in roots or e['name'] in names: raise Blocked('duplicate project entry')
        ids.add(e['id']); roots.add(e['root']); names.add(e['name'])
        routed = cap['capture']['channel'] == 'global'
        if routed != (e['id'] in doc['routes']): raise Blocked('capture route and capability disagree')
    for ident, route in doc['routes'].items():
        if ident not in ids or not isinstance(route, dict) or set(route) != ROUTE_KEYS:
            raise Blocked('invalid capture route')
    DB.check_capabilities(dashboard_entries(doc))
    return doc


OBSIDIAN_VAULT = re.compile(r'[^\x00-\x1f\x7f-\x9f`]+')


def obsidian_args(entry):
    """The registry is authoritative: its pointer, or an explicit clear so no stale marker survives (T33 B1)."""
    obs = entry['capabilities'].get('obsidian')
    return ['--obsidian-vault', obs['vault'], '--obsidian-port', str(obs['port'])] if obs else ['--clear-obsidian']


def dashboard_entries(doc):
    return [(e['root'], e['capabilities']['dashboard']) for e in doc['projects'] if 'dashboard' in e['capabilities']]


def dashboard_path(root):
    return root / k.STATE / DB.GENERATED


def dashboard_bytes(doc):
    return DB.generated_bytes(dashboard_entries(doc))


def dashboard_restart(root):
    cfg = DB.load_config(root, private_json)
    if cfg is None:
        return 'dashboard-projects.json changes. Only if a manual dashboard uses this file, refresh its configuration.'
    if cfg['schema'] == 2:
        return 'dashboard-projects.json changes: run setup again'
    return 'dashboard-projects.json changes: restart the dashboard containers to show it'


def check_dashboard(root, doc):
    """The generated dashboard projects file must be exactly what the current list generates."""
    now = k.regular(dashboard_path(root))
    if now is not None and now != dashboard_bytes(doc or empty()):
        raise Blocked('dashboard-projects.json differs from the project list; it was edited outside the kit. '
                      'Delete the generated file ' + str(dashboard_path(root)) + ' and run setup again')


def dashboard_validated(root, data):
    """Let the dashboard's own validator check generated bytes when the publisher is available."""
    cfg = DB.load_config(root, private_json)
    if data is not None and cfg is not None: DB.go_validate(cfg, data)


def load(root):
    doc = private_json(root / k.STATE / LIST)
    return None if doc is None else validate(doc)


def empty():
    return {'schema': 1, 'projects': [], 'routes': {}}


def encode(doc):
    return k.encode(validate(doc))


def enrolments(root, doc):
    """Unfinished archive installs: [{id, name, root, endpoint, principals}], never a secret. An id that is already
    listed is finished (an older kit can finish one with --id and leave its row): it is dropped with the next write."""
    try:
        saved = private_json(root / k.STATE / ENROLMENTS)
        if saved is None: return []
        if set(saved) != {'schema', 'enrolments'} or saved['schema'] != 1: raise Blocked('unsupported format')
        for row in saved['enrolments']:
            if set(row) != {'id', 'name', 'root', 'endpoint', 'principals'}: raise Blocked('invalid row')
            canonical_uuid(row['id'])
            if (not NAME.fullmatch(row['name']) or not Path(row['root']).is_absolute() or not isinstance(row['endpoint'], str)
                    or row['principals'] not in [sorted(A.principals(row['id'], c).values()) for c in (False, True)]):
                raise Blocked('invalid row')
        for key in ('id', 'name', 'root'):
            if len({row[key] for row in saved['enrolments']}) != len(saved['enrolments']): raise Blocked(f'two rows with one {key}')
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        raise Blocked(f'the record of unfinished installs ({root / k.STATE / ENROLMENTS}) cannot be used: '
                      + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
                      + '. Grants of the installs it names (p-<id>-capture, p-<id>-search) may still be live: correct the file, or note '
                        'its ids and move it away, then for each id run `kit.py project install --id <id>` and `project remove`') from None
    return [row for row in saved['enrolments'] if find(doc or empty(), ident=row['id']) is None]


def enrolment_bytes(rows):
    return k.encode({'schema': 1, 'enrolments': rows}) if rows else None


def drop_command(root, row):
    return f"kit.py project remove --root {shlex.quote(str(root))} --id {row['id']} --apply"


def check_enrolment(root, args, row, ident, name, enroll):
    """A repeat of an unfinished install must ask for the same project; another one would leave the first behind."""
    differs = []
    if ident != row['id']: differs.append(f"--id {ident} instead of {row['id']}")
    if name != row['name']: differs.append(f"--name {name} instead of {row['name']}")
    if not enroll: differs.append('without the kit-managed archive access it started with')
    elif sorted(A.principals(row['id'], not args.no_capture).values()) != row['principals']:
        differs.append('with --no-capture' if args.no_capture else 'without --no-capture')
    if differs:
        raise Blocked(f"an install of this project is unfinished (id {row['id']}, name {row['name']}) and this command differs: "
                      + '; '.join(differs) + '. Repeat the first command to finish it, or drop it first: ' + drop_command(root, row))


def capture_context(root):
    """Mapping location from the registered global capture, or None when capture is absent."""
    reg = private_json(root / k.STATE / CAPTURE_REG)
    if reg is None: return None
    spec = reg['spec']
    return {'mapping': k.absolute(spec['mapping_path']), 'registration_root': k.absolute(spec['registration_root']),
            'rows': spec['projects'], 'home': spec['home']}


def mapping_rows(doc):
    return [{'root': e['root'], 'project': e['id'], **doc['routes'][e['id']]}
            for e in doc['projects'] if e['capabilities']['capture']['channel'] == 'global']


def mapping_bytes(doc):
    # Same encoding as tools/connect-capture.py, so migrated rows regenerate byte-identically.
    return k.encode({'schema': 1, 'projects': mapping_rows(doc)})


def git(path, *args):
    env = {'PATH': '/usr/bin:/bin', 'HOME': '/', 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0', 'GIT_OPTIONAL_LOCKS': '0'}
    r = subprocess.run(['/usr/bin/git', '-C', str(path), 'rev-parse', *args], env=env,
                       capture_output=True, text=True, timeout=10)
    return r.stdout.rstrip('\n') if r.returncode == 0 else None


def checkout_root(value):
    """An existing main checkout root, canonical, not a linked worktree."""
    p = k.absolute(value)
    if str(p.resolve()) != str(p) or not p.is_dir(): raise Blocked('project must be an existing canonical directory')
    if git(p, '--show-toplevel') != str(p): raise Blocked('project is not a Git checkout root')
    common = git(p, '--path-format=absolute', '--git-common-dir')
    if common is None or Path(common) != p / '.git': raise Blocked('project is a linked worktree; install its main checkout')
    return p


def busy(root):
    state = root / k.STATE
    for name in BUSY:
        if (state / name).exists(): raise Blocked('a kit update is unfinished; finish or roll it back first')


def find(doc, root=None, ident=None):
    for e in doc['projects']:
        if (root is not None and e['root'] == str(root)) or (ident is not None and e['id'] == ident):
            return e
    return None


def public_entry(e):
    """An entry without private paths: the archive record shows only as the search capability."""
    out = json.loads(json.dumps({key: e[key] for key in ('id', 'name', 'root', 'group', 'capabilities')}))
    rec = e.get('archive')
    out['capabilities']['search'] = {'enabled': rec is not None, 'alias': rec['alias'] if rec else None}
    if rec: out['archive'] = {'managed_by_kit': True, 'principals': sorted(rec['principals'].values()),
                              'worker': rec['worker']}
    return out | ({'history': e['history']} if 'history' in e else {})


# --- one write: lock, backups, marker, writes, list last ---------------------------------

def restore(root):
    """Restore an interrupted write from its backup. Returns the op id, or None."""
    state = root / k.STATE
    marker = private_json(state / MARKER)
    if marker is None: return None
    op = marker.get('op')
    if not isinstance(op, str) or not re.fullmatch('[a-f0-9]{32}', op): raise Blocked('invalid project op marker')
    bdir = state / BACKUPS / op
    record = private_json(bdir / 'op.json')
    if record is None or record.get('op') != op: raise Blocked('project op backup missing; inspect ' + str(bdir))
    if record['command'] == 'dashboard-python':
        restore_dashboard_python(root, record)
        return op
    if (set(record) != {'op', 'command', 'files'} or not isinstance(record['files'], list)
            or any(not isinstance(f, dict) or set(f) != {'path', 'before'} for f in record['files'])):
        raise Blocked('invalid ordinary project op receipt')
    for f in reversed(record['files']):
        path = k.absolute(f['path']); before = f['before']
        if k.signature(path) == before: continue
        if before is None:
            path.unlink()
        else:
            raw = k.regular(bdir / before['sha256'])
            if raw is None or k.digest(raw) != before['sha256']: raise Blocked('corrupt project op backup')
            k.atomic(path, raw, before['mode'])
    (state / MARKER).unlink()
    return op


def prune(state):
    d = state / BACKUPS
    ops = sorted((p for p in d.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime)
    for p in ops[:-KEEP_BACKUPS]:
        record = private_json(p / 'op.json') or {}
        if record.get('command') == 'dashboard-python' and record.get('status') != 'UNDONE':
            continue  # explicit undo remains available through the repair window
        for child in p.iterdir(): child.unlink()
        p.rmdir()


@contextmanager
def operation(root, ctx):
    with k.lock(root), (k.lock(ctx['registration_root']) if ctx else nullcontext()):
        restored = restore(root)
        busy(root)
        yield restored


def commit(root, command, paths, steps):
    """Back up `paths`, run `steps` in order; any failure restores the backup before re-raising."""
    state = root / k.STATE
    op = uuid.uuid4().hex
    bdir = state / BACKUPS / op
    (state / BACKUPS).mkdir(mode=0o700, exist_ok=True); bdir.mkdir(mode=0o700)
    record = {'op': op, 'command': command, 'files': []}
    for path in paths:
        before = k.signature(path)
        if before is not None:
            k.atomic(bdir / before['sha256'], k.regular(path), 0o600)
        record['files'].append({'path': str(path), 'before': before})
    k.atomic(bdir / 'op.json', k.encode(record))
    k.atomic(state / MARKER, k.encode({'op': op}))
    try:
        for name, step in steps:
            checkpoint('before-' + name)
            step()
        checkpoint('before-clear')
    except Exception:
        restore(root)
        raise
    (state / MARKER).unlink()
    prune(state)
    return op


def guarded(path, data, mode=0o600):
    before = k.signature(path)
    if data is None:
        if before is not None: k.guarded_write(path, before, None, None)
        return
    after = {'sha256': k.digest(data), 'mode': before['mode'] if before else mode}
    if before != after: k.guarded_write(path, before, after, data)


# --- commands -----------------------------------------------------------------------------

def cmd_list(root, dashboard_config=False):
    doc = load(root)
    if dashboard_config:
        data = dashboard_bytes(doc or empty())
        return {'status': 'OK', 'dashboard_projects': json.loads(data) if data else []}
    out = {'status': 'OK', 'projects': [public_entry(e) for e in (doc or empty())['projects']],
           'list': 'present' if doc else 'absent'}
    try:
        now = recorded_endpoint(root / k.STATE / A.CONFIG)
        for r in capture_rows(root, now, A.ENDPOINT):
            if r['endpoint'] == UNIDENTIFIED:  # not a finding: these may simply wait for the endpoint in use
                out['undelivered_unidentified'] = {'waiting': r['waiting'], 'blocked': r['blocked']}
            elif r['endpoint'] != now:
                out.setdefault('undelivered_elsewhere', {'endpoint_in_use': now or 'unreadable', 'rows': []})['rows'].append(r)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        out['undelivered_elsewhere'] = {'status': 'NOT_READ', 'reason': str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
    try:
        rows = [{key: row[key] for key in ('id', 'name', 'root', 'principals')}
                | {'next': 'repeat its `project install` command to finish it, or drop it: ' + drop_command(root, row)}
                for row in enrolments(root, doc)]
        if rows: out['unfinished_installs'] = rows
    except (ValueError, OSError) as exc:
        out['unfinished_installs'] = {'status': 'NOT_READ', 'reason': str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
    try:
        codex = codex_health(root, doc)
        if codex:
            out['codex_capture'] = {'projects': codex['projects'], 'hooks_not_run_yet': codex['not_run']}
            if codex['stale']: out['codex_capture']['dropped_by_the_next_write'] = codex['stale']
            if codex['problem']: out['codex_capture'].update(problem=codex['problem'], fix=codex['fix'])
    except (ValueError, OSError) as exc:
        out['codex_capture'] = {'status': 'NOT_READ', 'reason': str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
    try:
        found = worker_health(root)
        if found: out['capture_worker'] = found
    except (ValueError, OSError) as exc:
        out['capture_worker'] = {'status': 'NOT_READ', 'reason': str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
    if (root / k.STATE / MARKER).exists(): out['interrupted'] = 'a project write was interrupted; the next write command restores it'
    return out


def connect(root, project, apply, contract=None, dashboard=None, work_dirs=(), obsidian=(), *, rules_paths=()):
    """Run the existing connect-project step in-process; returns its report."""
    argv = (['--managed-root', str(root), '--project', str(project)] + (['--apply'] if apply else []) + list(obsidian)
            + (['--search-contract', str(contract)] if contract else [])
            + (['--dashboard-project', dashboard] if dashboard else [])
            + [x for w in work_dirs for x in ('--work-dir', w)]
            + [x for path in rules_paths for x in ('--rules-path', path)])
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = connection().main(argv)
    report = json.loads(buf.getvalue())
    if code != 0 or report.get('status') == 'BLOCKED':
        raise Blocked('connect-project: ' + '; '.join(report.get('conflicts') or [report.get('reason', 'blocked')]))
    return report


def created_work(project, report):
    """work/ READMEs the connect step will create: part of the guarded set, so a failed write removes them."""
    return [project / a['file'] for a in report['actions'] if a['action'] == 'create' and a['file'].startswith('work/')]


def check_mapping(root, ctx, doc):
    """The mapping on disk must be exactly what the current list generates (D-3)."""
    if ctx is None: return
    if doc is None:
        raise Blocked('capture is registered but the project list is absent: run `kit.py project migrate` first')
    now = k.regular(ctx['mapping'])
    expected = mapping_bytes(doc) if (now is not None or mapping_rows(doc)) else None
    if now != expected:
        raise Blocked('capture mapping differs from the project list; it was edited outside the kit')


def exists(path):
    """Like os.path.lexists, but a folder that may not be searched raises instead of reading as absent."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def hook_commands(path, *needles):
    """Commands in a Claude or Codex hooks file that mention one of the given scripts. The setup table uses it too.
    A blank file and `"hooks": null` or `[]` hold no hook. A file that cannot be understood is refused by name: it is not
    proof that there is no hook."""
    try:
        raw = k.regular(path) if exists(path) else None
        if raw is None or not raw.strip(): return []
        doc = strict(raw)
        if isinstance(doc, dict) and doc.get('hooks') in (None, []): return []
        found = set()
        for groups in hook_doc(raw)['hooks'].values():
            for command in (h['command'] for g in groups for h in g['hooks'] if 'command' in h):
                if not isinstance(command, str): raise Blocked('unsupported hooks configuration')
                if any(n in command for n in needles): found.add(command)
        return sorted(found)
    except (ValueError, OSError) as exc:
        raise Blocked(f'the hooks in {path} cannot be read: ' + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)) from exc


def project_hooks(root, *needles):
    """[(file, command)] of a project's own hooks that mention one of the given scripts."""
    return [(path, command) for path in (Path(root) / f for f in PROJECT_HOOK_FILES) for command in hook_commands(path, *needles)]


def runs_handoff(root, path, home):
    """Whether a hook in this file runs a script of the removed native handoff of this kit, also through the loader the
    old connector wrote outside the kit. The file is only read, so a link to it is followed."""
    kept = [str(root / d) for d in k.HANDOFF_DIRS]
    for command in hook_commands(Path(os.path.realpath(path)), 'session-size'):
        if any(re.search(r'(?<![\w./-])' + re.escape(d), command) for d in kept): return True  # also a path with spaces
        words = re.split(r'[\s"\'=;&|()]+', command)  # also scan nested commands
        try:
            words.extend(shlex.split(command))
        except ValueError:
            pass  # Keep the original matches even with unfinished quotes.
        for word in words:
            word = os.path.realpath(re.sub(r'^(~|\$HOME|\$\{HOME\})(?=/)', lambda _: str(home), word))
            if any((word + os.sep).startswith(d + os.sep) for d in kept): return True
            if word.endswith('/session-size/session_guard.py') and os.path.isfile(word):
                if any(d.encode() in Path(word).read_bytes() for d in kept): return True
    return False


def handoff_hooks(root, home=None):
    """The files whose hooks run the removed native handoff of this kit: user-level ones and those of listed projects.
    A hooks file or a project list that cannot be read is refused: it is not proof that there is no hook."""
    homes = [Path(home or Path.home())]
    for name in (INSTRUCTION_REG, CAPTURE_REG):
        registered = ((private_json(root / k.STATE / name) or {}).get('spec') or {}).get('home')
        if registered: homes.append(Path(registered))
    files = {str(h / name): h for h in homes for name in HOOK_FILES.values()}
    for entry in (load(root) or empty())['projects']:
        files.update({str(Path(entry['root']) / name): homes[0] for name in PROJECT_HOOK_FILES})
    return [path for path, h in files.items() if runs_handoff(root, path, h)]


def refuse_other_hooks(project, ctx):
    """Before the kit starts to capture a project: a hook of the project or a user-level one that the kit did not
    register would keep capturing it as well. The kit's own user-level hook is exactly the recorded command."""
    files = sorted({str(path) for path, _ in project_hooks(project, *CLAUDE_HOOKS)})
    if files:
        raise Blocked('this project has its own Claude capture hook in ' + ' and '.join(files) + ': with the global hook every turn '
                      'would be captured twice. Remove that hook, then repeat this command')
    settings = k.absolute(ctx['home']) / HOOK_FILES['claude']
    record = private_json(ctx['registration_root'] / k.STATE / 'current.json') or {}
    if [c for c in hook_commands(settings, *CLAUDE_HOOKS) if c != record.get('command')]:
        raise Blocked(f'{settings} holds a Claude capture hook that this kit did not register: it runs for every project, so every turn '
                      'would be captured twice. Remove that hook, then repeat this command')


def capture_route(root, doc, name, args):
    rows = list(doc['routes'].values())
    credential = k.absolute(args.capture_credential)
    if args.capture_queue: queue = k.absolute(args.capture_queue)
    elif rows and len({r['queue_dir'] for r in rows}) == 1: queue = Path(rows[0]['queue_dir'])
    else: queue = credential.parent / 'capture-queue'
    if args.capture_status: status = k.absolute(args.capture_status)
    elif rows and len({str(Path(r['status_file']).parent) for r in rows}) == 1:
        status = Path(rows[0]['status_file']).parent / f'global-claude-{name}.status.jsonl'
    else: status = credential.parent / f'global-claude-{name}.status.jsonl'
    source = args.source_instance or f'claude-code-{name}'
    return {'source_instance': source, 'credential_file': str(credential), 'queue_dir': str(queue), 'status_file': str(status)}


def archive_surface(root, cfg, entry, route):
    """Files the kit derives for an archive-managed entry: {path: bytes}. Credentials are not here."""
    rec = entry['archive']
    routes_path = Path(cfg['search_routes'])
    out = {routes_path: A.routes_with(k.regular(routes_path), rec['alias'], A.search_route(cfg, entry['id'], rec)),
           Path(rec['files']['search_contract']): A.contract_bytes(root, rec['alias'])}
    if rec['worker']:
        out[Path(rec['files']['plist'])] = A.plist_bytes(cfg, root, entry['id'], route, rec, entry['name'])
    return out


def install(root, args):
    project = checkout_root(args.project)
    busy(root)
    ctx = capture_context(root)
    cfg = A.load_config(root, private_json)
    before = load(root)
    check_mapping(root, ctx, before); check_codex(root, before)
    doc = json.loads(json.dumps(before or empty()))
    entry = find(doc, root=project)
    new_entry = entry is None
    unfinished = enrolments(root, before) if new_entry else []
    resumed = next((row for row in unfinished if row['root'] == str(project)), None)
    if args.id: canonical_uuid(args.id)
    if args.name and not NAME.fullmatch(args.name): raise Blocked('invalid --name')
    if entry:
        if args.id and args.id != entry['id']: raise Blocked(f"project is listed as {entry['id']}")
        if args.name and args.name != entry['name']: raise Blocked(f"project is listed as {entry['name']}; renaming is not supported")
    else:
        ident = args.id or (resumed['id'] if resumed else str(uuid.uuid4()))
        name = args.name or (resumed['name'] if resumed else project.name)
        if resumed: check_enrolment(root, args, resumed, ident, name, cfg is not None and not args.capture_credential)
        for row in unfinished:
            if row is not resumed and (row['id'] == ident or row['name'] == name):
                raise Blocked(f"this id or name belongs to the unfinished install of {row['root']}: finish that one, or drop it: "
                              + drop_command(root, row))
        if find(doc, ident=ident): raise Blocked('project id is already listed for another root')
        if any(e['name'] == name for e in doc['projects']): raise Blocked(f'name {name} is taken; pass --name')
        entry = {'id': ident, 'name': name, 'root': str(project), 'group': None,
                 'capabilities': {'capture': {'enabled': False, 'channel': None}}}
        doc['projects'].append(entry)
    rec = entry.get('archive')
    enroll = cfg is not None and new_entry and not args.capture_credential
    if rec is not None:
        if cfg is None: raise Blocked('this project has kit-managed archive access but the archive configuration is absent')
        if args.capture_credential or (args.no_capture and 'capture' in rec['principals']):
            raise Blocked('archive access is managed by the kit for this project: turn capture on with `kit.py project capture --enable`; '
                          'to turn it off, remove and install the project again')
    capture = entry['capabilities']['capture']
    routed = capture['channel'] == 'global'  # captured by the kit before this command
    if args.no_dashboard:
        entry['capabilities'].pop('dashboard', None)
    elif args.dashboard_id:
        old = entry['capabilities'].get('dashboard', {})
        cap = {**old, 'id': args.dashboard_id, 'name': args.dashboard_name or old.get('name') or entry['name']}
        if args.dashboard_workflow == '': cap.pop('workflow', None)
        elif args.dashboard_workflow is not None: cap['workflow'] = args.dashboard_workflow
        if args.dashboard_update_label == '': cap.pop('updateLabel', None)
        elif args.dashboard_update_label is not None: cap['updateLabel'] = args.dashboard_update_label
        entry['capabilities']['dashboard'] = cap
    elif args.dashboard_name or args.dashboard_workflow is not None or args.dashboard_update_label is not None:
        raise Blocked('--dashboard-name, --dashboard-workflow and --dashboard-update-label need --dashboard-id')
    if (args.obsidian_vault is None) != (args.obsidian_port is None):
        raise Blocked('--obsidian-vault and --obsidian-port go together')
    if args.clear_obsidian:
        entry['capabilities'].pop('obsidian', None)
    elif args.obsidian_vault is not None:
        if not os.path.isabs(args.obsidian_vault): raise Blocked('--obsidian-vault must be an absolute path')
        entry['capabilities']['obsidian'] = {'vault': os.path.realpath(args.obsidian_vault), 'port': args.obsidian_port}
    if resumed and resumed['endpoint'] != cfg['endpoint']:
        raise Blocked(f"the unfinished install of this project used the archive at {resumed['endpoint']}, now {cfg['endpoint']} is "
                      'recorded: record the first one again with `kit.py project archive`, or drop the install: '
                      + drop_command(root, resumed))
    server = A.Server(cfg) if cfg is not None and (enroll or rec is not None) else None
    if enroll:
        with_capture = not args.no_capture
        if with_capture and ctx is None: raise Blocked('global capture is not registered in this kit; pass --no-capture')
        files, worker = A.plan_files(cfg, root, entry['id'], entry['name'], with_capture)
        rec = entry['archive'] = A.new_record(entry['id'], entry['name'], files, worker, with_capture)
        if with_capture:
            ns = argparse.Namespace(capture_credential=files['capture_credential'], capture_queue=args.capture_queue,
                                    capture_status=args.capture_status, source_instance=args.source_instance)
            doc['routes'][entry['id']] = capture_route(root, doc, entry['name'], ns)
            capture.update(enabled=True, channel='global')
    elif args.no_capture:
        if capture['channel'] == 'project-local': raise Blocked('captured by a project-local hook; retire it separately')
        capture.update(enabled=False, channel=None); doc['routes'].pop(entry['id'], None)
    elif args.capture_credential:
        if ctx is None: raise Blocked('global capture is not registered in this kit')
        if capture['channel'] == 'project-local': raise Blocked('captured by a project-local hook; converting it is a separate step')
        existing = doc['routes'].get(entry['id'])
        explicit = args.capture_queue or args.capture_status or args.source_instance
        if not (existing and existing['credential_file'] == str(k.absolute(args.capture_credential)) and not explicit):
            doc['routes'][entry['id']] = capture_route(root, doc, entry['name'], args)  # an existing route is kept as is
        capture.update(enabled=True, channel='global')
    elif new_entry and ctx is not None:
        raise Blocked('capture needs an archive configuration (`kit.py project archive`), --capture-credential or --no-capture')
    turns_on = capture['channel'] == 'global' and not routed
    if turns_on: refuse_other_hooks(project, ctx)
    validate(doc)
    if ctx and mapping_rows(doc) != mapping_rows(before or empty()):
        dispatcher(root).validate_mapping({'schema': 1, 'projects': mapping_rows(doc)})
        route = doc['routes'].get(entry['id'])
        if route and not enroll: dispatcher(root).private_file(route['credential_file'], limit=64 * 1024)
    surface, bootstrap_needed = {}, False
    if rec is not None:
        server.health()
        if enroll:
            taken = [role for role, path in rec['files'].items() if os.path.lexists(path)]
            if taken: raise Blocked('files for this project already exist: ' + ', '.join(sorted(taken)))
            if rec['alias'] in A.routes_doc(k.regular(Path(cfg['search_routes'])))['projects']:
                raise Blocked(f"search route alias {rec['alias']} already exists")
            if rec['worker'] and A.worker_loaded(rec['worker']): raise Blocked(f"worker {rec['worker']} is already loaded")
        else:
            problems = A.probe(server, entry['id'], rec)
            if problems: raise Blocked('; '.join(problems) + ' — no grant is re-issued automatically; remove and install again')
            bootstrap_needed = bool(rec['worker']) and not A.worker_loaded(rec['worker'])
        surface = archive_surface(root, cfg, entry, doc['routes'].get(entry['id']))
    contract = rec['files']['search_contract'] if rec is not None and not enroll else None
    dash_cfg = DB.load_config(root, private_json)
    if dash_cfg and dash_cfg['projects'] == str(dashboard_path(root)):
        dash_id = entry['capabilities'].get('dashboard', {}).get('id')  # the list being written (N7)
    else:
        dash_id = DB.dashboard_id(dash_cfg, project) if dash_cfg else None
    check_dashboard(root, before)
    new_dash = dashboard_bytes(doc)
    rules_paths = getattr(args, 'rules_path', ())
    report = connect(root, project, False, contract, dash_id, getattr(args, 'work_dir', ()),
                     obsidian_args(entry), rules_paths=rules_paths)
    files = [project / n for n in ('AGENTS.local.md', 'CLAUDE.local.md', '.gitignore')]
    new_list = encode(doc)
    dash_changed = k.regular(dashboard_path(root)) != new_dash
    archive_changes = []
    for path, data in surface.items():
        current = k.regular(path)
        if current != data:
            action = 'update archive configuration'
            if str(path) == rec['files']['search_contract']:
                action = 'create archive search guide' if current is None else 'refresh archive search guide'
            archive_changes.append({'file': str(path), 'action': action})
    if bootstrap_needed:
        archive_changes.append({'action': 'start archive worker'})
    unchanged = (k.regular(root / k.STATE / LIST) == new_list and not archive_changes and not dash_changed
                 and all(a['action'] in ('noop', 'present') for a in report['actions']))
    out = {'status': 'NOOP' if unchanged else 'PLANNED', 'project': public_entry(entry),
           'connection': report['actions'], 'capture_rows': len(mapping_rows(doc))}
    if archive_changes: out['archive_changes'] = archive_changes
    if report.get('obsidian'): out['obsidian'] = report['obsidian']
    if dash_cfg: out['dashboard'] = {'project': dash_id} if dash_id else {'project': None, 'note': 'root is not in the dashboard projects config'}
    if dash_changed:
        out.setdefault('dashboard', {})['restart'] = dashboard_restart(root)
    if enroll:
        out['archive'] = {'authority': 'uses the operator secret file named in the archive configuration',
                          'will_issue': sorted(rec['principals'].values()), 'worker': rec['worker'],
                          'files': sorted(rec['files']),
                          'search_contract': 'written on apply and pointed to from the managed block'}
        if resumed: out['archive']['resumes'] = 'finishes the unfinished install of this project; its earlier grants are revoked first'
    elif rec is not None:
        out['archive'] = {'grants': 'accepted by the server', 'worker': (
            'bootstrap needed' if bootstrap_needed else ('loaded' if rec['worker'] else 'none'))}
    elif cfg is None:
        out['not_done'] = ['archive access: no archive configuration (`kit.py project archive`)']
    if (cfg is not None and rec is not None and cfg['worker']['kind'] == 'none' and 'capture' in rec['principals']
            and not (root / k.STATE / A.WORKERS).exists()):
        out['supervise'] = SUPERVISE
    if unchanged or not args.apply:
        if not unchanged: out['status'] = 'PLANNED (dry-run; pass --apply to write)'
        return out
    paths = files + created_work(project, report) + list(surface) + ([ctx['mapping']] if ctx else []) + [dashboard_path(root)]
    if dash_changed: dashboard_validated(root, new_dash)
    if enroll: paths = [Path(rec['files'][r]) for r in ('capture_credential', 'search_secret', 'search_epoch')
                        if r in rec['files']] + paths
    with operation(root, ctx) as restored:
        if rec is not None and rec['worker']:
            plist = Path(rec['files']['plist'])
            if enroll or bootstrap_needed or k.regular(plist) != surface[plist]:
                k.approved_interpreter(root, cfg['worker']['python'])
        if load(root) != before: raise Blocked('project list changed while planning')
        if new_entry and enrolments(root, before) != unfinished: raise Blocked('the unfinished installs changed while planning')
        if turns_on: refuse_other_hooks(project, ctx)
        check_mapping(root, ctx, before)
        steps = [('surface', lambda: [guarded(p, data) for p, data in surface.items()]),
                 ('connect', lambda: connect(root, project, True, rec['files']['search_contract'] if rec else None, dash_id,
                                             getattr(args, 'work_dir', ()), obsidian_args(entry),
                                             rules_paths=rules_paths))]
        if ctx: steps.append(('mapping', lambda: guarded(ctx['mapping'], mapping_bytes(doc))))
        check_dashboard(root, before)
        steps.append(('dashboard', lambda: guarded(dashboard_path(root), new_dash)))
        if enroll:
            # Cleared in the same guarded write as the list: a stop before the end restores the record too.
            others = [row for row in unfinished if row is not resumed]
            paths.append(root / k.STATE / ENROLMENTS)
            steps.append(('enrolment', lambda: guarded(root / k.STATE / ENROLMENTS, enrolment_bytes(others))))
        last, writes, _ = list_write(root, doc)
        paths += last; steps += writes
        if enroll:
            op, minted = enroll_apply(root, server, args, entry, rec, paths, steps, others, resumed)
            out['archive']['project'] = minted
        else:
            op = commit(root, 'install', paths, steps)
    if rec is not None and rec['worker'] and (enroll or bootstrap_needed):
        out['archive']['worker'] = start_worker(root, cfg, rec, surface, 'install')
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


def start_worker(root, cfg, rec, surface, command):
    plist = Path(rec['files']['plist'])
    with k.lock(root):
        k.approved_interpreter(root, cfg['worker']['python'])
        if k.regular(plist) != surface[plist]: raise Blocked('worker plist changed before bootstrap')
        return 'started' if A.bootstrap(str(plist)) else f'bootstrap failed; files are kept: rerun {command} to retry'


def enroll_apply(root, server, args, entry, rec, paths, steps, others, resumed):
    """Record the project id and what will be issued, then the server side (project, consent, grants), then the files
    in one guarded write that also clears the record. See issue() for a failure after a grant was issued."""
    for role, path in rec['files'].items():
        if os.path.lexists(path): raise Blocked(f'{role} file appeared while planning')
    row = resumed or {'id': entry['id'], 'name': entry['name'], 'root': entry['root'], 'endpoint': server.endpoint,
                      'principals': sorted(rec['principals'].values())}
    way = 'repeat this command to finish the install with the same id, or drop it: ' + drop_command(root, row)
    if resumed is None: k.atomic(root / k.STATE / ENROLMENTS, enrolment_bytes(others + [row]))
    try:
        # A stopped run may have issued grants whose secrets are lost: none stays live, also if this run fails.
        for principal in resumed['principals'] if resumed else (): server.revoke(principal, may_be_absent=True)
        minted = server.mint(entry['id'], entry['name'], bool(args.id) or resumed is not None)
    except Exception as exc:
        raise Blocked(f'{exc}; no file was changed; {way}') from exc
    kept = f'archive project {entry["id"]} stays ({minted}, empty unless it was existing); {way}'
    return issue(root, server, 'install', entry, rec, sorted(rec['principals']), paths, steps, kept), minted


def issue(root, server, command, entry, rec, ops, paths, steps, kept):
    """Issue the grants for `ops` and write their credential files with `steps` in one guarded write.
    Any failure revokes the grants asked for, also one whose answer was lost; the file write restores itself."""
    asked = []
    try:
        writes = []
        if 'capture' in ops:
            server.consent(entry['id'])
            secret = A.new_secret(); principal = rec['principals']['capture']; asked.append(principal)
            epoch = server.grant(principal, entry['id'], 'capture', secret)
            writes.append((rec['files']['capture_credential'], A.credential_bytes(principal, epoch, secret)))
        if 'search' in ops:
            secret = A.new_secret(); principal = rec['principals']['search']; asked.append(principal)
            epoch = server.grant(principal, entry['id'], 'search', secret)
            writes += [(rec['files']['search_secret'], (secret + '\n').encode()),
                       (rec['files']['search_epoch'], f'{epoch}\n'.encode())]
        del secret
        creds = ('credentials', lambda: [guarded(Path(p), data) for p, data in writes])
        return commit(root, command, paths, [creds] + steps)
    except Exception as exc:
        failed, revoked = [], False
        for principal in asked:
            try: revoked = server.revoke(principal, may_be_absent=True) or revoked
            except Exception: failed.append(principal)
        note = kept
        if failed: note += '; MAY STILL BE LIVE until this command is repeated or they are revoked by hand: ' + ', '.join(failed)
        elif revoked: note += '; issued grants were revoked'
        raise Blocked(f'{exc}; files restored; {note}') from exc


def capture(root, args):
    """Turn capture on for one listed project with kit-managed archive access. Everything else in its entry stays.

    The plan id names the state to reach, so the same command finishes the project after a stop anywhere: before
    the write, inside it (restored first) or before the worker starts. A grant whose secret was lost in a stop is
    replaced by the retry; the server then refuses the lost one.
    """
    busy(root)
    ctx = capture_context(root)
    if ctx is None: raise Blocked('global capture is not registered in this kit: register it first (`kit.py update --capture-spec`)')
    before = load(root)
    if before is None: raise Blocked('no project list; install a project first')
    check_mapping(root, ctx, before); check_codex(root, before)
    doc = json.loads(json.dumps(before))
    entry = find(doc, root=k.absolute(args.project))
    if entry is None: raise Blocked('project is not in the list; pass its listed root')
    checkout_root(entry['root'])
    rec, state = entry.get('archive'), entry['capabilities']['capture']
    if state['channel'] == 'project-local': raise Blocked('captured by a project-local hook; converting it is a separate step')
    if rec is None:
        raise Blocked('this project has no kit-managed archive access: use `kit.py project install --capture-credential`, '
                      'or remove and install it again')
    cfg = A.load_config(root, private_json)
    if cfg is None: raise Blocked('this project has kit-managed archive access but the archive configuration is absent')
    server = A.Server(cfg); server.health()
    problems = A.probe(server, entry['id'], rec)
    if problems: raise Blocked('; '.join(problems) + ' — no grant is re-issued automatically; remove and install again')
    enable, new = 'capture' not in rec['principals'], {}
    if enable:
        refuse_other_hooks(entry['root'], ctx)
        files, worker = A.plan_files(cfg, root, entry['id'], entry['name'], True)
        new = {role: files[role] for role in ('capture_credential', 'plist') if role in files}
        taken = [role for role, path in new.items() if os.path.lexists(path)]
        if taken: raise Blocked('files for this project already exist: ' + ', '.join(sorted(taken)))
        if worker and A.worker_loaded(worker): raise Blocked(f'worker {worker} is already loaded')
        rec['principals'] = A.new_record(entry['id'], entry['name'], files, worker, True)['principals'] | rec['principals']
        rec['files'].update(new); rec['worker'] = worker
        doc['routes'][entry['id']] = capture_route(root, doc, entry['name'], argparse.Namespace(
            capture_credential=files['capture_credential'], capture_queue=None, capture_status=None, source_instance=None))
        state.update(enabled=True, channel='global')
        validate(doc)
        dispatcher(root).validate_mapping({'schema': 1, 'projects': mapping_rows(doc)})
    plist = Path(rec['files']['plist']) if rec['worker'] else None
    surface = {plist: A.plist_bytes(cfg, root, entry['id'], doc['routes'][entry['id']], rec, entry['name'])} if plist else {}
    start = plist is not None and not A.worker_loaded(rec['worker'])
    new_list, new_mapping = encode(doc), mapping_bytes(doc)
    done = not enable and not start and all(k.regular(p) == data for p, data in surface.items())
    plan_id = k.digest(k.encode({'command': 'capture-enable', 'project': entry['id'], 'endpoint': cfg['endpoint'],
                                 'list': k.digest(new_list), 'mapping': k.digest(new_mapping),
                                 'surface': {str(p): k.digest(data) for p, data in surface.items()}}))
    out = {'status': 'NOOP' if done else 'PLANNED (dry-run; pass --apply --plan-id to write)', 'plan_id': plan_id,
           'project': public_entry(entry), 'capture_rows': len(mapping_rows(doc)),
           'archive': {'will_issue': [rec['principals']['capture']] if enable else [],
                       'worker': 'none' if plist is None else 'bootstrap needed' if start else 'loaded'}}
    if enable: out['archive']['authority'] = 'uses the operator secret file named in the archive configuration'
    if cfg['worker']['kind'] == 'none' and not (root / k.STATE / A.WORKERS).exists():
        out['supervise'] = SUPERVISE
    if done or not args.apply: return out
    if args.plan_id != plan_id: raise Blocked('stale or missing plan: run without --apply and pass its plan_id as --plan-id')
    paths = [Path(p) for p in new.values()] + [p for p in surface if str(p) not in new.values()] + [ctx['mapping']]
    steps = [('surface', lambda: [guarded(p, data) for p, data in surface.items()]),
             ('mapping', lambda: guarded(ctx['mapping'], new_mapping))]
    with operation(root, ctx) as restored:
        if plist is not None: k.approved_interpreter(root, cfg['worker']['python'])
        if load(root) != before: raise Blocked('project list changed while planning')
        check_mapping(root, ctx, before)
        last, writes, _ = list_write(root, doc)
        paths += last; steps += writes
        if enable:
            refuse_other_hooks(entry['root'], ctx)
            if any(os.path.lexists(path) for path in new.values()): raise Blocked('a file of this project appeared while planning')
            op = issue(root, server, 'capture', entry, rec, ['capture'], paths, steps, 'the project keeps its archive access')
        else:
            op = commit(root, 'capture', paths, steps)
    out['archive']['will_issue'] = []
    if enable: out['archive']['issued'] = [rec['principals']['capture']]
    if start: out['archive']['worker'] = start_worker(root, cfg, rec, surface, 'this command')
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


def strip_block(text, begin, end):
    if text is None or begin not in text: return text
    pre, rest = text.split(begin, 1)
    post = rest.split(end, 1)[1]
    post = post[1:] if post.startswith('\n') else post
    pre = pre.rstrip('\n') + '\n' if pre.strip() else ''
    result = pre + post if post.strip() else pre
    return result if result.strip() else None


def drop_enrolment(root, args, ctx, before, row, rows):
    """Give up an unfinished install: revoke whatever it may have issued, then forget it. It has no files or entry."""
    cfg = A.load_config(root, private_json)
    if cfg is None: raise Blocked('this unfinished install used kit-managed archive access but the archive configuration is absent')
    out = {'status': 'PLANNED (dry-run; pass --apply to write)',
           'unfinished_install': {key: row[key] for key in ('id', 'name', 'root')}, 'archive': {'revoke': row['principals']},
           'kept': [f"archive project {row['id']}, if it was created, and its capture consent (install with --id to use it)"]}
    if cfg['endpoint'] != row['endpoint']:
        out['archive']['other_endpoint'] = (f"the install used {row['endpoint']}, the grants are revoked at {cfg['endpoint']}: "
                                            'if these are two archives, revoke them at the first one by hand')
    if not args.apply: return out
    with operation(root, ctx) as restored:
        if load(root) != before or enrolments(root, before) != rows: raise Blocked('project list changed while planning')
        server = A.Server(cfg); server.health()
        for principal in row['principals']: server.revoke(principal, may_be_absent=True)
        path = root / k.STATE / ENROLMENTS
        op = commit(root, 'remove', [path], [('enrolment', lambda: guarded(path, enrolment_bytes([r for r in rows if r is not row])))])
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


def remove(root, args):
    busy(root)
    ctx = capture_context(root)
    before = load(root)
    if args.id: canonical_uuid(args.id)
    where = k.absolute(args.project) if args.project else None
    entry = find(before or empty(), root=where, ident=args.id)
    def unfinished():
        """(rows, None), or (None, why): an unusable record stops only a removal that needs it."""
        try: return enrolments(root, before), None
        except Blocked as exc:
            if entry is None: raise
            return None, str(exc)
    rows, unusable = unfinished()
    if entry is None:
        row = next((r for r in rows if args.id == r['id'] or str(where) == r['root']), None)
        if row: return drop_enrolment(root, args, ctx, before, row, rows)
    if before is None: raise Blocked('project list is absent')
    check_mapping(root, ctx, before)
    if entry is None: raise Blocked('project is not in the list')
    doc = json.loads(json.dumps(before))
    doc['projects'] = [e for e in doc['projects'] if e['id'] != entry['id']]
    doc['routes'].pop(entry['id'], None)
    validate(doc)
    rec = entry.get('archive')
    cfg = A.load_config(root, private_json) if rec else None
    if rec and cfg is None: raise Blocked('this project has kit-managed archive access but the archive configuration is absent')
    conn = connection()
    project = Path(entry['root'])
    edits = {}
    if project.is_dir():
        for name in ('AGENTS.local.md', 'CLAUDE.local.md'):
            path = project / name
            raw = k.regular(path)
            if raw is None: continue
            text = raw.decode('utf-8'); conn.validate_markers(text)
            new = strip_block(text, conn.BEGIN, conn.END)
            if new != text: edits[path] = None if new is None else new.encode('utf-8')
    credentials = []
    if rec:
        routes_path = Path(cfg['search_routes'])
        routes_raw = k.regular(routes_path)
        if routes_raw is not None and rec['alias'] in A.routes_doc(routes_raw)['projects']:
            edits[routes_path] = A.routes_with(routes_raw, rec['alias'], None)
        for role in ('search_contract', 'plist'):
            path = Path(rec['files'][role]) if role in rec['files'] else None
            if path and k.regular(path) is not None: edits[path] = None
        credentials = [rec['files'][r] for r in ('capture_credential', 'search_secret', 'search_epoch') if r in rec['files']]
    # `capture --enable` that stopped after its grant leaves one that the entry does not name.
    possible = sorted(set(A.principals(entry['id'], True).values()) - set(rec['principals'].values())) if rec else []
    out = {'status': 'PLANNED (dry-run; pass --apply to write)', 'project': public_entry(entry),
           'files': {str(p): ('delete' if d is None else 'remove managed block' if p.name.endswith('.md') and p.parent == project
                              else 'remove route alias' if d is not None else 'delete') for p, d in edits.items()},
           'capture_rows': len(mapping_rows(doc))}
    if rec:
        out['archive'] = {'revoke': sorted(rec['principals'].values()), 'worker': rec['worker'],
                          'delete_credentials': len(credentials)}
        if possible: out['archive']['revoke_if_present'] = possible
        out['kept'] = ['.gitignore entries', 'archive data and capture consent']
    else:
        out['kept'] = ['.gitignore entries', 'archive data, grants and credential files (not managed by the kit for this project)']
    if unusable: out['unfinished_installs'] = {'status': 'NOT_READ', 'reason': unusable}
    if entry['capabilities']['capture']['channel'] == 'project-local':
        out['kept'].append('project-local capture hook (retire it separately)')
    check_dashboard(root, before)
    new_dash = dashboard_bytes(doc)
    if k.regular(dashboard_path(root)) != new_dash:
        out['dashboard'] = {'restart': dashboard_restart(root)}
    codex = list_write(root, doc)[2]
    if codex: out['codex_capture'] = codex
    if not args.apply: return out
    paths = list(edits) + ([ctx['mapping']] if ctx else []) + [dashboard_path(root)]
    stale = root / k.STATE / ENROLMENTS
    if rows is not None and k.regular(stale) is not None: paths.append(stale)
    with operation(root, ctx) as restored:
        if load(root) != before or unfinished()[0] != rows: raise Blocked('project list changed while planning')
        check_mapping(root, ctx, before)
        last, writes, codex = list_write(root, doc)  # before the first grant is revoked: a refusal changes nothing
        if codex: out['codex_capture'] = codex
        if rec:
            server = A.Server(cfg)
            server.health()
            revoked, absent = [], []
            for principal in sorted(rec['principals'].values()) + possible:
                try: present = server.revoke(principal, may_be_absent=True)
                except ValueError as exc:
                    raise Blocked(f'{exc}; nothing else changed' + (f"; already revoked: {', '.join(revoked)}" if revoked else '')) from exc
                if present: revoked.append(principal)
                else: absent.append(principal)
            if absent: out['archive']['already_absent'] = absent
            out['archive'].pop('revoke_if_present', None); out['archive']['revoke'] = sorted(revoked)
            stranded = 'revoked but not deleted credential files: ' + ', '.join(credentials)
            if rec['worker'] and not A.bootout(rec['worker']):
                raise Blocked(f"stopping worker {rec['worker']} failed; grants are revoked; {stranded}")
        check_dashboard(root, before)
        steps = [('files', lambda: [guarded(p, d) for p, d in edits.items()])]
        if ctx: steps.append(('mapping', lambda: guarded(ctx['mapping'], mapping_bytes(doc))))
        steps.append(('dashboard', lambda: guarded(dashboard_path(root), new_dash)))
        if stale in paths: steps.append(('enrolment', lambda: guarded(stale, enrolment_bytes(rows))))  # drops a row of this id
        paths += last; steps += writes
        try:
            op = commit(root, 'remove', paths, steps)
        except Exception as exc:
            if rec: raise Blocked(f'{exc}; files restored; grants are revoked; {stranded}') from exc
            raise
        # Credentials of revoked grants are deleted last and never copied into a backup.
        left = []
        for path in credentials:
            try:
                if os.path.lexists(path): os.unlink(path)
            except OSError:
                left.append(path)
        if left: out['stranded'] = 'revoked but not deleted credential files: ' + ', '.join(left)
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


def dashboard_import(root, args):
    """One-time: move a hand-kept dashboard projects file into the list's dashboard capabilities."""
    busy(root)
    ctx = capture_context(root)
    before = load(root)
    if before is None: raise Blocked('project list is absent')
    check_mapping(root, ctx, before)
    check_dashboard(root, before)
    src = k.absolute(args.source_file)
    try:
        rows = json.loads(src.read_bytes())
    except (OSError, ValueError):
        raise Blocked('the projects file is not readable JSON') from None
    if not isinstance(rows, list) or not rows: raise Blocked('the projects file must be a non-empty JSON array')
    doc = json.loads(json.dumps(before))
    conflicts = []
    for row in rows:
        if not isinstance(row, dict) or not {'id', 'name', 'root'} <= set(row) <= set(DB.ROW_KEYS):
            raise Blocked('invalid row in the projects file')
        entry = find(doc, root=Path(row['root']))
        if entry is None:
            conflicts.append(f"{row['id']}: root is not a listed project"); continue
        old = entry['capabilities'].get('dashboard')
        if old and old['id'] != row['id']:
            conflicts.append(f"{row['id']}: project already has dashboard id {old['id']}"); continue
        entry['capabilities']['dashboard'] = {key: row[key] for key in DB.ROW_KEYS if key != 'root' and key in row}
    if conflicts: return {'status': 'BLOCKED', 'conflicts': conflicts}
    validate(doc)
    generated = {r['id']: r for r in DB.rows(dashboard_entries(doc))}
    imported = {r['id']: {key: r[key] for key in DB.ROW_KEYS if key in r} for r in rows}
    if generated != imported:
        raise Blocked('the generated projects file would not match the imported one')
    data = dashboard_bytes(doc)
    out = {'status': 'NOOP' if k.regular(dashboard_path(root)) == data and encode(doc) == encode(before)
           else 'PLANNED (dry-run; pass --apply to write)',
           'dashboard_projects': list(generated), 'file': str(dashboard_path(root)),
           'next': 'point `project dashboard --projects` and DASHBOARD_PROJECTS at this file, then restart the dashboard containers'}
    if out['status'] == 'NOOP' or not args.apply: return out
    dashboard_validated(root, data)
    with operation(root, ctx) as restored:
        if load(root) != before: raise Blocked('project list changed while planning')
        check_dashboard(root, before)
        last, writes, _ = list_write(root, doc)
        op = commit(root, 'dashboard-import', [dashboard_path(root)] + last,
                    [('dashboard', lambda: guarded(dashboard_path(root), data))] + writes)
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


# --- dashboard publish reminder (T36): the kit's own Stop hook, only with a dashboard ------------

REMINDER_REG = 'dashboard-reminder.json'
REMINDER = 'tools/dashboard_reminder.py'
HOOK_FILES = {'claude': '.claude/settings.json', 'codex': '.codex/hooks.json'}
HOME_OWNER = '.agents/.ai-factory-instructions/owner.json'
REMINDER_TIMEOUT = 15


def reminder_home(root, explicit):
    """The home a kit registration names, or --home; never guessed from the environment."""
    named = set()
    for name in (CAPTURE_REG, INSTRUCTION_REG):
        reg = private_json(root / k.STATE / name)
        home = reg.get('spec', {}).get('home') if isinstance(reg, dict) and isinstance(reg.get('spec'), dict) else None
        if isinstance(home, str): named.add(str(k.absolute(home)))
    if explicit is not None:
        home = str(k.absolute(explicit))
        if named and named != {home}: raise Blocked('--home differs from the home the kit registrations name')
        named = {home}
    if len(named) > 1: raise Blocked('the kit registrations name different homes')
    if not named: return None
    home = k.absolute(named.pop())
    if not home.is_dir(): raise Blocked('the home directory does not exist')
    owner = private_json(home / HOME_OWNER)
    if owner is not None and owner != {'schema': 1, 'root': str(root)}:
        raise Blocked('home already bound to another managed root')  # one kit per home (T15 A17)
    return home


def reminder_command(root, host, interpreter=None):
    python = k.approved_interpreter(root, default=sys.executable) if interpreter is None else interpreter
    if not Path(python).is_absolute(): raise Blocked('the Python running the kit has no absolute path')
    return shlex.join([str(python), '-I', '-B', str(root / REMINDER), '--kit', str(root), '--host', host])


def hook_doc(raw):
    """A host hook file (Claude settings.json or Codex hooks.json) in the shape the kit's hook writers accept."""
    doc = {} if raw is None else strict(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get('hooks', {}), dict): raise Blocked('unsupported hooks configuration')
    for groups in doc.get('hooks', {}).values():
        if not isinstance(groups, list): raise Blocked('unsupported hooks configuration')
        for g in groups:
            if not isinstance(g, dict) or not isinstance(g.get('hooks'), list) or any(not isinstance(h, dict) for h in g['hooks']):
                raise Blocked('unsupported hooks configuration')
    return doc


def permissions_digest(raw):
    # Same pin as connect-capture.py (C6): only the own hook and the permissions section.
    d = strict(raw) if raw is not None else {}
    return k.digest(k.encode(d.get('permissions') if isinstance(d, dict) else None))


REMINDER_LABEL = 'AI Factory dashboard reminder'


def reminder_handler(command):
    handler = {'type': 'command', 'command': command, 'timeout': REMINDER_TIMEOUT}
    # Codex lists hooks for trust review by this label (like the archive hooks); Claude needs no trust step.
    if command.endswith('--host codex'): handler['statusMessage'] = REMINDER_LABEL
    return handler


def hook_places(hooks, command):
    """[(event, group number, group)] of every hook that runs exactly this command."""
    return [(event, i, g) for event, groups in hooks.items() for i, g in enumerate(groups)
            for h in g['hooks'] if h.get('command') == command]


def drop_group(hooks, event, i, keep_places):
    """Delete one group. Codex keys the trust of a hook by its place, so in its file (`keep_places`) a group that is not the
    last of its event becomes an empty one: the groups after it stay where they are."""
    if keep_places and i != len(hooks[event]) - 1:
        hooks[event][i] = {'hooks': []}
        return
    del hooks[event][i]
    if not hooks[event]: del hooks[event]


def edit_reminder(doc, name, old, wanted):
    """Move this file's reminder hook from `old` (the registered command or None) to `wanted` (None = absent).

    Only the exact own group is touched; other hooks keep their order. Returns True when the document changed."""
    hooks = doc.setdefault('hooks', {})
    if old is None:
        if wanted is None: return False
        if hook_places(hooks, wanted): raise Blocked(f'{name} already has a reminder hook the kit did not register')
        hooks.setdefault('Stop', []).append({'hooks': [reminder_handler(wanted)]})
        return True
    found = hook_places(hooks, old)
    if not found:
        if wanted is None: return False  # the owner already removed it
        raise Blocked(f'the registered reminder hook is missing from {name}: remove it with --no-reminder --apply, then register again')
    if len(found) != 1 or found[0][0] != 'Stop' or found[0][2] != {'hooks': [reminder_handler(old)]}:
        raise Blocked(f'the registered reminder hook in {name} was changed: remove it with --no-reminder --apply, then register again')
    _, i, _ = found[0]
    if wanted == old: return False
    if wanted is None:
        drop_group(hooks, 'Stop', i, keep_places=old.endswith('--host codex'))
    else:
        hooks['Stop'][i] = {'hooks': [reminder_handler(wanted)]}  # same place
    return True


def check_reminder_record_interpreters(root, record):
    """A replacement record republishes every retained command, even for absent hosts."""
    if record is None or k.regular(root / k.STATE / REMINDER_REG) == record:
        return
    for hook in strict(record)['hooks']:
        try:
            k.approved_interpreter(root, shlex.split(hook['command'])[0])
        except ValueError as exc:
            raise Blocked(f'{exc}; remove the reminder with --no-reminder --apply or repair with --python, '
                          'then register it again') from exc


def reminder_plan(root, args):
    """Return (report, writes, record bytes or None) for the reminder hook.

    Writes are (path, bytes or None, mode) tuples.
    """
    rec_path = root / k.STATE / REMINDER_REG
    prior = private_json(rec_path)
    if prior is not None and (not isinstance(prior, dict) or prior.get('schema') != 1 or not isinstance(prior.get('hooks'), list)):
        raise Blocked('invalid dashboard reminder record')
    owned = {h['host']: h for h in (prior or {'hooks': []})['hooks']}
    report, targets = {'action': 'remove' if args.no_reminder else 'register', 'hosts': {}}, {}
    if not args.no_reminder:
        home = reminder_home(root, args.home)
        if home is None:
            report['note'] = 'no kit registration names the home: pass --home to register the reminder'
        elif not (root / REMINDER).is_file():
            report['note'] = 'the reminder hook is not installed in this kit: update the kit, then rerun'
        else:
            targets = {host: home / rel for host, rel in HOOK_FILES.items() if (home / rel).parent.is_dir()}
    writes, hooks = [], []
    if not args.no_reminder:  # registering never drops a host it cannot see now; only --no-reminder removes
        hooks = [owned[h] for h in sorted(set(owned) - set(targets))]
    for host in sorted(set(targets) | (set(owned) if args.no_reminder else set())):
        old = owned.get(host)
        if old and host in targets and str(targets[host]) != old['path']:
            raise Blocked('the reminder is registered in another home: remove it with --no-reminder --apply first')
        path = k.absolute(old['path'] if old else targets[host])
        raw = k.regular(path)
        doc = hook_doc(raw)
        wanted = (old['command'] if old else reminder_command(root, host)) if host in targets else None
        if old and wanted and raw is not None and permissions_digest(raw) != old['permissions']:
            raise Blocked(f'the permissions in {path.name} changed since the reminder was registered: review them, '
                          'remove the reminder with --no-reminder --apply, then register it again')
        changed = edit_reminder(doc, path.name, old['command'] if old else None, wanted)
        created = old['created'] if old else raw is None
        data = k.encode(doc) if changed else raw
        if changed and wanted is None and created and doc == {'hooks': {}}: data = None  # the file was the kit's own
        mode = k.signature(path)['mode'] if raw is not None else 0o600
        if changed: writes.append((path, data, mode))
        report['hosts'][host] = {'file': str(path), 'hook': ('registered' if not changed else 'register' if not old else 'update')
                                 if wanted else ('remove' if changed else 'absent')}
        if wanted: hooks.append({'host': host, 'path': str(path), 'command': wanted, 'created': created,
                                 'permissions': permissions_digest(data)})
    if any(h['host'] == 'codex' for h in hooks):
        report['codex_trust'] = ('Codex runs a new or changed hook only after the owner reviews and trusts it in Codex (/hooks); '
                                 'the kit never writes Codex trust')
    if not args.no_reminder:
        report['remove_with'] = 'rerun this command with --no-reminder --apply'
    hooks.sort(key=lambda h: h['host'])
    record = k.encode({'schema': 1, 'hooks': hooks}) if hooks else None
    check_reminder_record_interpreters(root, record)
    return report, writes, record


# --- Codex capture (T52 S6): the kit's own hook pair in ~/.codex/hooks.json and the catcher's mapping -------------

CODEX_STATE = 'codex-capture.json'  # both the record and the mapping the catcher reads; only this file writes it
CODEX_EVENTS = ('UserPromptSubmit', 'Stop')
CODEX_LABEL = 'AI Factory Codex capture'
CODEX_TIMEOUT = 10
CODEX_TAIL = 256 * 1024
CODEX_ALL_OFF = '`kit.py project codex --disable --all`'
CODEX_TRUST = (f'open /hooks in Codex and trust the two hooks labelled "{CODEX_LABEL}" (UserPromptSubmit and Stop): Codex runs a new or '
               'changed hook only after that, and the kit never writes Codex trust')
CODEX_SUPERVISE = (f'no worker sends the Codex queue yet: each Codex event sends one queued item, so a backlog does not shrink by itself. {WORKER_INSTALL} '
                   'installs the worker of this kit, which sends it')


def codex_command(root, home, python):
    """The one command of both hooks. The status file is named after its inputs: lines of an older command never count."""
    state = root / k.STATE
    mark = k.digest(k.encode({'schema': 1, 'kit': str(root), 'python': str(python), 'home': str(home)}))[:12]
    return shlex.join(['/usr/bin/env', f'AF_CODEX_CATCHER_MAP={state / CODEX_STATE}',
                       f'AF_CODEX_STATUS_FILE={state / f"codex-hooks-{mark}.status.jsonl"}',
                       str(python), '-I', '-B', str(root / k.CODEX_CATCHER)])


def codex_python(command): return shlex.split(command)[3]


def codex_by_kit(root, home, command):
    """Whether this is a command that this kit writes for this home, with any interpreter."""
    try: return command == codex_command(root, home, codex_python(command))
    except (ValueError, IndexError): return False


def codex_handler(command):
    return {'type': 'command', 'command': command, 'timeout': CODEX_TIMEOUT, 'statusMessage': CODEX_LABEL}


def codex_record(root):
    """codex-capture.json, or None when Codex capture is off."""
    path = root / k.STATE / CODEX_STATE
    try:
        doc = private_json(path)
        if doc is None and not os.path.lexists(path): return None
        if set(doc) != {'schema', 'routing', 'hook', 'projects'} or doc['schema'] != 1 or doc['routing'] != 'git-root':
            raise Blocked('unsupported format')
        hook = doc['hook']
        if set(hook) != {'path', 'home', 'commands', 'created'} or type(hook['created']) is not bool: raise Blocked('invalid hook')
        home = k.absolute(hook['home'])
        if hook['path'] != str(home / HOOK_FILES['codex']) or set(hook['commands']) != set(CODEX_EVENTS): raise Blocked('invalid hook')
        for command in hook['commands'].values():
            if not codex_by_kit(root, home, command): raise Blocked('invalid hook')
        for row in doc['projects']:
            if (set(row) != {'root', 'project', 'source_instance', 'credential_file'}
                    or not all(isinstance(v, str) for v in row.values())): raise Blocked('invalid row')
        return doc
    except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise Blocked(f'the record of Codex capture ({path}) cannot be used: ' + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
                      + f'. Correct it, or move it away and delete the two hooks labelled "{CODEX_LABEL}" from the Codex hooks file by hand'
                      ) from None


def codex_row(doc, e):
    """The mapping row of a listed project whose capture credential the kit manages, else None."""
    rec = e.get('archive')
    if rec is None or 'capture' not in rec['principals']: return None
    source = 'codex-' + e['name']
    if source == doc['routes'][e['id']]['source_instance']: source += '-hook'  # a Claude route may have any name
    return {'root': e['root'], 'project': e['id'], 'source_instance': source, 'credential_file': rec['files']['capture_credential']}


def codex_rows(doc, ids):
    rows = [codex_row(doc, e) for e in doc['projects'] if e['id'] in ids]
    return [row for row in rows if row is not None]


def codex_ids(record): return {row['project'] for row in record['projects']} if record else set()


def check_codex(root, doc):
    """The record, once its rows are proven to be what the list generates. Only rows of projects that an older kit
    removed may be left over; the next write drops them."""
    record = codex_record(root)
    if record is None: return None
    known = codex_rows(doc or empty(), codex_ids(record))
    ids = {row['project'] for row in known}
    if [row for row in record['projects'] if row['project'] in ids] != known:
        raise Blocked(f'{CODEX_STATE} differs from the project list; it was edited outside the kit, or an older kit changed the list. '
                      f'Turn Codex capture off with {CODEX_ALL_OFF}, then turn it on again for each project')
    return record


def codex_hooks_doc(path):
    """(bytes, document) of the Codex hooks file. A blank file and an empty or null "hooks" hold no hook and may be written."""
    raw = k.regular(path) if exists(path) else None  # a folder that may not be searched is not an absent file
    doc = hook_doc(None) if raw is None or not raw.strip() else strict(raw)
    if isinstance(doc, dict) and doc.get('hooks') in (None, []): doc = {**doc, 'hooks': {}}
    return raw, hook_doc(k.encode(doc))


def codex_place(hooks, event, command, path):
    """The number of our group under this event, or None when it is absent."""
    found = [(i, g) for name, i, g in hook_places(hooks, command) if name == event]
    if not found: return None
    if len(found) != 1 or found[0][1] != {'hooks': [codex_handler(command)]}:
        raise Blocked(f'the {event} hook labelled "{CODEX_LABEL}" in {path} was changed: delete that hook by hand, then repeat')
    return found[0][0]


def codex_register(root, record, home):
    """(hook record, new bytes of the hooks file). Our group keeps its place; a new one is appended after every other."""
    if record and record['hook']['home'] != str(home):
        raise Blocked(f'Codex capture is registered in another home: turn it off with {CODEX_ALL_OFF} first')
    path = home / HOOK_FILES['codex']
    raw, doc = codex_hooks_doc(path)
    wanted = codex_wanted(root, record, home)
    for event in CODEX_EVENTS:
        place = codex_place(doc['hooks'], event, record['hook']['commands'][event], path) if record else None
        group = {'hooks': [codex_handler(wanted)]}
        if place is None: doc['hooks'].setdefault(event, []).append(group)
        else: doc['hooks'][event][place] = group
    hook = {'path': str(path), 'home': str(home), 'commands': {event: wanted for event in CODEX_EVENTS},
            'created': record['hook']['created'] if record and raw is not None else raw is None}
    return hook, raw if raw is not None and raw.strip() and strict(raw) == doc else k.encode(doc)


def codex_unregister(record):
    """New bytes of the hooks file without our pair; None deletes a file that held nothing else and was the kit's own."""
    path = Path(record['hook']['path'])
    raw, doc = codex_hooks_doc(path)
    if raw is None: return None
    changed = False
    for event in CODEX_EVENTS:
        place = codex_place(doc['hooks'], event, record['hook']['commands'][event], path)
        if place is not None:
            drop_group(doc['hooks'], event, place, keep_places=True); changed = True
    if not changed: return raw
    if not os.access(path.parent, os.W_OK): raise Blocked(f'the folder {path.parent} is not writable')
    return None if record['hook']['created'] and doc == {'hooks': {}} else k.encode(doc)


def codex_wanted(root, record, home):
    """The command as it must be now. Without a pin the recorded interpreter stays while it exists."""
    used = codex_python(record['hook']['commands']['Stop']) if record else None
    return codex_command(root, home, k.approved_interpreter(root, default=used if used and Path(used).exists() else sys.executable))


def codex_change(root, doc, record, ids, home=None):
    """(paths, steps, report) that make Codex capture serve exactly these project ids. `home` also writes the hook pair there.

    Without a row the pair and the state file go. When the hooks file cannot be edited, capture still ends: the
    state file stays without rows, so the guard in kit.py and a repeat of the command still know about the hooks."""
    state = root / k.STATE / CODEX_STATE
    rows, writes, left = codex_rows(doc, ids), [], None
    if home is not None:
        hook, data = codex_register(root, record, home)
        writes.append(('codex-hooks', Path(hook['path']), data))
    elif rows or record is None:
        hook = record['hook'] if record else None
    else:
        hook = None
        try:
            writes.append(('codex-hooks', Path(record['hook']['path']), codex_unregister(record)))
        except (ValueError, OSError) as exc:
            hook, left = record['hook'], str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    data = None if hook is None else k.encode({'schema': 1, 'routing': 'git-root', 'hook': hook, 'projects': rows})
    writes.append(('codex-mapping', state, data))
    if home is not None: writes.reverse()  # hooks never run before their mapping exists
    writes = [w for w in writes if k.regular(w[1]) != w[2]]
    steps = [(name, lambda path=path, data=data: guarded(path, data)) for name, path, data in writes]
    if any(name == 'codex-hooks' for name, _, _ in writes): steps.append(('codex-status', lambda: codex_forget_runs(root)))
    report = {'projects': [e['name'] for e in doc['projects'] if e['id'] in {row['project'] for row in rows}]}
    if left:
        report['hooks_left'] = (f'the two hooks labelled "{CODEX_LABEL}" could not be removed from {record["hook"]["path"]} ({left}). They '
                                f'capture nothing now; correct that file, then run {CODEX_ALL_OFF}')
    return [path for _, path, _ in writes], steps, report


def codex_forget_runs(root):
    """A new, moved or removed hook has not run yet. Losing these lines by a restore only asks for the review again."""
    for path in (root / k.STATE).glob('codex-hooks-*.status.jsonl'): path.unlink()


def codex_ran(record):
    """The events whose hook with the recorded command has run, from the end of its status file."""
    name = shlex.split(record['hook']['commands']['Stop'])[2].split('=', 1)[1]
    try:
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid(): return set()
            stream.seek(max(0, info.st_size - CODEX_TAIL))
            lines = stream.read(CODEX_TAIL).splitlines()
    except OSError:
        return set()
    seen = set()
    for line in lines:
        try: seen.add(json.loads(line)['event'])
        except (ValueError, KeyError, TypeError): pass
    return seen & set(CODEX_EVENTS)


def codex_foreign(record, home):
    """User-level Codex capture hooks that the kit did not register."""
    own = set(record['hook']['commands'].values()) if record else set()
    return [c for c in hook_commands(Path(home) / HOOK_FILES['codex'], *CODEX_HOOKS) if c not in own]


def codex_health(root, doc):
    """None when Codex capture is off, else what `list`, `update` and the setup table say about it (read-only)."""
    record = codex_record(root)
    if record is None: return None
    hook, rows = record['hook'], codex_rows(doc or empty(), codex_ids(record))
    out = {'projects': [e['name'] for e in (doc or empty())['projects'] if e['id'] in {r['project'] for r in rows}],
           'stale': len(record['projects']) - len(rows), 'not_run': [e for e in CODEX_EVENTS if e not in codex_ran(record)],
           'problem': None, 'fix': None}
    enable = f"kit.py project codex --project {shlex.quote(rows[0]['root'])} --enable" if rows else CODEX_ALL_OFF.strip('`')
    try:
        check_codex(root, doc)
        if not rows: raise Blocked('no project is captured, but the hooks are still registered')
        _, now = codex_hooks_doc(Path(hook['path']))
        for event in CODEX_EVENTS:
            if codex_place(now['hooks'], event, hook['commands'][event], hook['path']) is None:
                raise Blocked(f'the {event} hook is missing from {hook["path"]}')
        if hook['commands']['Stop'] != codex_wanted(root, record, hook['home']):
            raise Blocked('the hooks run another Python than the pinned one; writing them again asks for the review in Codex again')
        if codex_foreign(record, hook['home']):
            enable = 'remove one of the two'
            raise Blocked(f'{hook["path"]} also holds a Codex capture hook that this kit did not register: every turn is captured twice')
    except (ValueError, OSError) as exc:
        out.update(problem=str(exc) if isinstance(exc, ValueError) else type(exc).__name__, fix=enable)
    return out


def list_write(root, doc):
    """(paths, steps, report or None) that every command writing the project list ends with: what Codex capture takes from
    the list follows it in the same guarded write, and the list itself is written last."""
    data, path = encode(doc), root / k.STATE / LIST
    record = check_codex(root, load(root))
    paths, steps, report = codex_change(root, doc, record, codex_ids(record)) if record else ([], [], None)
    if not paths and 'hooks_left' not in (report or {}): report = None
    return paths + [path], steps + [('list', lambda: guarded(path, data))], report


def codex(root, args):
    """Turn Codex capture on or off for listed projects. A plan first; --apply needs its plan_id. A stop anywhere is
    restored by the next command, so the same one finishes it."""
    if args.all and args.enable: raise Blocked('--all goes with --disable')
    if args.home is not None and args.disable: raise Blocked('--home goes with --enable')
    busy(root)
    ctx, before = capture_context(root), load(root)
    entry = find(before or empty(), root=k.absolute(args.project)) if args.project else None
    if entry is None and not args.all: raise Blocked('project is not in the list; pass its listed root')
    if args.enable:
        checkout_root(entry['root'])
        if codex_row(before, entry) is None:
            raise Blocked('Codex capture uses the capture credential that the kit manages, and this project has none: turn its Claude '
                          'capture on first with `kit.py project capture --enable`')
        home = reminder_home(root, args.home)
        if home is None: raise Blocked('no kit registration names the home: pass --home')
        if not k.routes_by_git(k.regular(root / k.CODEX_CATCHER)):
            raise Blocked('the codex-capture component of this release is not installed: update the kit with it first')
        cfg = A.load_config(root, private_json)
        if cfg is None: raise Blocked('this project has kit-managed archive access but the archive configuration is absent')
        server = A.Server(cfg); server.health()
        problems = A.probe(server, entry['id'], entry['archive'])
        if problems: raise Blocked('; '.join(problems) + ' — no grant is re-issued automatically; remove and install again')

    def planned():
        """Everything read again: also under the lock."""
        if args.enable:
            check_mapping(root, ctx, before)
            record = check_codex(root, before)
            files = sorted({str(path) for path, _ in project_hooks(entry['root'], *CODEX_HOOKS)})
            if codex_foreign(record, home): files.append(str(home / HOOK_FILES['codex']))
            if files:
                raise Blocked('a Codex capture hook that this kit did not register is in ' + ' and '.join(files) + ': with the hooks of the '
                              'kit every turn would be captured twice. Remove it, then repeat this command')
            change = codex_change(root, before, record, codex_ids(record) | {entry['id']}, home)
        elif args.all:  # also the way out of a file that differs from the list
            record = codex_record(root)
            change = codex_change(root, before or empty(), record, set())
        else:
            record = check_codex(root, before)
            change = codex_change(root, before, record, codex_ids(record) - {entry['id']})
        paths, steps, report = change
        return change, k.digest(k.encode({'command': 'codex', 'enable': args.enable, 'project': entry and entry['id'], 'report': report,
                                          'steps': [name for name, _ in steps], 'files': {str(p): k.signature(p) for p in paths}}))

    (paths, steps, report), plan_id = planned()
    out = {'status': 'PLANNED (dry-run; pass --apply --plan-id to write)' if paths else 'NOOP', 'plan_id': plan_id, 'codex_capture': report,
           'files': {str(p): name for p, (name, _) in zip(paths, steps)}}
    if args.enable: out.update(codex_trust=CODEX_TRUST, **({} if (root / k.STATE / A.WORKERS).exists() else {'supervise': CODEX_SUPERVISE}))
    if not paths and 'hooks_left' in report: raise Blocked(report['hooks_left'])
    if not paths or not args.apply: return out
    if args.plan_id != plan_id: raise Blocked('stale or missing plan: run without --apply and pass its plan_id as --plan-id')
    with operation(root, ctx) as restored:
        if load(root) != before: raise Blocked('project list changed while planning')
        (paths, steps, _), now = planned()
        if now != plan_id: raise Blocked('the files of Codex capture changed while planning')
        if args.enable: server.consent(entry['id'], (A.CODEX_PROVIDER,))  # an enrolment before 2026-11-27 lacks it
        op = commit(root, 'codex', paths, steps)
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


# --- the one capture worker (T52 S6): its file and workers.json here, the supervisor calls in project_archive.py ----

def worker_link(path):
    """The CONFLICT of a file that the kit would reach through a symbolic link, or None."""
    link = next((p for p in (path, *path.parents) if p.is_symlink()), None)
    return link and ('CONFLICT', f'{link} is a symbolic link, and the kit does not write {path.name} through one',
                     'put a real file or folder with its content there, then repeat, or supervise `capture_worker.py --kit <kit>` yourself')


def worker_place(root):
    path = Path(root) / k.STATE / A.WORKERS
    link = worker_link(path)
    if link: raise Blocked(f'{link[1]}: {link[2]}')
    return path


def worker_record(root):
    path = worker_place(root)
    record = private_json(path)
    if record is None and not os.path.lexists(path): return None
    return A.check_worker(record)


def worker_raw(path):
    """Its bytes, or None: absent, or behind a symbolic link, which worker_state reports."""
    return None if worker_link(path) or not exists(path) else k.regular(path)  # a folder that may not be searched is not an absent file


def worker_wanted(root, kind, record):
    """(python, bytes of the file) as they must be now. Without a pin the recorded interpreter stays while it exists."""
    used = record['python'] if record else None
    python = k.approved_interpreter(root, default=used if used and Path(used).exists() else sys.executable)
    A.trust.trusted_interpreter(python)
    return python, A.worker_bytes(kind, root, python)


def worker_state(root, home, record, raw, removing=False):
    """(state of the setup table, reason, what to do) of the one worker for this home; `raw` is its file. Read-only.
    `removing`: a pin that is refused now does not matter."""
    kind = record['kind'] if record else A.worker_kind()
    path = A.worker_file(kind, home)
    if record and Path(record['file']) != path:
        return 'CONFLICT', f"the worker is installed for another home: {record['file']}", 'remove it first with `kit.py project worker --remove --apply`'
    link = worker_link(path)
    if link: return link
    if raw is not None and (record is None or k.digest(raw) != record['sha256']):
        return ('CONFLICT', f'{path} ' + ('was changed since the kit wrote it' if record else 'exists, and this kit did not write it'),
                f'move that file away, then repeat {WORKER_INSTALL}')
    problem = A.supervisor_problem(kind, home)
    if problem: return problem
    if record is None:
        if A.worker_up(kind):
            return ('CONFLICT', f'{A.UNIT if kind == "systemd" else A.WORKER_LABEL} runs already, and this kit did not install it',
                    f'stop and remove it, then repeat {WORKER_INSTALL}')
        return 'MISSING', 'no worker sends the queued turns when no new turn comes', f'install it: {WORKER_INSTALL}'
    again = f'repeat {WORKER_INSTALL}'
    if raw is not None and not removing and raw != worker_wanted(root, kind, record)[1]:
        return 'OUTDATED', 'the worker runs another Python than the pinned one, or its file is of an older release', f'write it again: {WORKER_INSTALL}'
    if raw is None or not record['started']: return 'PARTIAL', 'its installation did not finish', again
    if not A.worker_up(kind): return 'STOPPED', 'installed, but it does not run', again
    if not A.worker_at_login(kind): return 'STOPPED', 'it runs, but does not start at login', again
    silent = A.worker_silent(root / k.STATE)
    if silent is None:
        return 'SILENT', 'the capture bridge file is missing from these tools', 'check again with tools that include the capture bridge'
    if silent:
        log = 'journalctl --user -u ai-factory-capture' if kind == 'systemd' else root / k.STATE / 'capture-worker.log'
        return ('SILENT', f'{kind} holds it, but it gave no sign of life for three minutes: it may end at every start',
                f'right after a login or a sleep of the computer look again in a minute; else read `{log}`, correct the cause and {again}')
    return 'PRESENT', 'the worker of this kit runs under ' + kind, 'none'


def worker_health(root):
    """What `list` and `kit.py update` say about an installed worker, or None. Read-only."""
    record = worker_record(root)
    if record is None: return None
    state, reason, fix = worker_state(root, A.worker_home(record), record, worker_raw(Path(record['file'])))
    return {'supervisor': record['kind'], 'state': state} | ({} if state == 'PRESENT' else {'problem': reason, 'fix': fix})


def worker(root, args):
    """Install or remove the one capture worker of this kit. Files and record change in one guarded write; the calls to the
    supervisor may be repeated, so after a stop anywhere the same command finishes."""
    busy(root)
    record_path = root / k.STATE / A.WORKERS
    record = worker_record(root)
    if args.remove and record is None: return {'status': 'NOOP', 'reason': 'this kit has no capture worker'}
    if args.remove: home = k.absolute(args.home) if args.home else A.worker_home(record)
    else: home = reminder_home(root, args.home) or (A.worker_home(record) if record else None)
    if home is None: raise Blocked('no kit registration names the home: pass --home')
    kind = record['kind'] if record else A.worker_kind()
    path = A.worker_file(kind, home)
    raw = worker_raw(path)
    state, reason, fix = worker_state(root, home, record, raw, args.remove)
    out = {'status': 'PLANNED (dry-run; pass --apply to write)', 'supervisor': kind, 'file': str(path), 'state': state}
    if kind == 'systemd' and not A.lingering():
        out['lingering'] = 'off: the worker stops when your last session ends; `loginctl enable-linger` keeps it running'
    if args.remove:
        # Without a running systemd nothing runs, so the files may go; a manager that cannot be asked may still run it.
        if state == 'CONFLICT' or state == 'WAITING_OWNER' and os.path.isdir(A.BOOTED): raise Blocked(f'{reason}: {fix}')
        out.pop('lingering', None)
    elif state in ('CONFLICT', 'WAITING_OWNER'): raise Blocked(f'{reason}: {fix}')
    elif not (root / A.WORKER).is_file() or not (root / A.BRIDGE).is_file():
        raise Blocked('the capture-bridge component is missing or incomplete: update the kit with it first')
    elif state == 'PRESENT': return {**out, 'status': 'NOOP'}
    else:
        python, data = worker_wanted(root, kind, record)
        new = {'schema': 1, 'kind': kind, 'file': str(path), 'sha256': k.digest(data), 'python': python, 'started': False}
    if not args.apply: return out

    def write(data, new):
        return commit(root, 'worker', [path, record_path], [('worker-file', lambda: guarded(path, data)),
                                                            ('worker-record', lambda: guarded(record_path, new and k.encode(new)))])
    with operation(root, None) as restored:
        if worker_record(root) != record or worker_raw(path) != raw: raise Blocked('the capture worker changed while planning')
        if args.remove:
            failed = A.worker_stop(kind, path)
            if failed: raise Blocked(f'{failed} failed, so nothing was deleted: repeat this command')
            (root / k.STATE / (A.WORKER_SIGN + '.worker')).unlink(missing_ok=True)  # else it would pass as another worker for three minutes
            op = write(None, None)
            if kind == 'systemd' and os.path.isdir(A.BOOTED): A.systemctl('daemon-reload')  # only forgets a unit that is stopped and gone
        else:
            op = write(data, new)
            failed = A.worker_start(kind, path)
            if failed: raise Blocked(f'{failed} failed; the files are written: repeat this command to finish')
            guarded(record_path, k.encode({**new, 'started': True}))
    return {**out, 'status': 'APPLIED', 'state': 'removed' if args.remove else 'PRESENT', 'op': op} | ({'restored_first': restored} if restored else {})


def command_token(raw, old, wanted, expected):
    """Replace the single JSON string token for the owned command, retaining literal bytes."""
    tokens = [m for m in re.finditer(rb'"(?:[^"\\]|\\.)*"', raw) if json.loads(m.group()) == old]
    if len(tokens) != 1:
        raise Blocked('ambiguous reminder command token')
    m = tokens[0]
    result = raw[:m.start()] + json.dumps(wanted, ensure_ascii=False).encode() + raw[m.end():]
    if hook_doc(result) != expected:
        raise Blocked('reminder token edit differs from the planned hook edit')
    return result


def reminder_interpreter(root, host, command):
    argv = shlex.split(command)
    if not argv or command != reminder_command(root, host, argv[0]):
        raise Blocked('invalid recorded reminder command')
    return A.trust.interpreter_signature(argv[0])


def repair_file(path, raw, after):
    if len(after) > k.MAX:
        raise Blocked('oversized reminder repair replacement: ' + path.name)
    before = k.signature(path)
    if before is None or before['sha256'] != k.digest(raw) or path.stat().st_uid != os.getuid():
        raise Blocked('reminder repair file changed or is not owned')
    return {'path': str(path), 'before': before,
            'after': {'sha256': k.digest(after), 'mode': before['mode']}}


def dashboard_python_plan(root, args, cfg):
    if not (root / REMINDER).is_file():
        raise Blocked('dashboard reminder is not installed')
    path = root / k.STATE / DB.CONFIG
    config = k.regular(path)
    if config is None or strict(config) != cfg or private_json(path) != cfg:
        raise Blocked('dashboard repair requires the unchanged saved configuration')
    rec_path = root / k.STATE / REMINDER_REG
    prior = private_json(rec_path)
    if not isinstance(prior, dict) or prior.get('schema') != 1 or set(prior) != {'schema', 'hooks'}:
        raise Blocked('dashboard reminder registration is missing or invalid')
    hooks = prior['hooks']
    if not isinstance(hooks, list) or len(hooks) != 2 or any(not isinstance(h, dict) for h in hooks) or {h.get('host') for h in hooks} != set(HOOK_FILES):
        raise Blocked('dashboard repair requires both recorded hosts')
    if any(set(h) != {'host', 'path', 'command', 'created', 'permissions'} or type(h['created']) is not bool
           or any(not isinstance(h[field], str) for field in ('path', 'command', 'permissions')) for h in hooks):
        raise Blocked('invalid reminder record')
    k.approved_interpreter(root, args.python)
    new_identity = A.trust.interpreter_signature(args.python)
    record = {'command': 'dashboard-python', 'files': [], 'interpreters': [], 'new_interpreter': new_identity}
    replacements = []
    homes = set()
    old_raw = k.regular(rec_path)
    if strict(old_raw) != prior:
        raise Blocked('reminder record changed during planning')
    changed_commands = {reminder_command(root, h['host'], args.python) for h in hooks
                        if h['command'] != reminder_command(root, h['host'], args.python)}
    for h in hooks:
        host = h['host']
        target = k.absolute(h['path'])
        home = target.parent.parent
        if target != home / HOOK_FILES[host]:
            raise Blocked('invalid recorded reminder path')
        homes.add(home)
        raw = k.regular(target)
        if raw is None or permissions_digest(raw) != h['permissions']:
            raise Blocked('recorded reminder host missing or permissions changed')
        old = h['command']
        record['interpreters'].append(reminder_interpreter(root, host, old))
        wanted = reminder_command(root, host, args.python)
        doc = hook_doc(raw)
        if any(handler.get('command') in changed_commands
                                 for groups in doc.get('hooks', {}).values()
                                 for group in groups for handler in group['hooks']):
            raise Blocked('new reminder command already present')
        changed = edit_reminder(doc, target.name, old, wanted)
        after = command_token(raw, old, wanted, doc) if changed else raw
        record['files'].append(repair_file(target, raw, after))
        replacements.append(after)
        h['command'] = wanted
    if len(homes) != 1 or (args.home is not None and k.absolute(args.home) not in homes):
        raise Blocked('ambiguous reminder home')
    record['home'] = str(reminder_home(root, str(next(iter(homes)))))
    after = k.encode(prior) if any(f['before'] != f['after'] for f in record['files']) else old_raw
    record['files'].append(repair_file(rec_path, old_raw, after))
    replacements.append(after)
    record['files'].append(repair_file(path, config, config))
    replacements.append(config)
    return record, replacements


def check_repair_states(record, allowed):
    for f in record['files']:
        path = k.absolute(f['path'])
        if k.signature(path) not in [f[state] for state in allowed] or path.stat().st_uid != os.getuid():
            raise Blocked('foreign edit in dashboard repair: ' + path.name)


def check_repair_interpreters(identities):
    for identity in identities:
        if A.trust.interpreter_signature(identity['path']) != identity:
            raise Blocked('dashboard interpreter identity changed')


def repair_receipt_backups(root, record):
    """Require the complete repair set, bound to the original registration."""
    state = root / k.STATE
    bdir = state / BACKUPS / record['op']
    home = k.absolute(record['home'])
    rec_path = str(state / REMINDER_REG)
    config_path = str(state / DB.CONFIG)
    expected = {str(home / path) for path in HOOK_FILES.values()} | {rec_path, config_path}
    files = record['files']
    if (not isinstance(files, list) or len(files) != len(expected)
            or any(not isinstance(f, dict) or not isinstance(f.get('path'), str) for f in files)
            or {f['path'] for f in files} != expected):
        raise Blocked('incomplete dashboard repair file set')
    backups = []
    for f in files:
        for side in ('before', 'after'):
            sig = f[side]
            if (not isinstance(sig, dict) or set(sig) != {'sha256', 'mode'}
                    or not isinstance(sig['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', sig['sha256'])
                    or type(sig['mode']) is not int or not 0 <= sig['mode'] <= 0o7777):
                raise Blocked('invalid dashboard repair file signature')
        if f['before']['mode'] != f['after']['mode']:
            raise Blocked('dashboard repair file mode must be unchanged')
        if f['path'] == config_path and f['before'] != f['after']:
            raise Blocked('dashboard repair configuration must be unchanged')
        raw = k.regular(bdir / f['before']['sha256'])
        if raw is None or k.digest(raw) != f['before']['sha256']:
            raise Blocked('corrupt dashboard repair backup')
        backups.append(raw)
    prior = strict(backups[next(i for i, f in enumerate(files) if f['path'] == rec_path)])
    hooks = prior['hooks']
    identities = record['interpreters']
    if (not isinstance(hooks, list) or len(hooks) != len(HOOK_FILES)
            or any(not isinstance(h, dict) for h in hooks)
            or {h['host'] for h in hooks} != set(HOOK_FILES)
            or not isinstance(identities, list) or len(identities) != len(hooks)):
        raise Blocked('incomplete dashboard repair interpreter evidence')
    for hook, identity in zip(hooks, identities):
        host = hook['host']
        argv = shlex.split(hook['command'])
        if (hook['path'] != str(home / HOOK_FILES[host]) or not argv
                or hook['command'] != reminder_command(root, host, argv[0])
                or not isinstance(identity, dict) or identity.get('path') != argv[0]):
            raise Blocked('dashboard repair interpreter evidence differs from original registration')
    return backups


def restore_dashboard_python(root, record):
    state = root / k.STATE
    bdir = state / BACKUPS / record['op']
    reminder_home(root, record['home'])
    backups = repair_receipt_backups(root, record)
    check_repair_states(record, ('before', 'after'))
    check_repair_interpreters(record['interpreters'])
    for f, raw in reversed(list(zip(record['files'], backups))):
        if k.signature(Path(f['path'])) != f['before']:
            k.guarded_write(Path(f['path']), f['after'], f['before'], raw)
    check_repair_states(record, ('before',))
    record['status'] = 'UNDONE'
    k.atomic(bdir / 'op.json', k.encode(record))
    (state / MARKER).unlink()


def dashboard_python(root, args, cfg):
    record, replacements = dashboard_python_plan(root, args, cfg)
    if all(f['before'] == f['after'] for f in record['files']):
        return {'status': 'NOOP'}
    reminder = {'codex_trust': 'Review and trust the changed Codex hook in Codex (/hooks); the kit never writes Codex trust'}
    if not args.apply:
        return {'status': 'PLANNED (dry-run; pass --apply to write)', 'reminder': reminder}
    with operation(root, None):
        k.approved_interpreter(root, args.python)
        reminder_home(root, record['home'])
        check_repair_states(record, ('before',))
        check_repair_interpreters(record['interpreters'] + [record['new_interpreter']])
        state = root / k.STATE
        op = uuid.uuid4().hex
        record['op'] = op
        record['status'] = 'PREPARED'
        bdir = state / BACKUPS / op
        (state / BACKUPS).mkdir(mode=0o700, exist_ok=True)
        bdir.mkdir(mode=0o700)
        for f in record['files']:
            raw = k.regular(Path(f['path']))
            if k.digest(raw) != f['before']['sha256']:
                raise Blocked('dashboard repair baseline changed')
            k.atomic(bdir / f['before']['sha256'], raw)
        k.atomic(bdir / 'op.json', k.encode(record))
        repair_receipt_backups(root, record)
        check_repair_states(record, ('before',))
        k.atomic(state / MARKER, k.encode({'op': op}))
        try:
            for f, raw in zip(record['files'], replacements):
                if f['before'] != f['after']:
                    checkpoint('before-reminder-record' if Path(f['path']).name == REMINDER_REG else 'before-reminder-hook')
                    k.guarded_write(Path(f['path']), f['before'], f['after'], raw)
            check_repair_states(record, ('after',))
            checkpoint('before-clear')
            record['status'] = 'APPLIED'
            k.atomic(bdir / 'op.json', k.encode(record))
        except Exception:
            restore(root)
            raise
        (state / MARKER).unlink()
    return {'status': 'APPLIED', 'op': op, 'reminder': reminder}


def dashboard_python_undo(root, args):
    """Restore the specified completed operation if its entire after state still matches exactly.

    A matching pending marker instead permits recovery from recorded before/after states.
    """
    op = args.python_undo
    if not re.fullmatch('[a-f0-9]{32}', op):
        raise Blocked('invalid dashboard repair operation id')
    state = root / k.STATE
    with k.lock(root) if args.apply else nullcontext():
        busy(root)
        marker = private_json(state / MARKER)
        record = private_json(state / BACKUPS / op / 'op.json')
        if not record or record.get('op') != op or record.get('command') != 'dashboard-python':
            raise Blocked('unknown dashboard repair operation')
        if marker is not None and marker != {'op': op}:
            raise Blocked('another project operation is pending')
        if marker is None and record.get('status') != 'APPLIED':
            raise Blocked('dashboard repair has no completed operation to undo')
        reminder_home(root, record['home'])
        repair_receipt_backups(root, record)
        check_repair_states(record, ('before', 'after') if marker else ('after',))
        check_repair_interpreters(record['interpreters'])
        if marker is None:
            for identity in record['interpreters']:
                k.approved_interpreter(root, identity['path'])
        if not args.apply:
            return {'status': 'PLANNED (dry-run; pass --apply to write)', 'op': op}
        if marker is None:
            k.atomic(state / MARKER, k.encode({'op': op}))
        restore_dashboard_python(root, record)
    return {'status': 'APPLIED', 'op': op}


def dashboard(root, args):
    """Write the dashboard publishing configuration (paths only) and register its publish reminder hook."""
    if args.python_undo is not None:
        if args.no_reminder:
            raise Blocked('--python-undo cannot be combined with --no-reminder')
        return dashboard_python_undo(root, args)
    path = root / k.STATE / DB.CONFIG
    before = k.regular(path)
    setup = any(v is not None for v in (args.binary, args.source, args.go, args.projects, args.feed))
    if args.remove or (args.no_reminder and not setup and args.python is None):
        if args.remove and (setup or args.home is not None):
            raise Blocked('--remove cannot be combined with dashboard setup options')
        if args.remove:
            cfg = DB.load_config(root, private_json)
            if not cfg or cfg['schema'] != 2:
                raise Blocked('--remove requires dashboard schema 2')
        args.no_reminder = True
        data = None if args.remove else before
        listed = []
    else:
        if not ((args.source or args.binary) and args.projects and args.feed):
            raise Blocked('dashboard setup requires --source or --binary, --projects and --feed')
        cfg = DB.build_config(args)
        if args.python is not None:
            if args.no_reminder:
                raise Blocked('--python cannot be combined with --no-reminder')
            return dashboard_python(root, args, cfg)
        listed = DB.validate_projects(cfg)
        data = k.encode(cfg)
    reminder, writes, record = reminder_plan(root, args)
    rec_path = root / k.STATE / REMINDER_REG
    unchanged = k.regular(path) == data and not writes and k.regular(rec_path) == record
    out = {'status': 'NOOP' if unchanged else 'PLANNED (dry-run; pass --apply to write)',
           'config': str(path), 'dashboard_projects': sorted(listed), 'reminder': reminder,
           'effect': 'agents publish statuses with `kit.py project status`; rerun `project install` to add the pointer to each project; '
                     'the Stop reminder asks once per new commit in a dashboard project to publish or say why not'}
    if args.remove:
        out['effect'] = 'remove the dashboard configuration and reminder; keep the feed and container'
    elif args.no_reminder and not setup:
        out['effect'] = 'remove the dashboard reminder'
    if out['status'] == 'NOOP' or not args.apply: return out
    steps = [('config', lambda: guarded(path, data))]
    for target, raw, mode in writes:
        steps.append(('reminder-hook', lambda target=target, raw=raw, mode=mode: guarded(target, raw, mode)))
    steps.append(('reminder-record', lambda: guarded(rec_path, record)))
    with operation(root, None) as restored:
        if k.regular(path) != before or reminder_plan(root, args) != (reminder, writes, record):
            raise Blocked('dashboard configuration or reminder changed before apply')
        check_reminder_record_interpreters(root, record)
        op = commit(root, 'dashboard', [path] + [w[0] for w in writes] + [rec_path], steps)
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


def status(root, args):
    """Publish one project's status through the dashboard's own publisher. Prints no record text."""
    cfg = DB.load_config(root, private_json)
    if cfg is None: raise Blocked('no dashboard configuration: run `kit.py project dashboard` first')
    rows = DB.projects(cfg)
    if args.project not in rows: raise Blocked(f'{args.project} is not in the dashboard projects config')
    raw = sys.stdin.buffer.read(DB.MAX_INPUT + 1)
    record = DB.status_record(raw, args.project, DB.head(Path(rows[args.project]), git), DB.utcnow())
    ok, message = DB.publish(cfg, record, args.apply)
    out = {'status': ('APPLIED' if args.apply else 'VALID (dry-run; pass --apply to publish)') if ok else 'BLOCKED',
           'project': args.project, 'revision': record['revision'][:12], 'publisher': message}
    if not ok: out['reason'] = 'the dashboard publisher refused the status: ' + message
    return out


def queue(root, args):
    """Publish one project's open-task list through the dashboard's own publisher. Prints no item text."""
    cfg = DB.load_config(root, private_json)
    if cfg is None: raise Blocked('no dashboard configuration: run `kit.py project dashboard` first')
    if args.project not in DB.projects(cfg): raise Blocked(f'{args.project} is not in the dashboard projects config')
    record = DB.queue_record(sys.stdin.buffer.read(DB.QUEUE_INPUT + 1), args.project, DB.utcnow())
    ok, message = DB.publish(cfg, record, args.apply, '-publish-queue')
    out = {'status': ('APPLIED' if args.apply else 'VALID (dry-run; pass --apply to publish)') if ok else 'BLOCKED',
           'project': args.project, 'items': len(record['items']), 'omitted': record['omitted'], 'publisher': message}
    if not ok: out['reason'] = 'the dashboard publisher refused the queue: ' + message
    return out


def recorded_endpoint(path):
    """The endpoint the capture hooks use now: 8780 without archive.json, None when that file is not usable."""
    try:
        doc = private_json(path)
        if doc is None: return A.ENDPOINT
        return doc['endpoint'] if A.ENDPOINT_FORM.fullmatch(doc['endpoint']) else None
    except (ValueError, KeyError, TypeError):
        return None


UNIDENTIFIED = 'another endpoint, or a route the kit does not know'


def capture_rows(root, *endpoints):
    """Undelivered rows by endpoint: [{endpoint, waiting, blocked}]. Queues are keyed by endpoint, so only a hook
    or worker using that endpoint sends them. Only `endpoints` can be told apart."""
    doc, ctx = load(root), capture_context(root)
    # Registration rows are the first enrollment: they still name the queue of a project removed since.
    routes = [(r['project'], r) for r in (ctx['rows'] if ctx else [])] + list((doc or empty())['routes'].items())
    dirs = [r['queue_dir'] for _, r in routes]
    # The Codex catcher keeps its queue beside the credential unless AF_CODEX_QUEUE_DIR says otherwise.
    dirs += [Path(r['credential_file']).parent / 'capture-queue' for _, r in routes]
    try: dirs.append(k.absolute(private_json(root / k.STATE / A.CONFIG)['capture_dir']) / 'capture-queue')
    except (ValueError, KeyError, TypeError): pass
    routes += [(row['project'], row) for row in codex_rows(doc or empty(), {e['id'] for e in (doc or empty())['projects']})]
    found = A.undelivered(dirs, A.queue_names(routes, [e for e in endpoints if e]))
    return [{'endpoint': e or UNIDENTIFIED, 'waiting': found[e][0], 'blocked': found[e][1]}
            for e in sorted(found, key=lambda e: (e is None, e or ''))]


def check_endpoint_change(root, path, endpoint, accepted):
    """None when the endpoint stays. Else the undelivered rows the change leaves behind; they must be exactly `accepted`."""
    now = recorded_endpoint(path)
    if now == endpoint: return None
    # Rows already keyed to the new endpoint are not left behind: the change is what gets them sent.
    rows = [r for r in capture_rows(root, now, endpoint, A.ENDPOINT) if r['endpoint'] != endpoint]
    count = sum(r['waiting'] + r['blocked'] for r in rows)
    if count == (accepted or 0): return rows
    if not count:
        raise Blocked(f'--leave-undelivered {accepted} does not match: no row would stay behind; rerun without it')
    listed = '; '.join(f"{r['waiting']} waiting and {r['blocked']} blocked for {r['endpoint']}" for r in rows)
    raise Blocked(
        (f'--leave-undelivered {accepted} does not match: ' if accepted else '')
        + f'{count} undelivered capture row(s) would stay behind: {listed}. '
        + (f'The endpoint in use is {now}; rows for it can be delivered first (`capture_bridge.py --flush`, `--retry-blocked` '
           'for blocked rows; the same for codex_capture_catcher.py). ' if now else
           'The recorded endpoint is unreadable: if you know it, first correct "endpoint" in archive.json. ')
        + f'To change the endpoint anyway, add --leave-undelivered {count}: every row stays on disk and can be sent only '
          'while its own endpoint is the recorded one')


def archive(root, args):
    """Write the archive configuration: paths only, never a secret."""
    cfg = A.build_config(root, args)
    path = root / k.STATE / A.CONFIG
    data = k.encode(cfg)
    out = {'status': 'NOOP' if k.regular(path) == data else 'PLANNED (dry-run; pass --apply to write)',
           'config': str(path), 'worker': cfg['worker']['kind'],
           'effect': 'later `project install` runs issue archive grants with the operator secret file named here'}
    if cfg['worker']['kind'] == 'none':
        out['supervise'] = f'no worker per project will be installed: install the one worker of this kit with {WORKER_INSTALL}'
    def left_behind(): return check_endpoint_change(root, path, cfg['endpoint'], args.leave_undelivered)
    left = left_behind()
    if left: out['left_undelivered'] = left
    if left is not None:
        out['endpoint_change'] = ('capture hooks use the new endpoint at once; for each project with archive access rerun '
                                  '`project install`, and restart its capture worker')
    if out['status'] == 'NOOP' or not args.apply: return out
    with operation(root, None) as restored:
        left = left_behind()  # again under the lock, after any restore
        if left: out['left_undelivered'] = left
        if cfg['worker']['kind'] == 'launchd':
            k.approved_interpreter(root, cfg['worker']['python'])
        op = commit(root, 'archive', [path], [('config', lambda: guarded(path, data))])
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


def local_hook_ids(root_path):
    """Capture project ids from a project's own Claude Stop hooks (the managed bridge wrapper)."""
    path = root_path / '.claude/settings.local.json'
    raw = k.regular(path)
    if raw is None or not raw.strip(): return []
    d = strict(raw)
    found = []
    for group in (d.get('hooks') or {}).get('Stop', []):
        for h in group.get('hooks', []):
            cmd = h.get('command')
            if not isinstance(cmd, str) or WRAPPER not in cmd: continue
            env = dict(t.split('=', 1) for t in shlex.split(cmd) if '=' in t and not t.startswith('/'))
            if 'AF_CAPTURE_PROJECT' in env: found.append(canonical_uuid(env['AF_CAPTURE_PROJECT']))
    return found


def migrate(root, args):
    busy(root)
    if load(root) is not None:
        return {'status': 'NOOP', 'reason': 'project list already exists'}
    ctx = capture_context(root)
    conn = connection()
    doc = empty(); inventory = []; conflicts = []
    by_root = {}

    def add(path, source):
        key = str(Path(path).resolve())
        if key != str(path): conflicts.append(f'{source}: root {path} is not canonical')
        if not Path(key).is_dir(): conflicts.append(f'{source}: root {path} does not exist')
        if key not in by_root:
            by_root[key] = {'id': None, 'name': Path(key).name, 'root': key, 'group': None,
                            'capabilities': {'capture': {'enabled': False, 'channel': None}}}
            doc['projects'].append(by_root[key])
        return by_root[key]

    def bind(e, ident, channel, source):
        if e['id'] not in (None, ident): conflicts.append(f"{source}: root {e['root']} has two ids")
        other = find(doc, ident=ident)
        if other is not None and other is not e: conflicts.append(f'{source}: id {ident} is used by two roots')
        if e['capabilities']['capture']['channel'] not in (None, channel):
            conflicts.append(f"{source}: {e['root']} is captured by two channels")
        e['id'] = ident; e['capabilities']['capture'] = {'enabled': True, 'channel': channel}

    for row in (ctx['rows'] if ctx else []):
        e = add(row['root'], 'capture registration')
        bind(e, canonical_uuid(row['project']), 'global', 'capture registration')
        doc['routes'][row['project']] = {key: row[key] for key in ROUTE_KEYS}
        inventory.append({'source': 'capture registration', 'root': row['root'], 'entry': row['project']})
    for hint in args.include_root:
        add(str(k.absolute(hint)), 'include-root')
    for e in list(doc['projects']):
        p = Path(e['root'])
        if not p.is_dir(): continue
        for ident in local_hook_ids(p):
            bind(e, ident, 'project-local', 'project-local hook')
            inventory.append({'source': 'project-local hook', 'root': e['root'], 'entry': ident})
        agents = k.regular(p / 'AGENTS.local.md')
        if agents is not None and conn.BEGIN in agents.decode('utf-8'):
            inventory.append({'source': 'managed block', 'root': e['root']})
    ins = private_json(root / k.STATE / INSTRUCTION_REG)
    for target in ((ins or {}).get('spec') or {}).get('targets', []):
        if target.get('project'):
            e = by_root.get(str(Path(target['project']).resolve()))
            if e is None:
                conflicts.append(f"instruction registration: {target['project']} is not a listed root; pass --include-root")
                continue
            e['history'] = ['retired-recipe']
            inventory.append({'source': 'instruction registration (retired recipe, untouched)', 'root': e['root']})
    for e in doc['projects']:
        if e['id'] is None: e['id'] = str(uuid.uuid4())
    names = [e['name'] for e in doc['projects']]
    conflicts += [f'name {n} is used by two roots' for n in sorted({n for n in names if names.count(n) > 1})]
    if conflicts:
        return {'status': 'BLOCKED', 'conflicts': conflicts, 'inventory': inventory}
    validate(doc)
    if ctx:
        now = k.regular(ctx['mapping'])
        if now is None or now != mapping_bytes(doc):
            return {'status': 'BLOCKED', 'conflicts': ['the list would not regenerate the current capture mapping byte-for-byte'],
                    'inventory': inventory}
    out = {'status': 'PLANNED (dry-run; pass --apply to write)', 'projects': [public_entry(e) for e in doc['projects']],
           'inventory': inventory, 'writes': [str(root / k.STATE / LIST)],
           'not_inventoried': ['dashboard config (P7)'],
           'rollback': 'delete projects.json; no other file is changed'}
    if not args.apply: return out
    with operation(root, ctx) as restored:
        if load(root) is not None: raise Blocked('project list appeared while planning')
        paths, writes, _ = list_write(root, doc)
        op = commit(root, 'migrate', paths, writes)
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


def group(root, args):
    """Put a listed project in a group, or take it out (S3/A3). Writes only the project list.

    Membership is the `group` field of each member's entry, so it is mutual and transitive by construction.
    Archive search does not apply groups yet (spec: out of scope).
    """
    if args.group is not None and not NAME.fullmatch(args.group): raise Blocked('invalid --group')
    ctx = capture_context(root)
    before = load(root)
    if before is None: raise Blocked('no project list; install a project first')
    doc = json.loads(json.dumps(before))
    entry = find(doc, root=str(k.absolute(args.project)))
    if entry is None: raise Blocked('project is not in the list; pass its listed root')
    entry['group'] = None if args.ungroup else args.group
    validate(doc)
    members = sorted(e['name'] for e in doc['projects'] if entry['group'] is not None and e['group'] == entry['group'])
    unchanged = encode(doc) == encode(before)
    out = {'status': 'NOOP' if unchanged else 'PLANNED (dry-run; pass --apply to write)',
           'project': public_entry(entry), 'group_members': members, 'writes': [] if unchanged else ['project list']}
    if unchanged or not args.apply: return out
    with operation(root, ctx) as restored:
        if load(root) != before: raise Blocked('project list changed while planning')
        paths, writes, _ = list_write(root, doc)
        op = commit(root, 'group', paths, writes)
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


def move_root(root, args):
    """Point a listed project at its moved checkout (S5/A5). The kit never moves files.

    Every capability follows the new root in one guarded write (list, generated capture mapping and
    dashboard projects, managed block), or nothing is written and every blocker is named.
    """
    busy(root)
    ctx = capture_context(root)
    before = load(root)
    if before is None: raise Blocked('no project list; install a project first')
    check_mapping(root, ctx, before); check_codex(root, before)
    check_dashboard(root, before)
    doc = json.loads(json.dumps(before))
    old = str(k.absolute(args.project))
    entry = find(doc, root=old)
    if entry is None: raise Blocked('project is not in the list; pass its listed root')
    new = checkout_root(args.to)
    if str(new) == old: return {'status': 'NOOP', 'project': public_entry(entry), 'from': old, 'to': old}
    if find(doc, root=new) is not None: raise Blocked('the new root is already listed')
    blockers = []
    if Path(old).exists(): blockers.append('the old root still exists: move the checkout first')
    ins = private_json(root / k.STATE / INSTRUCTION_REG)
    if any(t.get('project') and str(Path(t['project']).resolve()) == old for t in ((ins or {}).get('spec') or {}).get('targets', [])):
        blockers.append('the instruction registration names the old root; change it with an instruction update first')
    dash_cfg = DB.load_config(root, private_json)
    generated = dash_cfg is None or dash_cfg['projects'] == str(dashboard_path(root))
    if not generated and DB.dashboard_id(dash_cfg, Path(old)):
        blockers.append('the hand-kept dashboard projects config names the old root: run `project dashboard-import` first')
    if blockers: raise Blocked('cannot move the root: ' + '; '.join(blockers))
    entry['root'] = str(new)
    validate(doc)
    rec = entry.get('archive')
    contract = rec['files']['search_contract'] if rec else None
    dash_id = entry['capabilities'].get('dashboard', {}).get('id') if generated else None
    report = connect(root, new, False, contract, dash_id, obsidian=obsidian_args(entry))
    new_dash = dashboard_bytes(doc)
    follows = ['project list'] + (['Codex capture mapping'] if entry['id'] in codex_ids(codex_record(root)) else []) \
        + (['capture mapping'] if ctx and entry['capabilities']['capture']['channel'] == 'global' else []) \
        + (['dashboard projects'] if 'dashboard' in entry['capabilities'] else [])
    out = {'status': 'PLANNED (dry-run; pass --apply to write)', 'project': public_entry(entry), 'from': old, 'to': str(new),
           'follows': follows, 'connection': report['actions']}
    if k.regular(dashboard_path(root)) != new_dash:
        out['dashboard'] = {'restart': dashboard_restart(root)}
    if not args.apply: return out
    if k.regular(dashboard_path(root)) != new_dash: dashboard_validated(root, new_dash)
    files = [new / n for n in ('AGENTS.local.md', 'CLAUDE.local.md', '.gitignore')]
    paths = files + created_work(new, report) + ([ctx['mapping']] if ctx else []) + [dashboard_path(root)]
    with operation(root, ctx) as restored:
        if load(root) != before: raise Blocked('project list changed while planning')
        check_mapping(root, ctx, before)
        check_dashboard(root, before)
        steps = [('connect', lambda: connect(root, new, True, contract, dash_id, obsidian=obsidian_args(entry)))]
        if ctx: steps.append(('mapping', lambda: guarded(ctx['mapping'], mapping_bytes(doc))))
        steps.append(('dashboard', lambda: guarded(dashboard_path(root), new_dash)))
        last, writes, _ = list_write(root, doc)
        op = commit(root, 'move-root', paths + last, steps + writes)
    return {**out, 'status': 'APPLIED', 'op': op} | ({'restored_first': restored} if restored else {})


def check_projects(root, *, report_unavailable=False):
    """After a kit update: the install plan of every listed project, read-only (S6/A6).

    Returns None without a project list. Last rows appear when Codex capture or the capture worker need attention. Each row is OK, NEEDS_REPAIR (what install would change, and the
    standard command that repairs it) or PROBLEM (why the plan stopped). Nothing is written or repaired.
    """
    doc = load(root)
    if doc is None: return None
    kit = shlex.quote(str(root))
    rows = []
    for e in doc['projects']:
        row = {'project': e['name'], 'root': e['root']}
        fix = f"kit.py project install --root {kit} --project {shlex.quote(e['root'])} --apply"
        if not Path(e['root']).is_dir():
            rows.append({**row, 'status': 'PROBLEM', 'problem': 'the project root does not exist',
                         'fix': f"restore the checkout at that root, or: kit.py project remove --root {kit} --id {e['id']} --apply"})
            continue
        try:
            out = install(root, parser().parse_args(['install', '--root', str(root), '--project', e['root']]))
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            if report_unavailable and isinstance(exc, A.ArchiveUnavailable):
                if isinstance(exc, A.GrantUnavailable):
                    rows.append({**row, 'status': 'WAITING', 'problem': 'not compared: ' + str(exc), 'fix': A.RETRY_GRANTS})
                    continue
                rows.append({**row, 'status': 'WAITING', 'problem': 'not compared: the archive does not answer',
                             'fix': 'restore the archive and run check again'})
                continue
            rows.append({**row, 'status': 'PROBLEM', 'problem': str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
                         'fix': 'resolve the problem, then: ' + fix})
            continue
        if out['status'] == 'NOOP':
            rows.append({**row, 'status': 'OK'})
        else:
            changes = [a for a in out['connection'] if a['action'] not in ('noop', 'present')]
            changes.extend(out.get('archive_changes', []))
            if not changes:
                changes.append({'action': 'update project registration or dashboard list'})
            rows.append({**row, 'status': 'NEEDS_REPAIR', 'changes': changes, 'fix': fix})
    try:
        codex = codex_health(root, doc)
    except (ValueError, OSError) as exc:
        codex = {'problem': str(exc) if isinstance(exc, ValueError) else type(exc).__name__, 'fix': 'see the problem', 'stale': 0}
    if codex and (codex['problem'] or codex['stale']):
        rows.append({'capture': 'Codex', 'status': 'PROBLEM' if codex['problem'] else 'NEEDS_REPAIR',
                     'problem': codex['problem'] or f"{codex['stale']} mapping rows of projects that are not in the list any more",
                     'fix': codex['fix'] or 'the next write of the project list drops them'})
    try:
        found = worker_health(root)
    except (ValueError, OSError) as exc:
        found = {'state': 'CONFLICT', 'problem': str(exc) if isinstance(exc, ValueError) else type(exc).__name__, 'fix': 'see the problem'}
    if found and 'problem' in found:
        rows.append({'capture': 'worker', 'status': 'PROBLEM' if found['state'] in ('CONFLICT', 'WAITING_OWNER', 'SILENT') else 'NEEDS_REPAIR',
                     'problem': found['problem'], 'fix': found['fix']})
    return rows


def parser():
    ap = argparse.ArgumentParser(prog='kit.py project', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='command', required=True)
    for name in ('list', 'install', 'remove', 'group', 'move-root', 'migrate', 'archive', 'capture', 'codex', 'worker', 'dashboard', 'status', 'queue', 'dashboard-import'):
        p = sub.add_parser(name); p.add_argument('--root', required=True, help='installed kit root')
        if name != 'list': p.add_argument('--apply', action='store_true', help='write (default: dry-run plan)')
        if name == 'install':
            p.add_argument('--project', required=True, help='main checkout root of the project')
            p.add_argument('--name'); p.add_argument('--id', help='existing archive project UUID')
            c = p.add_mutually_exclusive_group()
            c.add_argument('--capture-credential', help='existing private capture credential file for this project')
            c.add_argument('--no-capture', action='store_true')
            p.add_argument('--capture-queue'); p.add_argument('--capture-status'); p.add_argument('--source-instance')
            p.add_argument('--work-dir', action='append', default=[], metavar='ROLE=DIR',
                           help='map a work/ role to an existing work/ directory (retained; ROLE= clears)')
            p.add_argument('--rules-path', action='append', default=[], metavar='ROLE=PATH',
                           help='map adr or rules to a project-relative directory (retained; rules must exist)')
        if name == 'group':
            p.add_argument('--project', required=True, help='listed root of the project')
            g = p.add_mutually_exclusive_group(required=True)
            g.add_argument('--group', help='group name ([A-Za-z0-9_.-], up to 64)'); g.add_argument('--ungroup', action='store_true')
        if name == 'capture':
            p.add_argument('--project', required=True, help='listed root of the project')
            p.add_argument('--enable', action='store_true', required=True, help='turn global capture on (there is no disable form)')
            p.add_argument('--plan-id', help='the plan_id of the dry-run; required with --apply')
        if name == 'codex':
            w = p.add_mutually_exclusive_group(required=True)
            w.add_argument('--project', help='listed root of the project')
            w.add_argument('--all', action='store_true', help='every project, with --disable: removes the hooks too')
            w = p.add_mutually_exclusive_group(required=True)
            w.add_argument('--enable', action='store_true', help='capture Codex for the project, with the kit\'s own user-level hooks')
            w.add_argument('--disable', action='store_true', help='stop it; the last project takes the hooks away')
            p.add_argument('--home', help='home whose ~/.codex/hooks.json gets the hooks (default: the home a kit registration names)')
            p.add_argument('--plan-id', help='the plan_id of the dry-run; required with --apply')
        if name == 'worker':
            w = p.add_mutually_exclusive_group(required=True)
            w.add_argument('--install', action='store_true', help='one supervised worker (a systemd user service, or a LaunchAgent on macOS) that '
                           'sends queued turns; also repairs and restarts it')
            w.add_argument('--remove', action='store_true', help='stop it and delete its file; queued turns stay on disk')
            p.add_argument('--home', help='login home of this user (default: the home a kit registration names)')
        if name == 'move-root':
            p.add_argument('--project', required=True, help='listed (old) root of the project')
            p.add_argument('--to', required=True, help='main checkout root after the move')
        if name == 'remove':
            w = p.add_mutually_exclusive_group(required=True)
            w.add_argument('--project'); w.add_argument('--id')
        if name == 'archive':
            p.add_argument('--endpoint', help=f'loopback archive endpoint (default {A.ENDPOINT})')
            p.add_argument('--leave-undelivered', type=int, metavar='COUNT', help='change the endpoint although exactly COUNT '
                           'undelivered capture rows stay behind on disk (the refusal names the count)')
            p.add_argument('--operator-secret-file', required=True, help='private operator secret file (read by install/remove only)')
            p.add_argument('--capture-dir', required=True, help='private directory for capture credential files')
            p.add_argument('--search-dir', required=True, help='private directory for search credential files')
            p.add_argument('--search-routes', required=True, help='search-routes.json next to the installed search client')
            p.add_argument('--worker', choices=('launchd', 'none'), help='default: launchd on macOS, else none')
            p.add_argument('--agents-dir', help='LaunchAgents directory'); p.add_argument('--log-dir', help='private worker log directory')
            p.add_argument('--python', help='absolute python3 for the worker')
        if name == 'dashboard':
            p.add_argument('--binary', help='absolute path to the dashboard publisher executable')
            p.add_argument('--source', help='dashboard Go module directory (runtime/dashboard of a checkout)')
            p.add_argument('--projects', help='dashboard projects config (DASHBOARD_PROJECTS)')
            p.add_argument('--feed', help='private dashboard feed directory (DASHBOARD_FEED)')
            p.add_argument('--go', help='absolute go executable (default: from PATH)')
            p.add_argument('--home', help='home whose Claude/Codex hook files get the reminder (default: the home a kit registration names)')
            repair = p.add_mutually_exclusive_group()
            repair.add_argument('--remove', action='store_true', help='remove schema 2 configuration and reminder hooks')
            repair.add_argument('--python', help='trusted absolute interpreter for both registered reminders')
            repair.add_argument('--python-undo', metavar='OP', help='undo the specified completed dashboard repair on exact after-state equality, or recover its pending operation')
            p.add_argument('--no-reminder', action='store_true', help='remove the publish reminder Stop hook this command registered')
        if name == 'list':
            p.add_argument('--dashboard-config', action='store_true', help='print the generated dashboard projects array')
        if name == 'install':
            d = p.add_mutually_exclusive_group()
            d.add_argument('--dashboard-id', help='put the project on the dashboard with this id')
            d.add_argument('--no-dashboard', action='store_true', help='take the project off the dashboard')
            p.add_argument('--dashboard-name', help='dashboard display name (default: current or the entry name)')
            p.add_argument('--dashboard-workflow', help="the project's workflow note on its dashboard card (an empty value removes it)")
            p.add_argument('--dashboard-update-label', help="the name of the Update stage on the project's card, for example "
                           "a kit update (default on the dashboard: deployment; an empty value removes it)")
            o = p.add_mutually_exclusive_group()
            o.add_argument('--obsidian-vault', help="absolute path of the project's Obsidian vault (with --obsidian-port; kept in the list)")
            o.add_argument('--clear-obsidian', action='store_true', help='remove the Obsidian pointer from the list and the managed block')
            p.add_argument('--obsidian-port', type=int, help="the vault's Local REST API HTTP port (with --obsidian-vault)")
        if name == 'dashboard-import':
            p.add_argument('--from', dest='source_file', required=True, help='hand-kept dashboard projects.json')
        if name == 'status':
            p.add_argument('--project', required=True, help='dashboard project id; the status JSON comes on stdin')
        if name == 'queue':
            p.add_argument('--project', required=True, help='dashboard project id; {"items": [...]} comes on stdin')
        if name == 'migrate':
            p.add_argument('--include-root', action='append', default=[],
                           help='another project root to inventory (for example one captured by its own hook)')
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    try:
        if a.command == 'worker': worker_place(a.root)  # the readers of the kit refuse such a folder without its name
        root = k.safe_root(a.root)
        if not k.current(root)['files']: raise Blocked('no managed kit is installed at --root')
        restored = None
        if a.command == 'dashboard' and a.python_undo == '':
            raise Blocked('invalid dashboard repair operation id')
        if a.command != 'list' and not (a.command == 'dashboard' and a.python_undo is not None) and (root / k.STATE / MARKER).exists():
            # An interrupted write is restored before anything is planned against its partial state.
            if not a.apply: raise Blocked('a project write was interrupted; rerun with --apply to restore it first')
            ctx = capture_context(root)
            with k.lock(root), (k.lock(ctx['registration_root']) if ctx else nullcontext()):
                restored = restore(root)
        out = {'list': cmd_list, 'install': install, 'remove': remove, 'group': group, 'move-root': move_root, 'migrate': migrate, 'archive': archive, 'capture': capture, 'codex': codex, 'worker': worker,
               'dashboard': dashboard, 'status': status, 'queue': queue, 'dashboard-import': dashboard_import}[a.command](
            *((root, a.dashboard_config) if a.command == 'list' else (root, a)))
        if restored: out['restored_first'] = restored
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        out = {'status': 'BLOCKED', 'reason': str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if out['status'] == 'BLOCKED' else 0


if __name__ == '__main__':
    sys.exit(main())
