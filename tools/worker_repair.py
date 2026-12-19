#!/usr/bin/env python3
"""Repair the registered archive workers' interpreter as a single guarded batch.

Prepare is read-only except for creating the private progress file. Finish and
undo require an exclusive writer window. Keep the progress file until the
entire host repair has been accepted.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import time

sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location('worker_repair_projects', Path(__file__).absolute().parent / 'projects.py')
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)

k, A = P.k, P.A
FAULT = None  # fixture checkpoint


def checkpoint(name):
    if FAULT:
        FAULT(name)


def launchctl(*args):
    return subprocess.run([A.LAUNCHCTL, *args], capture_output=True, text=True, timeout=30)


def service(job, query):
    """Return the observed render side and enabled flag; never retain raw print output."""
    label = job['label']
    target = A.domain() + '/' + label
    disabled = query('print-disabled', A.domain())
    match = re.fullmatch(r'(?s)\s*disabled services = \{(.*)\}\s*', disabled.stdout)
    if disabled.returncode or match is None:
        raise P.Blocked('cannot determine worker enabled state')
    entries = {}
    for line in match[1].splitlines():
        if not line.strip():
            continue
        entry = re.fullmatch(r'\s*"([^"]+)"\s*=>\s*(enabled|disabled|true|false)\s*', line)
        if entry is None or entry[1] in entries:
            raise P.Blocked('ambiguous worker enabled state')
        entries[entry[1]] = entry[2]
    enabled = entries.get(label, 'enabled') in ('enabled', 'false')
    result = query('print', target)
    if result.returncode:
        if result.returncode == 113 and f'Could not find service "{label}" in domain' in result.stderr:
            return None, enabled
        raise P.Blocked('worker query failed')
    raw = result.stdout
    if not raw.lstrip().startswith(target + ' = {'):
        raise P.Blocked('worker label does not match')

    def field(name):
        values = re.findall(r'^[ \t]*' + re.escape(name) + r' = (.+)$', raw, re.M)
        if len(values) != 1:
            raise P.Blocked('ambiguous worker invocation')
        return values[0]

    def section(name):
        matches = re.findall(r'^([ \t]*)' + name + r' = \{\n(.*?)^\1\}[ \t]*$', raw, re.M | re.S)
        if len(matches) != 1:
            raise P.Blocked('ambiguous worker invocation or route')
        outer, body = matches[0]
        lines = body.removesuffix('\n').split('\n')
        indent = re.match(r'[ \t]*', lines[0])[0]
        if len(indent) <= len(outer) or not indent.startswith(outer):
            raise P.Blocked('ambiguous worker invocation or route')
        if any(not line.startswith(indent) or not line[len(indent):] or
               line[len(indent):][0].isspace() for line in lines):
            raise P.Blocked('ambiguous worker invocation or route')
        return [line[len(indent):] for line in lines]

    if field('path') != job['path']:
        raise P.Blocked('worker source plist differs')
    argv = section('arguments')
    program = field('program')
    environment = {}
    for line in section('environment'):
        entry = re.fullmatch(r'([^ \t]+) => (.*)', line)
        if entry is None or entry[1] in environment:
            raise P.Blocked('ambiguous worker route')
        environment[entry[1]] = entry[2]
    for side in ('before', 'after'):
        render = plistlib.loads(job[side]['raw'].encode())
        if argv != render['ProgramArguments'] or program != argv[0]:
            continue
        for key, value in render['EnvironmentVariables'].items():
            if environment.get(key) != value:
                raise P.Blocked('worker route differs')
        return side, enabled
    raise P.Blocked('worker invocation differs')


def saved(raw):
    return {'raw': raw.decode(), 'signature': {'sha256': k.digest(raw), 'mode': 0o600}}


def file_side(path, record):
    raw = k.regular(path, mode=0o600)
    if raw is None or path.stat().st_uid != os.getuid():
        raise P.Blocked('repair file missing or not owned')
    sig = k.signature(path)
    for side in ('before', 'after'):
        value = record[side]
        if saved(value['raw'].encode()) != value:
            raise P.Blocked('corrupt repair record')
    for side in ('before', 'after'):
        if sig == record[side]['signature']:
            return side
    raise P.Blocked('foreign edit in worker repair: ' + path.name)


def idle(root):
    P.busy(root)
    if os.path.lexists(root / k.STATE / 'move-interrupted.json'):
        raise P.Blocked('unfinished kit move')
    if os.path.lexists(root / k.STATE / P.MARKER):
        raise P.Blocked('unfinished project operation')


def renders(root, before, after):
    doc = P.load(root)
    if doc is None:
        raise P.Blocked('project list missing')
    jobs = []
    for entry in doc['projects']:
        rec = entry.get('archive')
        if not rec or not rec['worker']:
            continue
        ident, name = entry['id'], entry['name']
        route = doc['routes'][ident]
        files, label = A.plan_files(before, root, ident, name, True)
        if files != rec['files'] or label != rec['worker'] or route['credential_file'] != files['capture_credential']:
            raise P.Blocked('recorded worker path or route differs')
        old = A.plist_bytes(before, root, ident, route, rec, name)
        new = A.plist_bytes(after, root, ident, route, rec, name)
        changed = plistlib.loads(old)
        changed['ProgramArguments'][0] = after['worker']['python']
        if plistlib.dumps(changed, sort_keys=True) != new:
            raise P.Blocked('unexpected worker render change')
        jobs.append({'label': label, 'path': files['plist'], 'before': saved(old), 'after': saved(new)})
    if not jobs:
        raise P.Blocked('no recorded archive workers')
    return sorted(jobs, key=lambda job: job['label'])


def prepare(root, progress, python, query=launchctl, require_active=None):
    with k.lock(root):
        idle(root)
        if os.path.lexists(progress):
            raise P.Blocked('progress file already exists')
        path = root / k.STATE / A.CONFIG
        raw = k.regular(path, mode=0o600)
        before = A.load_config(root, P.private_json)
        if not before or before['worker']['kind'] != 'launchd':
            raise P.Blocked('launchd archive configuration required')
        if raw is None or P.strict(raw) != before:
            raise P.Blocked('archive configuration changed')
        w = before['worker']
        if python == w['python']:
            raise P.Blocked('worker interpreter is already registered')
        args = argparse.Namespace(**{key: before[key] for key in
            ('endpoint', 'operator_secret_file', 'capture_dir', 'search_dir', 'search_routes')},
            worker='launchd', agents_dir=w['agents_dir'], log_dir=w['log_dir'], python=python)
        after = A.build_config(root, args)
        jobs = renders(root, before, after)
        for job in jobs:
            if file_side(Path(job['path']), job) != 'before':
                raise P.Blocked('live plist differs from old render')
            side, enabled = service(job, query)
            if side not in (None, 'before'):
                raise P.Blocked('live worker differs from old render')
            job.update(loaded=side is not None, enabled=enabled, stopping=False, file_state='before', live_state=side)
        if require_active is not None and (len(jobs) != require_active or
                any(not job['loaded'] or not job['enabled'] for job in jobs)):
            raise P.Blocked('recorded active worker set differs from expected count')
        record = {'schema': 1, 'root': str(root), 'phase': 'prepared', 'jobs': jobs, 'config_state': 'before',
                  'config': {'before': saved(raw), 'after': saved(k.encode(after))},
                  'interpreters': {side: A.trust.interpreter_signature(cfg['worker']['python'])
                                   for side, cfg in (('before', before), ('after', after))}}
        data = k.encode(record)
        if len(data) > k.MAX:
            raise P.Blocked('oversized worker progress record')
        k.guarded_write(progress, None, saved(data)['signature'], data)
    return record


def check_identity(record, side):
    identity = record['interpreters'][side]
    if A.trust.interpreter_signature(identity['path']) != identity:
        raise P.Blocked('worker interpreter identity changed')


def check_job(job, query, *, initial=False, terminal=None):
    live, enabled = service(job, query)
    side = file_side(Path(job['path']), job)
    if enabled != job['enabled']:
        raise P.Blocked('worker enabled state changed')
    if not job['loaded'] and live is not None:
        raise P.Blocked('originally absent worker is now loaded')
    active = job['loaded'] and job['enabled']
    if job['loaded'] and live is None and (not active or not job['stopping']):
        raise P.Blocked('worker disappeared without a recorded stop')
    if not active and live is not None and live != 'before':
        raise P.Blocked('inactive worker invocation changed')
    if initial and (side != 'before' or (job['loaded'] and live != 'before')):
        raise P.Blocked('worker changed after preflight')
    if terminal and (side != terminal or (active and live != terminal)):
        raise P.Blocked('worker has not reached the required state')
    return side, live


def change_file(path, entry, side, expected=None):
    current = file_side(path, entry)
    if expected is not None and current != expected:
        raise P.Blocked('worker repair file changed after preflight: ' + path.name)
    if current != side:
        k.guarded_write(path, entry[current]['signature'], entry[side]['signature'], entry[side]['raw'].encode())


def run(root, progress, undo=False, query=launchctl, wait_seconds=15):
    with k.lock(root):
        idle(root)
        record = P.private_json(progress)
        if not record or record['schema'] != 1 or record['root'] != str(root) or progress.stat().st_mode & 0o777 != 0o600:
            raise P.Blocked('invalid worker progress file')
        phase = record['phase']
        if phase not in ('prepared', 'forward', 'done', 'reverse', 'undone'):
            raise P.Blocked('unknown worker repair phase')
        if phase == 'undone' or (phase == 'reverse' and not undo):
            raise P.Blocked('worker repair is undoing or already undone')
        side = 'before' if undo else 'after'

        def approve():
            check_identity(record, side)
            k.approved_interpreter(root, record['interpreters'][side]['path'])

        # A fresh run starts only with an approved interpreter. An interrupted
        # undo restores files first; only its restarts wait for approval.
        recovering = undo and phase != 'done'
        if not recovering:
            approve()
        deferred = []
        config = record['config']
        path = root / k.STATE / A.CONFIG
        current = file_side(path, config)
        before, after = (P.strict(config[s]['raw']) for s in ('before', 'after'))
        if before['worker']['kind'] != 'launchd' or after != {
                **before, 'worker': {**before['worker'], 'python': record['interpreters']['after']['path']}}:
            raise P.Blocked('unexpected archive configuration delta')
        if before['worker']['python'] != record['interpreters']['before']['path']:
            raise P.Blocked('old interpreter differs from saved configuration')
        expected = renders(root, before, after)
        jobs = record['jobs']
        if expected != [{key: job[key] for key in ('label', 'path', 'before', 'after')} for job in jobs]:
            raise P.Blocked('recorded worker set or routes changed')
        if (phase == 'prepared' and current != 'before') or (phase == 'done' and current != 'after'):
            raise P.Blocked('archive configuration changed after preflight')
        for job in jobs:
            check_job(job, query, initial=phase == 'prepared', terminal='after' if phase == 'done' else None)

        # Only interrupted transitions may adopt either recorded file state.
        expected_side = {'prepared': 'before', 'done': 'after'}.get(phase)
        if expected_side is not None and file_side(path, config) != expected_side:
            raise P.Blocked('archive configuration changed after preflight')

        def save():
            k.atomic(progress, k.encode(record), 0o600)

        record['phase'] = 'reverse' if undo else 'forward'
        save()
        if not undo:
            change_file(path, config, side, expected_side)
            checkpoint('config-published')
            record['config_state'] = side
            save()
        for job in jobs:
            check_job(job, query)
            change_file(Path(job['path']), job, side, expected_side)
            job['file_state'] = side
            save()
            if job['loaded'] and job['enabled']:
                file_state, live = check_job(job, query)
                if file_state != side:
                    raise P.Blocked('worker plist changed before service action')
                # A stop intent remains outstanding until absence is observed.
                # A retry may have lost the result of bootout or bootstrap.
                pending_stop = job['stopping'] and job['live_state'] is not None
                if live is not None and (pending_stop or live != side):
                    job['stopping'] = True
                    job['live_state'] = live
                    save()
                    file_state, live = check_job(job, query)
                    if file_state != side:
                        raise P.Blocked('worker plist changed before bootout')
                    if live is not None and (pending_stop or live != side):
                        if query('bootout', A.domain() + '/' + job['label']).returncode:
                            raise P.Blocked('worker bootout failed')
                        deadline = time.monotonic() + wait_seconds
                        while True:
                            _, live = check_job(job, query)
                            if live is None:
                                break
                            if time.monotonic() >= deadline:
                                raise P.Blocked('worker did not stop')
                            time.sleep(0.1)
                if live is None:
                    job['live_state'] = None
                    save()
                    file_state, live = check_job(job, query)
                    if file_state != side or live is not None:
                        raise P.Blocked('worker plist or service changed before bootstrap')
                    try:
                        approve()
                    except ValueError:
                        if not recovering:
                            raise
                        deferred.append(job)  # Stays stopped; never launch an unapproved interpreter.
                        continue
                    if query('bootstrap', A.domain(), job['path']).returncode:
                        raise P.Blocked('worker bootstrap failed')
                    check_job(job, query, terminal=side)
            _, job['live_state'] = check_job(job, query, terminal=side)
            job['stopping'] = False
            save()
        if undo:
            change_file(path, config, side, expected_side)
            record['config_state'] = side
            save()
        if file_side(path, config) != side:
            raise P.Blocked('archive configuration verification failed')
        if deferred:
            raise P.Blocked(f'worker files and configuration restored; {len(deferred)} worker restart(s) '
                            'need the old interpreter approved (kit.py python set), then rerun undo')
        for job in jobs:
            check_job(job, query, terminal=side)
        record['phase'] = 'undone' if undo else 'done'
        save()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'finish', 'undo'))
    parser.add_argument('--root', required=True)
    parser.add_argument('--progress', required=True, help='absolute private progress file outside the release')
    parser.add_argument('--python', help='new trusted absolute interpreter (prepare only)')
    parser.add_argument('--require-active', type=int, help='require this number of workers, all loaded and enabled')
    parser.add_argument('--exclusive-window', action='store_true')
    args = parser.parse_args(argv)
    try:
        root = k.safe_root(args.root)
        progress = k.absolute(args.progress)
        if not k.current(root)['files']:
            raise P.Blocked('no managed kit installed')
        if root in progress.parents or progress == root:
            raise P.Blocked('progress file must be outside the installed kit')
        if args.action == 'prepare':
            if not args.python:
                raise P.Blocked('prepare requires --python')
            prepare(root, progress, args.python, require_active=args.require_active)
        else:
            if not args.exclusive_window or args.python or args.require_active is not None:
                raise P.Blocked('finish/undo require --exclusive-window and the saved progress file')
            run(root, progress, undo=args.action == 'undo')
        print(json.dumps({'status': 'PREPARED' if args.action == 'prepare' else 'APPLIED'}))
        return 0
    except P.Blocked as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(exc)}))
        return 1
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
        # Never print raw launchctl output, routes or private progress contents.
        print(json.dumps({'status': 'BLOCKED', 'reason': 'worker batch refused or interrupted; inspect the private progress file'}))
        return 1


if __name__ == '__main__':
    sys.exit(main())
