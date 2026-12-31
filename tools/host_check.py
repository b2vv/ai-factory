"""Read the setup table and optionally follow two synthetic turns to archive search."""
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import secrets
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

import host_detect as detect
import projects

archive = projects.A
CLAUDE, CODEX = archive.CAPTURE_PROVIDERS
EFFECTS = ('Probe records stay for good. A hook may send an older queued turn. '
           'It leaves a queue receipt and Claude adds a status line. This cannot prove Codex trust.')


def verdict(row, survey):
    module, state = row['module'], row['state']
    if (module == 'dashboard' and survey.dashboard_optional) or (module == 'agents' and state == 'WAITING_OWNER'):
        return 'OPTIONAL'
    if module == 'archive' and survey.archive_fault:
        return 'PROBLEM'
    return {'PRESENT': 'CONFIGURED', 'EXTERNAL': 'EXTERNAL', 'OFF': 'OFF',
            'WAITING_OWNER': 'WAITING'}.get(state, 'PROBLEM')


def report(rows, notes):
    counts = [r['verdict'] for r in rows]
    probes = [r for r in rows if r.get('module') == 'probe' and r.get('provider')]
    eligible = [r for r in probes if r['verdict'] not in ('OFF', 'EXTERNAL')]
    found = sum(r['verdict'] == 'VERIFIED' for r in eligible)
    overall = next((v for v in ('PROBLEM', 'WAITING') if v in counts), 'CONFIGURED')
    if overall == 'CONFIGURED' and eligible and found == len(eligible):
        overall = 'VERIFIED'
    parts = []
    for kind, singular, plural in (
        ('PROBLEM', 'problem', 'problems'),
        ('WAITING', 'step waits for you', 'steps wait for you'),
        ('EXTERNAL', 'external module', 'external modules'),
    ):
        number = counts.count(kind)
        if number:
            parts.append(f'{number} {singular if number == 1 else plural}')
    summary = ', '.join(parts) + '.' if parts else 'Everything checked works.'
    if eligible:
        noun = 'record' if len(eligible) == 1 else 'records'
        summary += f' Found {found} of {len(eligible)} test {noun}.'
    return {'status': overall, 'summary': summary, 'modules': rows, 'notes': notes}


def isolation(s, target):
    entries = [e for e in s.entries() if 'archive' in e]
    server = archive.Server(s.config, timeout=detect.HTTP_TIMEOUT)
    for i, source in enumerate(entries):
        others = [target] if target else entries if len(entries) <= 10 else [entries[(i+1) % len(entries)]]
        rec = source['archive']
        for dest in others:
            if dest == source:
                continue
            try:
                if s.grants.get(source['id']) != []:
                    raise ValueError('unconfirmed grant')
                code = server.whoami_status(dest['id'], 'search', rec['principals']['search'], *archive.read_search(rec))
            except (ValueError, KeyError, OSError, TypeError, IndexError):
                code = None
            label = s.text(source['name'] + ' to ' + dest['name'])
            if code == 200:
                yield dict(module='isolation', project=label, verdict='PROBLEM', reason='Another project can search here.')
            elif code == 403:
                yield dict(module='isolation', project=label, verdict='CONFIGURED', reason='Access denied.')
            else:
                yield dict(module='isolation', project=label, verdict='WAITING', reason='Access not checked. Expected HTTP 403.')


def queue_path(s, e, provider):
    route = s.doc['routes'][e['id']] if provider == CLAUDE else projects.codex_row(s.doc, e)
    folder = Path(route['queue_dir']) if provider == CLAUDE else Path(route['credential_file']).parent / 'capture-queue'
    names = archive.queue_names([(e['id'], route)], [s.config['endpoint']], details=True)
    return folder / next(name for name, (_, _, kind) in names.items() if kind == provider)


def alive(s, e, provider):
    if 'archive' in e and archive.worker_sign(s.state):
        return True
    return provider == CLAUDE and archive.worker_serves(
        s.config['endpoint'], e['id'], s.doc['routes'][e['id']])


def queues(s):
    known = set()
    for e in s.entries():
        if not e['capabilities']['capture']['enabled'] or e['id'] not in s.doc.get('routes', {}):
            continue
        if e.get('archive', {}).get('worker'):
            try:
                loaded = archive.worker_loaded(e['archive']['worker'])
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
                loaded = False
            yield dict(module='project worker', project=s.text(e['name']), verdict='CONFIGURED' if loaded else 'PROBLEM',
                       reason='The project worker is loaded.' if loaded else 'Check the project worker and start it.')
        for provider in archive.CAPTURE_PROVIDERS:
            if provider == CODEX and 'capture' not in e.get('archive', {}).get('principals', {}):
                continue
            row = dict(module='queue', project=s.text(e['name']), provider=provider)
            try:
                path = queue_path(s, e, provider)
                known.add(path)
                if provider == CODEX and not s.codex_own(e['name']) and not os.path.lexists(path):
                    continue
                pending, blocked, age, _ = archive.queue_snapshot(path)
                live = alive(s, e, provider)
                worker = 'live' if live else 'unknown' if provider == CODEX else 'no recent sign'
                sign = Path(str(path) + '.worker') if provider == CLAUDE else s.state / (archive.WORKER_SIGN + '.worker')
                if not live and sign.exists():
                    worker += '. A sign can be stale after sleep. Check again in a minute'
                bad = blocked or (age or 0) > (3600 if live else 600)
                yield dict(row, pending=pending, blocked=blocked, oldest_seconds=age, worker=worker,
                           verdict='PROBLEM' if bad else 'CONFIGURED',
                           reason=f'{pending} pending, {blocked} blocked. Oldest pending in seconds: {age if age is not None else "none"}. Worker: {worker}.')
            except archive.Blocked as exc:
                yield dict(row, verdict='WAITING', reason=s.text(exc))
            except (sqlite3.Error, OSError, ValueError, StopIteration, KeyError, TypeError):
                yield dict(row, verdict='PROBLEM', reason='Cannot read this queue.')
    other = sum(path not in known for folder in {p.parent for p in known} if not folder.is_symlink()
                for path in folder.glob('*.sqlite3'))
    if other:
        yield dict(module='other queues', verdict='OFF', count=other,
                   reason=f'{other} queues for other endpoints or unknown routes excluded.')


def inspect_host(s):
    s.checking = True
    result = s.run()
    for r in s.rows:
        r['verdict'] = verdict(r, s)
        if r['state'] == 'OUTDATED':
            r['reason'] = 'Differs from this clone. ' + r['reason']
    for note in s.waits:
        s.add('host', 'WAITING_OWNER', note)
        s.rows[-1]['verdict'] = 'WAITING'
    if not s.locked and not s.interrupted and not s.doc_error:
        for r in s.rows:
            if r['module'] == 'project':
                r['reason'] = r['reason'].replace('; its managed block is not compared here', '')
            if r['module'] == 'claude capture':
                r['reason'] = r['reason'].replace('; whether the worker runs is not checked', '')
        for item in projects.check_projects(s.root, report_unavailable=True) or []:
            if 'project' in item:
                reason = item.get('problem') or ', '.join(change['action'] for change in item.get('changes', [])) or item['status']
                s.add('managed blocks', item['status'], reason, item.get('fix', 'none'), item['project'])
                s.rows[-1]['verdict'] = {'OK': 'CONFIGURED', 'WAITING': 'WAITING'}.get(item['status'], 'PROBLEM')
        failed = {r.get('project') for r in s.rows if r['module'] == 'claude capture' and r['verdict'] == 'PROBLEM'}
        for e in s.entries():
            if e['capabilities']['capture']['channel'] != 'global' or not s.registration['command']:
                continue
            if s.text(e['name']) in failed:
                continue
            try:
                local = detect.project_hooks(e['root'], *detect.CLAUDE_HOOKS)
                duplicate = s.registration['foreign'] or local
            except (ValueError, OSError, TypeError, KeyError, IndexError) as exc:
                s.add('claude capture', 'CONFLICT', detect.host.why(exc), 'review .claude/settings.json', e['name'])
                s.rows[-1]['verdict'] = 'PROBLEM'
                continue
            if duplicate:
                s.add('claude capture', 'CONFLICT', 'Two hooks capture each turn.', 'remove one hook', e['name'])
                s.rows[-1]['verdict'] = 'PROBLEM'
        if s.config and not s.config_error:
            s.rows.extend(queues(s))
    # Survey grant errors can name a principal. Hide it in every printed field.
    for e in s.entries():
        for principal in e.get('archive', {}).get('principals', {}).values():
            for row in s.rows:
                for field in ('reason', 'action'):
                    if field in row:
                        row[field] = row[field].replace(principal, '<principal>')
    return [note for note in result['notes'] if note not in s.waits]


def invoke(argv, event, home, timeout):
    env = {'HOME': str(home), 'PATH': '/usr/bin:/bin', 'GIT_OPTIONAL_LOCKS': '0'}
    child = subprocess.run(argv, input=json.dumps(event), text=True, capture_output=True,
                           timeout=timeout, env=env)
    if child.returncode and not (child.returncode == 2 and '--cursor' in argv):
        raise ValueError('client refused')
    return child.stdout


class RegistrationError(ValueError):
    pass


class InterpreterError(ValueError):
    pass


def send(s, e, provider, session, message):
    event = dict(session_id=session, cwd=e['root'])
    turn = secrets.token_hex(16)
    if provider == CODEX:
        registered = projects.codex_record(s.root)['hook']['commands']['UserPromptSubmit']
        if not projects.codex_by_kit(s.root, s.home, registered):
            raise RegistrationError
        try:
            python = projects.codex_python(registered)
            detect.interpreter_trust.trusted_interpreter(python)
            detect.kit.approved_interpreter(s.root, python)
        except (ValueError, OSError) as exc:
            raise InterpreterError from exc
        command = shlex.split(registered)
        # Keep the mapping, omit the run log that setup uses as evidence of owner trust.
        argv = command[:2] + command[3:]
        event.update(hook_event_name='UserPromptSubmit', turn_id=turn, prompt=message)
        invoke(argv, event, s.home, 20)
        identity = [session, 'v2/' + turn + '/prompt']
    else:
        record = dict(type='assistant', sessionId=session, uuid=turn, parentUuid='',
                      message=dict(role='assistant', content=[dict(type='text', text=message)]))
        with tempfile.TemporaryDirectory() as folder:
            transcript = Path(folder) / 'turn.jsonl'
            transcript.write_text(json.dumps(record) + '\n')
            event.update(hook_event_name='Stop', transcript_path=str(transcript))
            invoke(shlex.split(s.registration['command']), event, s.home, 20)
        identity = [(session, turn)]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def delivery(s, e, provider, key, clock=time):
    path = queue_path(s, e, provider)
    start = clock.monotonic()
    progress = start + 15
    deadline = None
    while True:
        _, _, _, item = archive.queue_snapshot(path, key)
        if not item or item[0] == 'blocked':
            return 'FAILED', 'The hook left no usable receipt.'
        if item[0] == 'done':
            return 'DELIVERED', 'The archive acknowledged this turn.'
        ahead = item[1]
        if deadline is None:
            deadline = start + min(180, (ahead + 1) * 35 + 60)
        live = alive(s, e, provider)
        now = clock.monotonic()
        if not live or now >= deadline:
            return 'QUEUED', f'{ahead} before this turn. Worker: {"live" if live else "no sign"}.'
        if now >= progress:
            print('Waiting for the capture worker.', file=sys.stderr, flush=True)
            progress += 15
        clock.sleep(min(1, deadline - now))


def search(s, e, marker, session, pending, clock=time):
    client = s.root / archive.SEARCH_CLIENT
    command = [s.interpreter, '-I', '-B', str(client), e['archive']['alias'], marker]
    deadline = clock.monotonic() + 180
    cursor = ''
    absent = False
    seen = set()
    progress = clock.monotonic() + 15
    while pending and clock.monotonic() < deadline:
        if clock.monotonic() >= progress:
            print('Waiting for archive search.', file=sys.stderr, flush=True)
            progress += 15
        try:
            page = json.loads(invoke(command + ['--cursor', cursor], {}, s.home, max(0.01, min(20, deadline - clock.monotonic()))))
        except subprocess.TimeoutExpired:
            break
        if (page['status'] not in ('exhausted', 'incomplete') or page['project'] != e['id']
                or page.get('stop_reason') == 'cursor_cycle'):
            raise ValueError('search refused')
        for hit in page['hits']:
            if hit['Project'] != e['id']:
                raise ValueError('wrong project')
            if hit['SessionID'] == session and marker in hit['Text']:
                row = pending.pop(hit['Provider'], None)
                if row is not None:
                    row.update(state='VERIFIED', verdict='VERIFIED', reason='Found the synthetic record.')
        if (page['status'] == 'incomplete' and page.get('stop_reason') in ('time_limit', 'byte_limit')
                and page['next_cursor'] == cursor):
            clock.sleep(min(2, max(0, deadline - clock.monotonic())))
            continue
        cursor = page['next_cursor']
        if cursor:
            if cursor in seen or page['status'] != 'incomplete':
                raise ValueError('invalid cursor')
            seen.add(cursor)
        else:
            seen.clear()
            if page['status'] != 'exhausted' or not page['traversal_complete']:
                raise ValueError('unfinished search')
            absent = True
            if pending:
                clock.sleep(min(2, max(0, deadline - clock.monotonic())))
    if absent:
        for row in pending.values():
            row.update(state='NOT_FOUND', verdict='PROBLEM', reason='A complete search missed the acknowledged turn.')


def prerequisite(s, e, states, name):
    if s.archive_fault or s.archive_state == 'STOPPED':
        return 'Check the archive.'
    if not s.config or s.config_error or states.get(('archive configuration', None)) != 'PRESENT':
        return 'Check archive configuration.'
    if 'archive' not in e or s.grants.get(e['id']) != []:
        return 'Check project grants.'
    if s.archive_state not in ('PRESENT', 'EXTERNAL'):
        return 'Check the archive.'
    if s.locked or s.interrupted or states.get(('capture registration', None)) != 'PRESENT' or not s.hook_matches:
        return 'Check capture registration.'
    if states.get(('claude capture', name)) != 'PRESENT':
        return 'Check project capture.'
    try:
        rec = e['archive']
        routes = archive.routes_doc(detect.kit.regular(Path(s.config['search_routes'])))['projects']
        if not (s.root / archive.SEARCH_CLIENT).is_file():
            return 'Check the search route.'
        if routes.get(rec['alias']) != archive.search_route(s.config, e['id'], rec):
            return 'Check the search route.'
    except (ValueError, KeyError, TypeError, OSError):
        return 'Check the search route.'
    try:
        interpreter = shlex.split(s.registration['command'])[0]
        detect.interpreter_trust.trusted_interpreter(interpreter)
        s.interpreter = detect.kit.approved_interpreter(s.root, interpreter)
    except (ValueError, OSError, IndexError, TypeError):
        return 'Check the registered interpreter.'
    return None


def probe(s, e):
    marker = 'aifactorycheck' + secrets.token_hex(16)
    session = 'ai-factory-check-' + secrets.token_hex(16)
    message = 'Synthetic AI Factory check record ' + marker
    rows, pending = [], {}
    name = s.text(e['name']) if e else None
    states = {(r['module'], r.get('project')): r.get('state') for r in s.rows}
    problem = prerequisite(s, e, states, name) if e else None
    for provider, module in zip(archive.CAPTURE_PROVIDERS, ('claude capture', 'codex capture')):
        state = states.get((module, name))
        row = dict(module='probe', provider=provider, state='NOT_PROBED', verdict='PROBLEM')
        rows.append(row)
        if not e:
            row.update(reason='Choose one listed project.')
            continue
        if state in ('OFF', 'EXTERNAL'):
            row.update(verdict=state, reason='This hook is off or outside the kit.')
            continue
        if problem or state not in ('PRESENT', 'WAITING_OWNER'):
            row.update(reason=problem or 'Check project capture.')
            continue
        try:
            key = send(s, e, provider, session, message)
            result, reason = delivery(s, e, provider, key)
            row.update(state=result, reason=reason)
            if result == 'DELIVERED':
                row.update(verdict='WAITING')
                pending[provider] = row
            elif result == 'QUEUED' and alive(s, e, provider):
                row.update(verdict='WAITING')
        except RegistrationError:
            row.update(reason='Check capture registration.')
        except InterpreterError:
            row.update(reason='Check the registered interpreter.')
        except (ValueError, OSError, KeyError, TypeError, IndexError, sqlite3.Error, subprocess.SubprocessError, StopIteration):
            row.update(state='FAILED', reason='Hook or queue check failed.')
    if pending:
        try:
            search(s, e, marker, session, pending)
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            for row in pending.values():
                row.update(state='FAILED', verdict='PROBLEM', reason='Delivery acknowledged. The search client refused the request or response.')
    if all(r['state'] == 'NOT_PROBED' for r in rows):
        rows.append(dict(module='probe', verdict='PROBLEM', reason='No eligible provider.'))
    return rows


def check(a):
    if a.probe != (a.project is not None):
        return report([dict(module='probe', verdict='PROBLEM', reason='Use --probe and --project together.')], [])
    s = detect.Survey(a.home, a.kit, [], a.context)
    if detect.host.kit_state(s.root) == 'fresh':
        return dict(status='PROBLEM', summary='AI Factory is not installed here; run setup.', modules=[], notes=[])
    notes = inspect_host(s)
    target = None
    if a.probe:
        notes.insert(0, EFFECTS)
        matches = [e for e in s.entries() if e['name'] == a.project or
                   a.project and detect.same_folder(e['root']) == detect.same_folder(a.project)]
        if len(matches) == 1:
            target = matches[0]
        s.rows.extend(probe(s, target))
    if s.config and not s.config_error and s.archive_state in ('PRESENT', 'EXTERNAL') and (target or not a.probe):
        pairs = list(isolation(s, target))
        if not pairs:
            notes.append('Isolation not checked. No other listed project has search access.')
        s.rows[:0] = sorted(pairs, key=lambda r: r['verdict'] != 'PROBLEM')
    for r in s.rows:
        if r.get('provider') == CODEX and r['module'] == 'probe':
            r['reason'] += ' Codex trust is unproven.'
    return report(s.rows, notes)


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


def print_report(out):
    print(out['summary'])
    groups = defaultdict(lambda: defaultdict(list))
    for row in sorted(out['modules'], key=lambda r: {'PROBLEM': 0, 'WAITING': 1}.get(r['verdict'], 2)):
        verdict = row['verdict']
        label = ' '.join(row[k] for k in ('module', 'provider') if k in row)
        action = row.get('action', 'none')
        if verdict in ('PROBLEM', 'WAITING'):
            label = ' '.join(filter(None, [label, row.get('project')]))
            print(f"{verdict}  {label}")
            print('  ' + row.get('reason', verdict))
            if action.lower() == 'none':
                action = {'queue': 'Review the queue and its worker.', 'isolation': 'Check project grants.',
                          'probe': 'Check capture and search for this project.'}.get(row.get('module'), 'Run setup to review repairs.')
            print('  Next: ' + action)
        else:
            key = label, row.get('reason', ''), action
            if 'project' in row:
                groups[verdict][key].append(row['project'])
            else:
                groups[verdict][key] = []
    for verdict, items in groups.items():
        print(verdict)
        for (label, reason, action), names in items.items():
            if names:
                label += ' [' + ', '.join(names) + ']'
            print('  ' + ' — '.join(filter(None, (label, reason, action if action != 'none' else ''))))
    for note in out['notes']:
        print(note)


def run(a):
    previous = {signal.SIGTERM: signal.signal(signal.SIGTERM, terminate)}
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        previous[signal.SIGHUP] = signal.signal(signal.SIGHUP, terminate)
    try:
        out = check(a)
    except Exception as exc:
        detail = detect.host.why(exc)
        if detect.PRIVATE_WORD.search(detail) or any(word in detail.lower() for word in ('password', 'authorization', 'bearer', 'principal', 'api_key')):
            detail = 'private details omitted'
        reason = detect.Text(Path(a.home), Path(a.kit))(detail)
        out = dict(status='PROBLEM', summary=f'Check stopped ({type(exc).__name__}): {reason}. Review the setup table.',
                   modules=[], notes=[])
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if a.json:
        print(json.dumps(out, ensure_ascii=True))
    else:
        print_report(out)
    return {'PROBLEM': 1, 'WAITING': 3}.get(out['status'], 0)

