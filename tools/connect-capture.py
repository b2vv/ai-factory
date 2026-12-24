#!/usr/bin/env python3
"""Guarded global Claude capture registration. Default plan is read-only.

Use the normal kit update integration for installation. No credential values,
server grants, consent, native trust or unrelated settings are changed here.
"""
import argparse
import ast
import base64
from contextlib import nullcontext
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import uuid
sys.dont_write_bytecode = True


def local_module(name, path):
    s = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
    return m


HERE = Path(__file__).resolve().parent
trust = local_module('_capture_interpreter_trust', HERE / 'interpreter_trust.py')
installer = local_module('_capture_kit', HERE / 'kit.py')
old = sys.modules.get('kit'); sys.modules['kit'] = installer
try:
    connection = local_module('_capture_connection', HERE / 'connect-project.py')
finally:
    if old is None: del sys.modules['kit']
    else: sys.modules['kit'] = old
DISPATCH = 'runtime/storage/deploy/capture-bridge/claude_capture_dispatcher.py'
BRIDGE = 'runtime/storage/deploy/capture-bridge/capture_bridge.py'
QUEUE = 'runtime/storage/deploy/capture-bridge/capture_queue.py'
LEGACY_ENDPOINT = 'http://127.0.0.1:8780'
dispatcher = local_module('_capture_dispatch', HERE.parent / DISPATCH)
strict_json = dispatcher.strict_json
canonical = dispatcher.canonical
private_directory = dispatcher.private_dir


def with_python(spec):
    if not isinstance(spec, dict) or 'managed_root' not in spec:
        raise ValueError('invalid capture registration specification')
    if 'python' in spec and not isinstance(spec['python'], str):
        raise ValueError('absolute interpreter required')
    python = installer.approved_interpreter(spec['managed_root'], spec.get('python'))
    return dict(spec, python=python) if python is not None else spec


def validate_spec(spec, *, check_interpreter=True):
    required = {'schema', 'home', 'managed_root', 'registration_root', 'mapping_path', 'python', 'projects'}
    if not isinstance(spec, dict) or set(spec) - required - {'retire'} or not required <= set(spec) or type(spec['schema']) is not int or spec['schema'] != 1:
        raise ValueError('invalid capture registration specification')
    paths = {k: canonical(spec[k]) for k in required - {'schema', 'projects', 'python'}}
    for k in ['home', 'managed_root']:
        if not paths[k].is_dir(): raise ValueError('missing directory')
    if not isinstance(spec['python'], str) or not spec['python'].startswith('/'):
        raise ValueError('absolute interpreter required')
    if check_interpreter: trust.trusted_interpreter(spec['python'])
    paths['python'] = spec['python']
    reg = paths['registration_root']
    installer.safe_root(reg)
    if reg.exists(): private_directory(reg)
    if paths['mapping_path'].parent != reg:
        raise ValueError('mapping must be inside dedicated registration root')
    if reg == paths['managed_root'] or reg in paths['managed_root'].parents or paths['managed_root'] in reg.parents:
        raise ValueError('registration must be outside managed payload')
    if list_owned(paths):
        # The kit's project list owns the mapping; registered rows are the historical first enrollment.
        if (not isinstance(spec['projects'], list) or len(spec['projects']) > 128
                or any(not isinstance(r, dict) or set(r) != dispatcher.ROW_KEYS for r in spec['projects'])):
            raise ValueError('invalid historical enrollment rows')
    else:
        dispatcher.validate_mapping({'schema': 1, 'projects': spec['projects']})
        for row in spec['projects']:
            if paths['mapping_path'] in [Path(row[k]) for k in ('credential_file', 'queue_dir', 'status_file')]:
                raise ValueError('mapping collides with route file')
            # Metadata only; never open or serialize credential contents into receipts.
            dispatcher.private_file(row['credential_file'], limit=64 * 1024)
    retires = spec.get('retire', [])
    if not isinstance(retires, list) or len(retires) > 256: raise ValueError('invalid retirement list')
    seen = set()
    for entry in retires:
        if not isinstance(entry, dict) or set(entry) != {'path', 'command', 'hook_sha256'}:
            raise ValueError('invalid retirement entry')
        p = canonical(entry['path'])
        if p.name != 'settings.local.json' or p.parent.name != '.claude' or p == paths['home'] / '.claude/settings.local.json':
            raise ValueError('only explicitly named project local hook retirement allowed')
        if not any(p.parent.parent == Path(row['root']) or p.parent.parent in Path(row['root']).parents for row in spec['projects']):
            raise ValueError('retirement not related to enrolled root')
        if not isinstance(entry['command'], str) or not re.fullmatch('[a-f0-9]{64}', entry['hook_sha256']):
            raise ValueError('invalid exact retirement identity')
        if (entry['path'], entry['command']) in seen: raise ValueError('duplicate retirement')
        prove_legacy(entry['command'], spec, paths)
        seen.add((entry['path'], entry['command']))
    return paths


def prove_legacy(cmd, spec, paths):
    tokens = shlex.split(cmd)
    env = {}
    while tokens and '=' in tokens[0] and not tokens[0].startswith('/'):
        key, value = tokens.pop(0).split('=', 1)
        if key in env: raise ValueError('duplicate legacy environment')
        env[key] = value
    allowed = {'AF_CAPTURE_ENDPOINT', 'AF_CAPTURE_PROJECT', 'AF_CAPTURE_SOURCE', 'AF_CAPTURE_AGENT_CREDENTIAL_FILE', 'AF_CAPTURE_QUEUE_DIR', 'AF_CAPTURE_STATUS_FILE'}
    if set(env) - allowed or env.get('AF_CAPTURE_ENDPOINT') != LEGACY_ENDPOINT:
        raise ValueError('not a recognized scoped legacy hook')
    wrapper = str(paths['managed_root'] / 'runtime/storage/deploy/capture-bridge/claude-code-stop-hook.sh')
    if tokens not in (['sh', wrapper], ['/bin/sh', wrapper]):
        raise ValueError('legacy hook is not managed bridge wrapper')
    matches = [r for r in spec['projects'] if r['project'] == env.get('AF_CAPTURE_PROJECT') and r['source_instance'] == env.get('AF_CAPTURE_SOURCE') and r['credential_file'] == env.get('AF_CAPTURE_AGENT_CREDENTIAL_FILE')]
    if len(matches) != 1: raise ValueError('legacy route does not match enrollment')
    inferred = str(Path(matches[0]['credential_file']).parent / 'capture-queue')
    if env.get('AF_CAPTURE_QUEUE_DIR', inferred) != matches[0]['queue_dir']:
        raise ValueError('legacy queue partition would change')


PROJECT_LIST = 'projects.json'


def list_owned(paths):
    """True once the kit's project list exists: `tools/projects.py` then writes the mapping."""
    return (paths['managed_root'] / installer.STATE / PROJECT_LIST).exists()


def kit_binding(root, required=False):
    identity = connection.kit_identity(root)
    files = installer.current(root)['files']
    if not {BRIDGE, QUEUE} <= set(files): raise ValueError('capture bridge component absent')
    present = DISPATCH in files
    if required and not present: raise ValueError('dispatcher not installed')
    if present:
        tree = ast.parse(installer.regular(root / DISPATCH))
        marker = any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'CAPTURE_DISPATCH_API' for t in n.targets)
                     and isinstance(n.value, ast.Constant) and type(n.value.value) is int and n.value.value == 1 for n in tree.body)
        if not marker: raise ValueError('unsupported dispatcher API')
    return {'identity': identity, 'runtime': {name: installer.signature(root / name) if name in files else None for name in [DISPATCH, BRIDGE, QUEUE]}}


def state_path(paths): return paths['registration_root'] / installer.STATE


def python_signature(paths):
    return trust.interpreter_signature(paths['python'])


def current(paths):
    state = state_path(paths)
    if (state / 'pending.json').exists(): raise ValueError('pending registration: explicit rollback required')
    for receipt in sorted((state / 'receipts').glob('*.json')):
        if installer.read_tx(receipt).get('status') == 'PREPARED': raise ValueError('prepared registration: explicit rollback required')
    p = state / 'current.json'
    if not p.exists(): return None
    d = installer.read_tx(p)
    if d.get('status') != 'APPLIED': raise ValueError('invalid registration state')
    owned = list_owned(paths)
    shared = str(paths['home'] / '.claude/settings.json')
    for n, sig in d['files'].items():
        if owned and n == str(paths['mapping_path']): continue  # written by the project list
        if installer.signature(canonical(n)) == sig: continue
        if n != shared: raise ValueError('registered file drift')
        # A shared host file: other registrations and the owner edit it too. Pin only this registration's hook and
        # the permissions section (C6). A record without the pin recovers it from its receipts.
        raw = installer.regular(canonical(n))
        if not own_hook_present(raw, d['command']): raise ValueError('registered hook drift')
        if permissions_digest(raw) != recorded_permissions(state, d, n, sig): raise ValueError('registered permissions drift')
    return d


def recorded_permissions(state, record, path, signature):
    """The pinned permissions digest; for a record written before the pin, recover it from the receipt bytes."""
    if path in record.get('permissions', {}): return record['permissions'][path]
    for file in sorted((state / 'receipts').glob('*.json')):
        for entry in installer.read_tx(file).get('plan', {}).get('changes', []):
            if entry['path'] == path and entry['after'] == signature:
                raw = base64.b64decode(entry['bytes'], validate=True)
                if installer.digest(raw) != signature['sha256']: raise ValueError('invalid registered settings evidence')
                return permissions_digest(raw)
    raise ValueError('registered file drift')


def permissions_digest(raw):
    d = strict_json(raw) if raw is not None else {}
    return installer.digest(installer.encode(d.get('permissions') if isinstance(d, dict) else None))


def own_hook_present(raw, wanted):
    if raw is None: return False
    d = hooks_document(raw)
    expected = {'type': 'command', 'command': wanted, 'timeout': 15}
    groups = [g for g in d['hooks'].get('Stop', []) for h in g['hooks'] if h.get('command') == wanted]
    return len(groups) == 1 and groups[0] == {'hooks': [expected]}


def command(paths):
    return shlex.join([str(paths['python']), '-I', '-B', str(paths['managed_root'] / DISPATCH), '--mapping', str(paths['mapping_path'])])


def hooks_document(raw):
    d = strict_json(raw) if raw is not None else {}
    if not isinstance(d, dict): raise ValueError('invalid settings')
    hooks = d.setdefault('hooks', {})
    if not isinstance(hooks, dict): raise ValueError('invalid hooks')
    for groups in hooks.values():
        if not isinstance(groups, list): raise ValueError('invalid groups')
        for g in groups:
            if not isinstance(g, dict) or not isinstance(g.get('hooks'), list) or any(not isinstance(h, dict) for h in g['hooks']):
                raise ValueError('invalid hook group')
    return d


def edit_global(raw, wanted, prior):
    d = hooks_document(raw)
    stop = d['hooks'].setdefault('Stop', [])
    matches = [(g, h) for g in stop for h in g['hooks'] if h.get('command') == wanted]
    expected = {'type': 'command', 'command': wanted, 'timeout': 15}
    if matches:
        if len(matches) != 1 or matches[0][1] != expected or matches[0][0] != {'hooks': [expected]}:
            raise ValueError('global hook collision')
        if not prior: raise ValueError('unowned global hook collision')
    else:
        if prior: raise ValueError('registered hook missing')
        stop.append({'hooks': [expected]})
    return installer.encode(d)


def retire_hooks(raw, entries, prior):
    if raw is None: raise ValueError('retirement file missing')
    d = hooks_document(raw)
    for entry in entries:
        found = []
        for event, groups in d['hooks'].items():
            for g in groups:
                for h in g['hooks']:
                    if h.get('command') == entry['command']:
                        found.append((event, g, h))
        if not found:
            if prior and entry in prior['spec'].get('retire', []): continue
            raise ValueError('retirement command absent')
        if len(found) != 1 or found[0][0] != 'Stop': raise ValueError('ambiguous retirement')
        event, group, hook = found[0]
        if installer.digest(installer.encode(hook)) != entry['hook_sha256']:
            raise ValueError('retirement hook changed')
        # Explicit exact approved hook identity, not a heuristic substring deletion.
        group['hooks'].remove(hook)
        if not group['hooks'] and set(group) == {'hooks'}:
            d['hooks'][event].remove(group)
        if not d['hooks'][event]: del d['hooks'][event]
    return installer.encode(d)


def target_baselines(spec, *, check_interpreter=True):
    paths = validate_spec(spec, check_interpreter=check_interpreter)
    names = [str(paths['mapping_path']), str(paths['home'] / '.claude/settings.json')]
    names += [e['path'] for e in spec.get('retire', [])]
    return {n: installer.signature(canonical(n)) for n in sorted(set(names))}


def commands(doc, wanted):
    return [(event, group) for event, groups in doc['hooks'].items()
            for group in groups for hook in group['hooks'] if hook.get('command') == wanted]


def rebuild_settings(raw, old, wanted):
    doc = hooks_document(raw)
    pending = [doc]
    while pending:
        value = pending.pop()
        if value == wanted: raise ValueError('new global hook collision')
        if isinstance(value, dict):
            pending.extend(value.keys()); pending.extend(value.values())
        elif isinstance(value, list): pending.extend(value)
    if not own_hook_present(raw, old) or len(commands(doc, old)) != 1:
        raise ValueError('old global hook missing or ambiguous')
    stop = doc['hooks']['Stop']
    stop.remove({'hooks': [{'type': 'command', 'command': old, 'timeout': 15}]})
    stop.append({'hooks': [{'type': 'command', 'command': wanted, 'timeout': 15}]})
    return (json.dumps(doc, indent=2, ensure_ascii=False, allow_nan=False) + '\n').encode()


def archive_plan(paths, prior):
    state = state_path(paths)
    if not re.fullmatch('[a-f0-9]{32}', prior['id']): raise ValueError('invalid prior registration id')
    raw = installer.regular(state / 'current.json', mode=0o600)
    if installer.read_tx(state / 'current.json') != prior: raise ValueError('prior record changed')
    archive = state / 'archive' / (prior['id'] + '.json')
    if archive.parent.exists(): private_directory(archive.parent)
    signature = {'sha256': installer.digest(raw), 'mode': 0o600}
    if installer.signature(state / 'current.json') != signature: raise ValueError('prior record changed')
    before = installer.signature(archive)
    if before is not None and (before != signature or installer.regular(archive) != raw):
        raise ValueError('registration archive collision')
    return {'path': str(archive), 'before': before, 'after': signature,
            'bytes': base64.b64encode(raw).decode()}


def archive_stage(archive, txid):
    return Path(archive['path']).with_name('.archive-' + txid)


def archive_observation(archive, txid):
    """Accept a single archive or only the exact two names owned by this receipt."""
    path = installer.absolute(archive['path']); stage = installer.absolute(archive_stage(archive, txid))
    if path.parent.exists(): private_directory(path.parent)
    if not stage.exists():
        return {'archive': installer.signature(path), 'staged': False}
    if archive['before'] is not None: raise ValueError('unexpected archive staging file')
    raw = base64.b64decode(archive['bytes'], validate=True)
    expected_links = 2 if path.exists() else 1
    staged = stage.stat()
    if (not stat.S_ISREG(staged.st_mode) or staged.st_uid != os.getuid()
            or stat.S_IMODE(staged.st_mode) != archive['after']['mode']
            or staged.st_nlink != expected_links or staged.st_size != len(raw)
            or stage.read_bytes() != raw
            or (path.exists() and not os.path.samefile(path, stage))):
        raise ValueError('registration archive staging changed')
    return {'archive': archive['after'] if path.exists() else None, 'staged': True}


def sync_archive(directory):
    fd = os.open(directory, os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)


def publish_archive(archive, txid):
    path = Path(archive['path']); stage = archive_stage(archive, txid)
    if archive_observation(archive, txid) != {'archive': archive['before'], 'staged': False}:
        raise ValueError('registration archive changed')
    if archive['before'] is None:
        installer.atomic(stage, base64.b64decode(archive['bytes'], validate=True), archive['after']['mode'])
        os.link(stage, path)  # No clobber; the durable receipt identifies the staging name.
        sync_archive(path.parent)
        stage.unlink()
        sync_archive(path.parent)
    if installer.signature(path) != archive['after']: raise ValueError('registration archive changed')


def plan(spec, *, rebuild=False):
    spec = with_python(spec)
    paths = validate_spec(spec); prior = current(paths)
    if rebuild:
        if not prior or spec == prior['spec'] or dict(prior['spec'], python=spec['python']) != spec:
            raise ValueError('rebuild requires only an interpreter spelling change')
        if prior['command'] != command({**paths, 'python': prior['spec']['python']}):
            raise ValueError('prior command does not match registered specification')
        return rebuild_plan(spec, paths, prior)
    if prior and prior['spec'] != spec:
        previous = dict(prior['spec']); current_spec = dict(spec)
        old_retires = previous.pop('retire', []); new_retires = current_spec.pop('retire', [])
        if previous != current_spec or any(entry not in new_retires for entry in old_retires):
            raise ValueError('scope change requires new explicit registration review')
    # prove_legacy keeps the 8780 pin because it re-proves completed retirements on every plan. A new retirement moves
    # the hook's work to the global hook, whose queue is keyed by the recorded endpoint: refuse if that differs.
    done = prior['spec'].get('retire', []) if prior else []
    if (any(entry not in done for entry in spec.get('retire', []))
            and dispatcher.archive_endpoint(path=paths['managed_root'] / installer.STATE / 'archive.json') != LEGACY_ENDPOINT):
        raise ValueError('legacy hook queue is keyed by another archive endpoint than archive.json records')
    binding = kit_binding(paths['managed_root'])
    wanted = command(paths)
    desired = {}
    # Publication order: mapping, global hook, then exact local duplicate retirement.
    owned = list_owned(paths)
    if not owned:
        desired[str(paths['mapping_path'])] = (installer.encode({'schema': 1, 'projects': spec['projects']}), 0o600)
    global_path = paths['home'] / '.claude/settings.json'
    before = installer.signature(global_path)
    raw = installer.regular(global_path); edited = edit_global(raw, wanted, prior)
    if raw is not None and installer.encode(strict_json(edited)) == installer.encode(strict_json(raw)):
        edited = raw  # nothing of ours to change: keep the owner's exact bytes and formatting
    desired[str(global_path)] = (edited, before['mode'] if before else 0o600)
    if not owned and installer.signature(paths['mapping_path']) and not prior: raise ValueError('unowned mapping collision')
    for n in sorted(set(e['path'] for e in spec.get('retire', []))):
        raw = installer.regular(Path(n)); before = installer.signature(Path(n))
        desired[n] = (retire_hooks(raw, [e for e in spec['retire'] if e['path'] == n], prior), before['mode'])
    files, changes = {}, []
    for target, (raw, mode) in desired.items():
        before = installer.signature(Path(target)); after = {'sha256': installer.digest(raw), 'mode': mode}; files[target] = after
        if before != after: changes.append({'path': target, 'before': before, 'after': after, 'bytes': base64.b64encode(raw).decode()})
    permissions = {str(global_path): permissions_digest(desired[str(global_path)][0])}
    data = {'schema': 1, 'spec': spec, 'kit': binding, 'python_signature': python_signature(paths), 'files': files,
            'changes': changes, 'prior': prior, 'command': wanted, 'permissions': permissions}
    result = {**data, 'plan_id': installer.digest(installer.encode(data)), 'status': 'PLANNED' if changes or not prior or prior['kit'] != binding or not trust.signature_matches(prior['python_signature'], data['python_signature']) or prior['spec'] != spec or prior.get('permissions') != permissions else 'NOOP'}
    prepare_transaction(result, '0' * 32)
    return result


def rebuild_plan(spec, paths, prior):
    wanted = command(paths)
    global_path = paths['home'] / '.claude/settings.json'
    raw = installer.regular(global_path)
    before = installer.signature(global_path)
    if before is None or before['mode'] != prior['files'][str(global_path)]['mode']:
        raise ValueError('registered settings mode drift')
    pin = recorded_permissions(state_path(paths), prior, str(global_path), prior['files'][str(global_path)])
    if permissions_digest(raw) != pin: raise ValueError('registered permissions drift')
    edited = rebuild_settings(raw, prior['command'], wanted)
    after = {'sha256': installer.digest(edited), 'mode': before['mode']}
    files = dict(prior['files'])
    files[str(global_path)] = after
    mapping = paths['mapping_path']
    if list_owned(paths):
        projects = local_module('_capture_projects', HERE / 'projects.py')
        projects.check_mapping(paths['managed_root'], {'mapping': mapping}, projects.load(paths['managed_root']))
        # After a first registration the mapping appears with the first captured project.
        if not os.path.lexists(mapping): raise ValueError('capture rebuild needs a captured project')
    elif prior['files'].get(str(mapping)) != installer.signature(mapping):
        raise ValueError('registered mapping drift')
    dispatcher.private_file(str(mapping))
    files[str(mapping)] = installer.signature(mapping)
    for entry in spec.get('retire', []):
        name = entry['path']
        if name not in prior['files'] or installer.signature(canonical(name)) != prior['files'][name]:
            raise ValueError('retirement evidence changed')
        if commands(hooks_document(installer.regular(canonical(name))), entry['command']):
            raise ValueError('retirement is not completed')
    data = {'schema': 1, 'operation': 'rebuild', 'spec': spec,
            'kit': kit_binding(paths['managed_root']), 'python_signature': python_signature(paths),
            'files': files, 'changes': [{'path': str(global_path), 'before': before, 'after': after,
                                       'bytes': base64.b64encode(edited).decode()}],
            'prior': prior, 'command': wanted, 'permissions': {str(global_path): pin},
            'archive': archive_plan(paths, prior)}
    result = {**data, 'plan_id': installer.digest(installer.encode(data)), 'status': 'PLANNED'}
    prepare_transaction(result, '0' * 32)
    return result


def receipt_bytes(value):
    clean = {k: v for k, v in value.items() if k != 'integrity'}
    raw = installer.encode({**clean, 'integrity': installer.digest(installer.encode(clean))})
    if len(raw) > installer.MAX: raise ValueError('receipt too large')
    return raw


def write_receipt(path, value):
    receipt_bytes(value); installer.write_tx(path, value)


def installed_record(p, txid):
    return {**{k: p[k] for k in ['spec', 'kit', 'files', 'command', 'python_signature', 'permissions']}, 'status': 'APPLIED', 'id': txid}


def prepare_transaction(p, txid):
    tx = {'id': txid, 'status': 'PREPARED', 'plan': p, 'applied': [], 'backups': {}}
    for entry in p['changes']:
        if entry['before']:
            raw = installer.regular(Path(entry['path']))
            if installer.digest(raw) != entry['before']['sha256']: raise ValueError('baseline changed')
            tx['backups'][entry['path']] = base64.b64encode(raw).decode()
    receipt_bytes(installed_record(p, txid))
    for count in range(len(p['changes']) + 1):
        for status in ['PREPARED', 'APPLIED', 'ROLLED_BACK']:
            receipt_bytes({**tx, 'status': status, 'applied': [e['path'] for e in p['changes'][:count]]})
    return tx


def apply(spec, expected_plan, exclusive_window=False, *, rebuild=False):
    if not exclusive_window: raise ValueError('exclusive writer window required')
    p = plan(spec, rebuild=True) if rebuild else plan(spec)
    if p['plan_id'] != expected_plan: raise ValueError('stale registration plan')
    spec = p['spec']
    paths = validate_spec(spec); kit_binding(paths['managed_root'], required=True)
    if p['status'] == 'NOOP': return {'status': 'NOOP', 'plan_id': expected_plan}
    paths['registration_root'].mkdir(mode=0o700, parents=True, exist_ok=True); private_directory(paths['registration_root'])
    with (installer.lock(paths['managed_root']) if os.path.lexists(paths['managed_root'] / installer.STATE / installer.HOST) else nullcontext()), installer.lock(paths['registration_root']):
        p = plan(spec, rebuild=True) if rebuild else plan(spec)
        if p['plan_id'] != expected_plan: raise ValueError('registration changed before lock')
        state = state_path(paths); txid = uuid.uuid4().hex; tx = prepare_transaction(p, txid)
        receipt = state / 'receipts' / (txid + '.json'); receipt.parent.mkdir(mode=0o700, exist_ok=True)
        write_receipt(receipt, tx); installer.atomic(state / 'pending.json', installer.encode({'id': txid}))
        if rebuild:
            archive = p['archive']; path = Path(archive['path'])
            path.parent.mkdir(mode=0o700, exist_ok=True); private_directory(path.parent)
            publish_archive(archive, txid)
        for entry in p['changes']:
            installer.guarded_write(Path(entry['path']), entry['before'], entry['after'], base64.b64decode(entry['bytes']))
            tx['applied'].append(entry['path']); write_receipt(receipt, tx)
        if kit_binding(paths['managed_root']) != p['kit'] or python_signature(paths) != p['python_signature'] or any(installer.signature(Path(n)) != s for n, s in p['files'].items()):
            raise ValueError('post-write verification failed')
        write_receipt(state / 'current.json', installed_record(p, txid)); tx['status'] = 'APPLIED'; write_receipt(receipt, tx)
        (state / 'pending.json').unlink()
        return {'status': 'APPLIED', 'transaction': txid, 'receipt': str(receipt), 'plan_id': expected_plan}


def verify(spec):
    spec = with_python(spec)
    paths = validate_spec(spec); record = current(paths)
    if record is None or record['spec'] != spec: raise ValueError('registration missing')
    if not trust.signature_matches(record['python_signature'], python_signature(paths)): raise ValueError('interpreter changed')
    binding = kit_binding(paths['managed_root'], required=True)
    return {'status': 'VERIFIED', 'kit_changed': record['kit'] != binding, 'native_delivery': 'NOT_TESTED'}


def find_transaction(spec, plan_id):
    paths = validate_spec(spec, check_interpreter=False)
    if not isinstance(plan_id, str) or not re.fullmatch('[a-f0-9]{64}', plan_id):
        raise ValueError('invalid registration plan identity')
    state = state_path(paths)
    ids = []
    pending = installer.read_json(state / 'pending.json')['id'] if (state / 'pending.json').exists() else None
    for f in sorted((state / 'receipts').glob('*.json')):
        tx = installer.read_tx(f)
        if tx.get('plan', {}).get('plan_id') == plan_id and tx['plan'].get('spec') == spec and (tx.get('status') in ('PREPARED', 'APPLIED') or tx.get('status') == 'ROLLED_BACK' and tx['id'] == pending):
            ids.append(tx['id'])
    if len(ids) > 1: raise ValueError('ambiguous registration transaction')
    if not ids: return None
    txid = ids[0]
    matched = installer.read_tx(state / 'receipts' / (txid + '.json'))
    active = installer.read_tx(state / 'current.json') if (state / 'current.json').exists() else None
    orphan = matched['status'] == 'PREPARED' and active == matched['plan']['prior']
    if pending not in (None, txid) or (active and active['id'] != txid and pending != txid and not orphan):
        raise ValueError('registration transaction no longer current')
    return txid


def rollback_spec(spec, txid):
    if not isinstance(txid, str) or not re.fullmatch('[a-f0-9]{32}', txid): raise ValueError('invalid transaction')
    if 'python' not in spec:
        state = canonical(spec['registration_root']) / installer.STATE
        tx = installer.read_tx(state / 'receipts' / (txid + '.json'))
        spec = dict(spec, python=tx['plan']['spec']['python'])
    return spec


def rollback_plan(spec, txid, *, recovering=False):
    spec = rollback_spec(spec, txid)
    paths = validate_spec(spec, check_interpreter=False)
    state = state_path(paths); tx = installer.read_tx(state / 'receipts' / (txid + '.json'))
    if tx['id'] != txid or tx['plan']['spec'] != spec: raise ValueError('rollback scope mismatch')
    pending = installer.read_json(state / 'pending.json')['id'] if (state / 'pending.json').exists() else None
    active = installer.read_tx(state / 'current.json') if (state / 'current.json').exists() else None
    archive = tx['plan'].get('archive')
    terminal = tx['status'] == 'ROLLED_BACK'
    if not archive and terminal and pending is None: return {'status': 'NOOP', 'transaction': txid, 'plan_id': installer.digest(installer.encode(tx))}
    orphan = tx['status'] == 'PREPARED' and active == tx['plan']['prior']
    if pending not in (None, txid) or pending is None and not orphan and not (archive and terminal) and (active is None or active['id'] != txid):
        raise ValueError('not current/pending transaction')
    restoring = recovering or pending == txid or orphan
    if not restoring and not terminal and tx['plan']['prior']:
        prior = tx['plan']['prior']
        installer.approved_prior(paths['managed_root'], prior['spec']['python'], prior['python_signature'])
    archive_current = None
    current_signature = installer.signature(state / 'current.json')
    if archive:
        prior = tx['plan']['prior']
        if not re.fullmatch('[a-f0-9]{32}', prior['id']) or Path(archive['path']) != state / 'archive' / (prior['id'] + '.json'):
            raise ValueError('invalid registration archive path')
        raw = base64.b64decode(archive['bytes'], validate=True)
        if (installer.digest(raw) != archive['after']['sha256']
                or strict_json(raw) != {**prior, 'integrity': installer.digest(installer.encode(prior))}):
            raise ValueError('invalid registration archive backup')
        observation = archive_observation(archive, txid)
        if observation['staged'] and (tx['status'] != 'PREPARED' or tx['applied'] or active != prior):
            raise ValueError('unexpected archive staging after publication')
        archived = observation['archive']
        archive_current = archived
        if archived not in (None, archive['after']) or archived is None and (archive['before'] or tx['status'] == 'APPLIED'):
            raise ValueError('registration archive changed')
        expected_record = installed_record(tx['plan'], txid)
        allowed_records = (prior,) if terminal else (prior, expected_record)
        if active not in allowed_records or current_signature != (archive['after'] if active == prior else {'sha256': installer.digest(receipt_bytes(expected_record)), 'mode': 0o600}):
            raise ValueError('registration current changed')
        if not restoring and not trust.signature_matches(prior['python_signature'], trust.interpreter_signature(prior['spec']['python'])):
            raise ValueError('prior interpreter changed')
    elif not restoring:
        validate_spec(spec)  # Ordinary rollback retains the existing interpreter eligibility check.
    changed = {e['path'] for e in tx['plan']['changes']}
    for n, sig in tx['plan']['files'].items():
        if n not in changed and installer.signature(canonical(n)) != sig: raise ValueError('rollback unchanged target drift')
    for e in tx['plan']['changes']:
        permitted = (e['before'],) if terminal and archive else (e['before'], e['after'])
        now = installer.signature(canonical(e['path']))
        if now not in permitted: raise ValueError('rollback target drift: ' + Path(e['path']).name)
        if archive and archive_current is None and now == e['after']:
            raise ValueError('missing registration archive after settings publication')
        if archive and observation['staged'] and now != e['before']:
            raise ValueError('unexpected archive staging after settings publication')
        if e['before'] and installer.digest(base64.b64decode(tx['backups'][e['path']], validate=True)) != e['before']['sha256']:
            raise ValueError('rollback backup corrupt')
    data = {'transaction': txid, 'tx': tx, 'active': active, 'pending': pending, 'targets': target_baselines(spec, check_interpreter=False),
            **({'archive_current': archive_current, 'archive_staged': observation['staged'], 'current_signature': current_signature} if archive else {})}
    return {**data, 'status': 'NOOP' if terminal and pending is None else 'PLANNED', 'plan_id': installer.digest(installer.encode(data))}


def rollback(spec, txid, expected_plan, exclusive_window=False, *, recovering=False):
    if not exclusive_window: raise ValueError('exclusive writer window required')
    spec = rollback_spec(spec, txid)
    p = rollback_plan(spec, txid, recovering=recovering)
    if p['plan_id'] != expected_plan: raise ValueError('stale rollback plan')
    if p['status'] == 'NOOP': return {'status': 'NOOP', 'transaction': txid}
    paths = validate_spec(spec, check_interpreter=False); state = state_path(paths)
    with (installer.lock(paths['managed_root']) if os.path.lexists(paths['managed_root'] / installer.STATE / installer.HOST) else nullcontext()), installer.lock(paths['registration_root']):
        p = rollback_plan(spec, txid, recovering=recovering)
        if p['plan_id'] != expected_plan: raise ValueError('rollback changed before lock')
        tx = p['tx']; installer.atomic(state / 'pending.json', installer.encode({'id': txid}))
        if tx['plan'].get('archive'):
            archive = tx['plan']['archive']
            if archive_observation(archive, txid) != {'archive': p['archive_current'], 'staged': p['archive_staged']}:
                raise ValueError('registration archive changed after plan')
            if p['archive_staged']:
                stage = archive_stage(archive, txid)
                stage.unlink(); sync_archive(stage.parent)
        for name, signature in p['targets'].items():
            if installer.signature(Path(name)) != signature: raise ValueError('rollback target changed after plan')
        for e in reversed(tx['plan']['changes']):
            if p['targets'][e['path']] == e['after']:
                raw = base64.b64decode(tx['backups'][e['path']]) if e['before'] else None
                installer.guarded_write(Path(e['path']), e['after'], e['before'], raw)
        prior = tx['plan']['prior']
        if tx['plan'].get('archive'):
            archive = tx['plan']['archive']; path = state / 'current.json'
            if installer.signature(path) != p['current_signature']: raise ValueError('registration current changed')
            if p['current_signature'] != archive['after']:
                installer.guarded_write(path, p['current_signature'], archive['after'], base64.b64decode(archive['bytes']))
        elif prior: write_receipt(state / 'current.json', prior)
        elif (state / 'current.json').exists(): (state / 'current.json').unlink()
        tx['status'] = 'ROLLED_BACK'; write_receipt(state / 'receipts' / (txid + '.json'), tx); (state / 'pending.json').unlink()
        return {'status': 'ROLLED_BACK', 'transaction': txid}


def summary(p):
    return {k: v for k, v in p.items() if k in ['status', 'transaction', 'receipt', 'plan_id', 'kit_changed', 'native_delivery']} | {
        'changes': [{k: e[k] for k in ['path', 'before', 'after']} for e in p.get('changes', [])]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['plan', 'apply', 'verify', 'rollback-plan', 'rollback'], nargs='?', default='plan')
    parser.add_argument('--spec', required=True); parser.add_argument('--plan-id'); parser.add_argument('--transaction'); parser.add_argument('--exclusive-window', action='store_true')
    args = parser.parse_args(argv)
    try:
        spec = strict_json(dispatcher.private_file(args.spec, read=True))
        if args.action == 'plan': result = plan(spec)
        elif args.action == 'apply': result = apply(spec, args.plan_id, args.exclusive_window)
        elif args.action == 'verify': result = verify(spec)
        elif args.action == 'rollback-plan': result = rollback_plan(spec, args.transaction)
        else: result = rollback(spec, args.transaction, args.plan_id, args.exclusive_window)
        print(json.dumps(summary(result), indent=2)); return 0
    except Exception as exc:
        print(json.dumps({'status': 'BLOCKED', 'error': type(exc).__name__})); return 1


if __name__ == '__main__': sys.exit(main())
