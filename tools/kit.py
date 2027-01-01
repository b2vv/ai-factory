#!/usr/bin/env python3
"""Offline managed toolkit installer. No arguments that execute arbitrary commands."""
import argparse
import ctypes
import errno
from contextlib import contextmanager, redirect_stdout
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
sys.dont_write_bytecode = True  # Planning must not mutate candidate package inventories.
import tempfile
import uuid

STATE = '.ai-factory-state'
MAX = 2_000_000
RETIRED = ('scanners', 'storage')  # components that became a package of the same name with its own root
REMOVED = ('session-guard', 'session-guard-docker')  # components deleted from the kit: the native handoff
HANDOFF_DIRS = ('runtime/session-size/', 'runtime/session-size-docker/', 'runtime/legacy/session-size/')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True, indent=2) + '\n').encode()


def absolute(value):
    p = Path(value)
    if not p.is_absolute() or '..' in p.parts:
        raise ValueError('explicit canonical absolute path required')
    for q in (p, *p.parents):
        if q.is_symlink():
            raise ValueError('symlink refused')
    return p


def relative(name):
    if not isinstance(name, str) or not name or '\\' in name:
        raise ValueError('invalid release path')
    p = Path(name)
    if p.is_absolute() or '..' in p.parts or str(p) != name:
        raise ValueError('noncanonical release path')
    if any(x in (STATE, '.git', '.ssh', '.aws') or x.startswith('.env') or
           re.search(r'(?i)credential|\.pem$|\.key$', x) for x in p.parts):
        raise ValueError('sensitive/reserved release path')
    return p


def regular(p, *, mode=None):
    p = absolute(p)
    if not p.exists():
        return None
    s = p.stat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_size > MAX:
        raise ValueError('nonregular/hardlinked/oversized file refused')
    if mode is not None and stat.S_IMODE(s.st_mode) != mode:
        raise ValueError(f'{p.name} must have mode {mode:04o}')
    return p.read_bytes()


def signature(p):
    data = regular(p)
    return None if data is None else {'sha256': digest(data), 'mode': stat.S_IMODE(p.stat().st_mode)}


def read_json(p):
    data = regular(p)
    if data is None:
        raise ValueError('missing metadata')
    return json.loads(data)


def safe_root(root):
    root = absolute(root)
    # The managed root must be a dedicated child, never an existing host/config root.
    if root == Path(root.anchor) or root == Path.home() or root.name in ('.agents', '.claude', '.codex', '.cursor', 'skills'):
        raise ValueError('choose a dedicated toolkit directory')
    if root.exists() and not root.is_dir():
        raise ValueError('root is not a directory')
    return root


def package_step(name):
    return (f'component {name} is a package now: export it with tools/export_release.py --package {name}, then '
            f'tools/kit.py install --root <kit>-packages/{name} --package <export>')


def required_component(manifest):
    """The one component every install of this package includes; `core` when the manifest marks none."""
    marked = [name for name, entry in manifest['components'].items() if entry.get('required') is True]
    if len(marked) > 1: raise ValueError('invalid required components')
    return marked[0] if marked else 'core'


def payload(package, components):
    package = absolute(package)
    raw = regular(package / 'release-manifest.json')
    if raw is None: raise ValueError('missing release manifest')
    m = json.loads(raw)
    if m.get('schema_version') != 2: raise ValueError('unsupported release schema')
    names = m['components']
    selected_set = set(); visiting = set()
    def include(name):
        if name not in names:
            raise ValueError('component is a package now: ' + name if name in RETIRED else
                             'component was removed: ' + name if name in REMOVED else 'unknown component')
        if name in visiting: raise ValueError('component dependency cycle')
        if name in selected_set: return
        visiting.add(name)
        deps = names[name].get('dependencies', [])
        if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps): raise ValueError('invalid dependencies')
        for dependency in deps: include(dependency)
        visiting.remove(name); selected_set.add(name)
    for name in [required_component(m)] + list(components): include(name)
    selected = sorted(selected_set)
    files = {}; all_names = set()
    for e in m['files']:
        name = e['path']; relative(name)
        if name in all_names or e['component'] not in names: raise ValueError('duplicate/invalid component path')
        all_names.add(name)
        data = regular(package / name)
        if data is None or digest(data) != e['sha256']: raise ValueError('release hash mismatch')
        if e['component'] in selected: files[name] = data
    checks = regular(package / 'checksums.sha256')
    if checks is None: raise ValueError('missing checksums')
    declared = {}
    for line in checks.decode().splitlines():
        h, n = line.split('  ', 1); relative(n)
        if n in declared or not re.fullmatch('[a-f0-9]{64}',h): raise ValueError('invalid checksums')
        declared[n]=h
    expected = all_names | {'release-manifest.json'}
    if set(declared) != expected: raise ValueError('checksum inventory mismatch')
    actual = set()
    for base, dirs, names_on_disk in os.walk(package, followlinks=False):
        if Path(base)==package and '.git' in dirs:
            if (package/'.git').is_symlink(): raise ValueError('symlink in package')
            dirs.remove('.git')
        for name in dirs + names_on_disk:
            p=Path(base)/name
            if p.is_symlink(): raise ValueError('symlink in package')
            if Path(base) == package and name == '.git' and p.is_file():
                # A worktree gitfile is metadata, never a payload or a path to traverse.
                data = regular(p)
                if not re.fullmatch(rb'gitdir: [^\x00\r\n]+\n?', data):
                    raise ValueError('invalid root Git metadata file')
                continue
            if p.is_file(): actual.add(str(p.relative_to(package)))
    if actual != expected | {'checksums.sha256'}: raise ValueError('unlisted package file')
    for name,h in declared.items():
        if digest(regular(package/name)) != h: raise ValueError('checksum mismatch')
    files['release-manifest.json']=raw; files['checksums.sha256']=checks
    return m, files, selected


def current(root):
    p = root / STATE / 'installed.json'
    if not p.exists(): return {'files': {}, 'version': None, 'components': [], 'latest': None}
    obj = read_json(p)
    for name in obj['files']: relative(name)
    return obj


def write_tx(path, tx):
    clean = {k:v for k,v in tx.items() if k != 'integrity'}
    atomic(path, encode({**clean, 'integrity': digest(encode(clean))}))


def apply_writer(path, tx):
    # Recovery hashes encode(tx), so even the indentation and final newline must match.
    def fragment(value, indent):
        return encode(value)[:-1].replace(b'\n', b'\n' + indent)

    # During apply, plan, before and previously recorded creation evidence are immutable.
    fixed = {key: fragment(tx[key], b'  ') for key in ('plan', 'before')}
    records = {}

    def write():
        lines = []
        for key in sorted(tx):
            value = tx[key]
            if key in fixed:
                part = fixed[key]
            elif key == 'creations' and value:
                for name in value:
                    if name not in records:
                        records[name] = b'    ' + encode(name)[:-1] + b': ' + fragment(value[name], b'    ')
                part = b'{\n' + b',\n'.join(records[name] for name in sorted(value)) + b'\n  }'
            else:
                part = fragment(value, b'  ')
            lines.append(b'  ' + encode(key)[:-1] + b': ' + part)
        body = b'{\n' + b',\n'.join(lines) + b'\n}\n'
        pos = body.index(b'\n  "plan":') + 1
        integrity = b'  "integrity": "' + digest(body).encode() + b'",\n'
        atomic(path, body[:pos] + integrity + body[pos:])
    return write


def read_tx(path):
    obj = read_json(path)
    integrity = obj.pop('integrity', None)
    if integrity != digest(encode(obj)): raise ValueError('receipt integrity mismatch')
    return obj


def pending(root):
    p=root/STATE/'pending.json'
    return read_json(p)['id'] if p.exists() else None


def check_same_package(root, before, manifest):
    """One root holds one package: files the new release lacks are deleted, so another package would remove them all.

    The installed release manifest decides, not the component list: an old kit may have installed a component that is
    a package now."""
    name = 'release-manifest.json'
    if not before['files']: return
    if signature(root/name) != before['files'].get(name): raise ValueError('local edit or unmanaged collision: '+name)
    if required_component(read_json(root/name)) != required_component(manifest):
        raise ValueError('package belongs to another root')


def refuse_handoff_hooks(root, deleted, home=None):
    """A hook would fail on every event once the script it runs is gone, so the owner removes the hook first."""
    if not any(name.startswith(HANDOFF_DIRS) for name in deleted): return
    try:
        found = _sibling('projects').handoff_hooks(root, home)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise ValueError('handoff hooks unknown: ' + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)) from exc
    if found: raise ValueError('handoff hooks remain: ' + ', '.join(found))


def plan(package, root, components=()):
    root=safe_root(root); package=absolute(package)
    if root == package or root in package.parents or package in root.parents:
        raise ValueError('source and destination must not overlap')
    if pending(root): raise ValueError('unfinished transaction: rollback first')
    m, files, selected=payload(package,components); before=current(root)
    check_same_package(root, before, m)
    changes=[]
    for name in sorted(set(before['files']) | set(files)):
        p=absolute(root/relative(name)); old=before['files'].get(name); observed=signature(p)
        if observed != old: raise ValueError('local edit or unmanaged collision: '+name)
        for parent in p.parents:
            if parent == root: break
            if parent.exists() and not parent.is_dir(): raise ValueError('file in destination parent')
        new={'sha256':digest(files[name]),'mode':0o644} if name in files else None
        if old != new: changes.append({'path':name,'before':old,'after':new})
    refuse_handoff_hooks(root, [e['path'] for e in changes if e['after'] is None])
    codex_gate(root, files.get(CODEX_CATCHER))
    worker_gate(root, files.get(CAPTURE_WORKER))
    dashboard_gate(root, files.get(DASHBOARD_PUBLISHER))
    data={'root':str(root),'package':str(package),'release_sha256':digest(encode(m)),
          'version':m['version'],'components':selected,'before':before,'changes':changes,
          'files':{n:{'sha256':digest(b),'mode':0o644} for n,b in files.items()}}
    result = {'plan_id':digest(encode(data)),'status':'NOOP' if not changes else 'PLANNED',**data}
    if changes:
        receipt_bound(root, {'id': '0'*32, 'status': 'APPLYING', 'plan': result,
                             'applied': [], 'before': before, 'creations': {}})
    return result


def atomic(p, data, mode=0o600):
    p=absolute(p); p.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.kit-',dir=p.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data);f.flush();os.fsync(f.fileno());os.fchmod(f.fileno(),mode)
        os.replace(name,p)
        dfd=os.open(p.parent,os.O_RDONLY)
        try: os.fsync(dfd)
        finally:os.close(dfd)
    finally:
        if os.path.exists(name):os.unlink(name)


@contextmanager
def lock(root, *, name='lock'):
    root=safe_root(root);root.mkdir(parents=True,exist_ok=True)
    d=absolute(root/STATE); d.mkdir(mode=0o700,exist_ok=True)
    s=d.stat()
    if s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode)&0o077: raise ValueError('state directory must be private and owned')
    p=absolute(d/name);fd=os.open(p,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:os.close(fd)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def parent_chain(path):
    """Digest of every parent directory's (dev, inode): compact, so a deep root cannot bloat a receipt."""
    chain = []
    for parent in Path(path).parents:
        absolute(parent)
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('invalid creation parent')
        chain.append([info.st_dev, info.st_ino])
    return digest(encode(chain))


def object_identity(path, kind='file'):
    absolute(path.parent)
    info = path.lstat()
    evidence = {'dev': info.st_dev, 'ino': info.st_ino, 'uid': info.st_uid,
                'mode': stat.S_IMODE(info.st_mode)}
    if kind == 'file':
        evidence['sha256'] = digest(regular(path))
    elif kind == 'directory' and stat.S_ISDIR(info.st_mode):
        pass
    elif kind == 'symlink' and stat.S_ISLNK(info.st_mode):
        evidence['target'] = os.readlink(path)
    else:
        raise ValueError('unexpected creation object type')
    return evidence


def rename_exclusive(source, target):
    """Atomic no-replace rename on macOS and Linux; unsupported systems fail closed."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        rename = libc.renamex_np
        args = (os.fsencode(source), os.fsencode(target), 0x4)  # RENAME_EXCL
    elif sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        rename = libc.renameat2
        args = (-100, os.fsencode(source), -100, os.fsencode(target), 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, 'exclusive rename unavailable')
    if rename(*args) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def creation_state(path, record):
    """Validate both names before a replay or rollback changes either one."""
    path = Path(path)
    absolute(path.parent)
    stage = path.parent / record['stage']
    if Path(record['stage']).name != record['stage'] or stage == path or parent_chain(path) != record['parents']:
        raise ValueError('creation parent or stage changed')
    staged, published = os.path.lexists(stage), os.path.lexists(path)
    if staged and published:
        raise ValueError('creation destination already occupied')
    for candidate, exists in ((stage, staged), (path, published)):
        if exists and object_identity(candidate, record['type']) != record['identity']:
            raise ValueError('creation identity or content changed')
    return 'staged' if staged else 'published' if published else 'absent'


def creation_record(path, stage, kind='file', before=None):
    identity = object_identity(stage, kind)
    return {'type': kind, 'before': before, 'stage': stage.name,
            'parents': parent_chain(path), 'identity': identity}


def save_bootstrap_owned(root, path, record):
    """Persist a bootstrap-owned object's pre-publication evidence in private state."""
    state = absolute(safe_root(root) / STATE)
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = state.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('state directory must be private and owned')
    ledger = state / 'bootstrap-owned.json'
    raw = regular(ledger, mode=0o600)
    if raw is not None and ledger.stat().st_uid != os.getuid():
        raise ValueError('bootstrap ownership record must be owned')
    data = json.loads(raw) if raw is not None else {'schema': 1, 'objects': {}}
    if data.get('schema') != 1 or not isinstance(data.get('objects'), dict):
        raise ValueError('invalid bootstrap ownership record')
    data['objects'][str(absolute(path.parent) / path.name)] = record
    atomic(ledger, encode(data))


def create_new(path, desired, data, remember=None, record=None):
    """Publish a single-link file, recording its inode before publication."""
    path = absolute(path)
    if digest(data) != desired['sha256']:
        raise ValueError('invalid creation bytes')
    if record is not None:
        if record['type'] != 'file' or any(record['identity'][key] != value for key, value in desired.items()):
            raise ValueError('creation result changed')
        state = creation_state(path, record)
        if state == 'published':
            return
        if state == 'staged':
            rename_exclusive(path.parent / record['stage'], path)
            sync_directory(path.parent)
            if creation_state(path, record) != 'published':
                raise ValueError('post-write mismatch')
            return
    if os.path.lexists(path):
        raise ValueError('concurrent edit before create')
    path.parent.mkdir(parents=True, exist_ok=True)
    parents = parent_chain(path)
    stage = path.parent / ('.kit-' + uuid.uuid4().hex)
    fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as output:
        output.write(data)
        output.flush()
        os.fchmod(output.fileno(), desired['mode'])
        os.fsync(output.fileno())
        info = os.fstat(output.fileno())
    record = {'type': 'file', 'before': None, 'stage': stage.name, 'parents': parents,
              'identity': {'dev': info.st_dev, 'ino': info.st_ino, 'uid': info.st_uid,
                           'mode': desired['mode'], 'sha256': desired['sha256']}}
    if creation_state(path, record) != 'staged':
        raise ValueError('creation stage disappeared')
    sync_directory(path.parent)
    if remember is not None:
        remember(str(path), record)
    try:
        if creation_state(path, record) != 'staged':
            raise ValueError('creation stage disappeared')
        rename_exclusive(stage, path)
        sync_directory(path.parent)
        if creation_state(path, record) != 'published':
            raise ValueError('post-write mismatch')
    finally:
        if remember is None and os.path.lexists(stage) and parent_chain(path) == parents:
            if object_identity(stage) == record['identity']:
                stage.unlink(); sync_directory(path.parent)


def creation_rollback(tx, allowed=None):
    if allowed is not None and not tx.get('creations', {}).keys() <= allowed:
        raise ValueError('creation receipt scope changed')
    return {name: creation_state(Path(name), record)
            for name, record in tx.get('creations', {}).items()}


def remove_stages(tx):
    states = creation_rollback(tx)
    for name, state in states.items():
        if state == 'staged':
            path = Path(name)
            record = tx['creations'][name]
            if creation_state(path, record) != 'staged':
                raise ValueError('creation stage changed before cleanup')
            (path.parent / record['stage']).unlink()
            sync_directory(path.parent)


def require_created(tx, path):
    if 'creations' in tx:
        record = tx['creations'].get(str(path))
        if record is None or creation_state(path, record) != 'published':
            raise ValueError('unowned creation blocks rollback')


def restoration_state(path, record):
    """Validate the recorded stage and the expected input or restored destination."""
    path = Path(path); stage = path.parent / record['stage']
    if Path(record['stage']).name != record['stage'] or stage == path or parent_chain(path) != record['parents']:
        raise ValueError('restoration parent or stage changed')
    if os.path.lexists(stage):
        if object_identity(stage) != record['identity']:
            raise ValueError('restoration stage changed')
        before = object_identity(path) if os.path.lexists(path) else None
        if before != record['before']:
            raise ValueError('restoration destination changed')
        return 'staged'
    if not os.path.lexists(path) or object_identity(path) != record['identity']:
        raise ValueError('restoration destination changed')
    return 'published'


def resume_restoration(path, record):
    path = Path(path)
    if restoration_state(path, record) == 'staged':
        stage = path.parent / record['stage']
        if record['before'] is None:
            rename_exclusive(stage, path)
        else:
            os.replace(stage, path)
        sync_directory(path.parent)
    if restoration_state(path, record) != 'published':
        raise ValueError('restoration publication mismatch')


def adopt_restoration(record, path, restored):
    """Adopt only the inode recorded before a verified restoring rename."""
    if record['type'] != 'file' or restoration_state(path, restored) != 'published':
        raise ValueError('restoration incomplete')
    if record['identity'] == restored['identity']:
        return False
    record['identity'] = dict(restored['identity']); record['stage'] = restored['stage']
    return True


def restoration_log(tx, save):
    """Callback for guarded_write: persist a restoring file's evidence before publication."""
    log = tx.setdefault('restorations', {})
    def note(name, record):
        if name in log:
            raise ValueError('restoration already recorded')
        log[name] = record
        save(tx)
    return note


def guarded_write(path, expected, desired, data, remember=None, restored=None):
    """remember(name, record) sees a new file's evidence and restored(name, record) a replacement's,
    each before the publishing rename."""
    path=absolute(path)
    if signature(path) != expected: raise ValueError('concurrent edit: '+path.name)
    if desired is None:
        path.unlink()
        sync_directory(path.parent)
        return
    if digest(data) != desired['sha256']: raise ValueError('invalid replacement bytes')
    if expected is None:
        create_new(path, desired, data, remember)
        return
    path.parent.mkdir(parents=True,exist_ok=True)
    parents = parent_chain(path) if restored is not None else None
    fd,temp=tempfile.mkstemp(prefix='.kit-',dir=path.parent)
    recorded = False
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data);f.flush();os.fsync(f.fileno());os.fchmod(f.fileno(),desired['mode'])
            info=os.fstat(f.fileno())
        if signature(path) != expected: raise ValueError('concurrent edit before replace')
        if restored is not None:
            record = {'type': 'file', 'before': object_identity(path), 'parents': parents,
                      'stage': Path(temp).name, 'identity': {
                          'dev': info.st_dev, 'ino': info.st_ino, 'uid': info.st_uid,
                          'mode': desired['mode'], 'sha256': desired['sha256']}}
            sync_directory(path.parent)
            recorded = True
            restored(str(path), record)
            resume_restoration(path, record)
        else:
            os.replace(temp,path)  # guarded, coordinated writer window required
        if signature(path) != desired: raise ValueError('post-write mismatch')
        sync_directory(path.parent)
    finally:
        if not recorded and os.path.exists(temp):os.unlink(temp)


def instruction_barrier(root):
    """Registered instructions require the outer transaction, never a CLI bypass."""
    root = safe_root(root)
    state = root / STATE
    if any((state / name).exists() for name in ('instruction-registration.json', 'instruction-update-pending.json')):
        context = globals().get('_instruction_context')
        pending_path = state / 'instruction-update-pending.json'
        if (not isinstance(context, tuple) or len(context) != 2 or context[0] != str(root)
                or not pending_path.exists() or read_json(pending_path) != {'id': context[1]}):
            raise ValueError('registered instructions require owned outer update/rollback')


WIDEST = {'dev': 2**64-1, 'ino': 2**64-1, 'uid': 2**32-1, 'mode': 0o7777, 'sha256': '0'*64}


def widest_record(before):
    """The largest creation or restoration record a receipt can hold for one file (sizing only)."""
    return {'type': 'file', 'before': before, 'stage': '.kit-' + '0'*32, 'parents': '0'*64, 'identity': WIDEST}


def within_reader(receipt):
    if len(encode({**receipt, 'integrity': '0'*64})) > MAX:
        raise ValueError('receipt would exceed the reader limit')


def receipt_bound(root, tx):
    """Refuse before any write when the largest receipt this transaction can reach exceeds the reader limit.
    A previous-format receipt without creation evidence gains only restorations."""
    changes = tx['plan']['changes']
    largest = dict(tx, status='ROLLED_BACK', applied=[e['path'] for e in changes],
                   restorations={str(root/e['path']): widest_record(WIDEST if e['after'] else None)
                                 for e in changes if e['before'] is not None})
    if 'creations' in tx:
        largest['creations'] = {str(root/e['path']): widest_record(None) for e in changes if e['before'] is None}
    within_reader(largest)


def terminal_bound(root, tx, changes):
    """Refuse before any write when the final ROLLED_BACK receipt would exceed the reader limit, also with no
    remaining changes. Only restorations still to be written are charged."""
    log = dict(tx.get('restorations', {}))
    for e in changes:
        name = str(root/e['path'])
        if e['before'] is not None and name not in log:
            log[name] = widest_record(WIDEST if e['after'] else None)
    final = dict(tx, status='ROLLED_BACK')
    if log: final['restorations'] = log
    within_reader(final)


def lineage(root, tx):
    """Earlier receipts of the installed chain, newest first, each with its path."""
    chain, seen, rid = [], set(), tx['before'].get('latest')
    while rid:
        if not re.fullmatch('[a-f0-9]{32}', rid) or rid in seen: raise ValueError('invalid transaction id')
        seen.add(rid); txn = root/STATE/'receipts'/(rid+'.json'); prior = read_tx(txn)
        chain.append((txn, prior)); rid = prior['before'].get('latest')
    return chain


def creator(root, chain, name):
    """The receipt whose own creation made the bytes a rollback restores at name, if it recorded one."""
    for txn, prior in chain:
        change = next((e for e in prior['plan']['changes'] if e['path'] == name), None)
        if change is not None:
            record = prior.get('creations', {}).get(str(root/name))
            return (txn, prior, record) if change['before'] is None and record is not None else None
    return None


def apply(package, root, components, expected_plan):
    instruction_barrier(root)
    # Validate without writes first. A later locked recheck protects against stale plans.
    pre=plan(package,root,components)
    if pre['plan_id']!=expected_plan:raise ValueError('stale or wrong plan')
    if pre['status']=='NOOP':return {'status':'NOOP','plan_id':expected_plan}
    txid=uuid.uuid4().hex
    root=Path(root)
    with lock(root):
        p=plan(package,root,components)
        if p['plan_id']!=expected_plan:raise ValueError('plan changed before lock')
        _,files,_=payload(package,components)
        state=root/STATE
        tx={'id':txid,'status':'APPLYING','plan':p,'applied':[],'before':p['before'],'creations':{}}
        txn=state/'receipts'/str(txid+'.json');objdir=state/'objects';objdir.mkdir(mode=0o700,exist_ok=True)
        (state/'receipts').mkdir(mode=0o700,exist_ok=True)
        # Back up all changed originals before any payload write.
        for e in p['changes']:
            if e['before']:
                b=regular(root/e['path'])
                if digest(b)!=e['before']['sha256']:raise ValueError('baseline changed')
                target=objdir/e['before']['sha256']
                if target.exists():
                    if digest(regular(target))!=target.name:raise ValueError('corrupt backup')
                else:atomic(target,b)
        write_tx(txn,tx);atomic(state/'pending.json',encode({'id':txid}))
        write_progress = apply_writer(txn, tx)
        def remember(name, evidence):
            tx['creations'][name] = evidence
            write_progress()
        for e in p['changes']:
            guarded_write(root/e['path'],e['before'],e['after'],files.get(e['path']), remember)
            tx['applied'].append(e['path']);write_progress()
        installed={'files':p['files'],'version':p['version'],'components':p['components'],'latest':txid}
        atomic(state/'installed.json',encode(installed))
        tx['status']='APPLIED';write_tx(txn,tx);(state/'pending.json').unlink()
        return {'status':'APPLIED','transaction':txid,'receipt':str(txn),'plan_id':expected_plan}


CAPTURE_DISPATCHER = 'runtime/storage/deploy/capture-bridge/claude_capture_dispatcher.py'
READS_ENDPOINT = re.compile(rb'^ARCHIVE_ENDPOINT_API = 1$', re.M)
OLD_ENDPOINT = 'http://127.0.0.1:8780'
CODEX_CATCHER = 'runtime/storage/deploy/codex-capture/codex_capture_catcher.py'
CAPTURE_WORKER = 'runtime/storage/deploy/capture-bridge/capture_worker.py'
ROUTES_BY_GIT = re.compile(rb'^CODEX_GIT_ROUTING_API = 1$', re.M)


def routes_by_git(catcher):
    """Whether these bytes (None: no file) are a catcher that understands the mapping the kit generates."""
    return catcher is not None and ROUTES_BY_GIT.search(catcher) is not None


def codex_gate(root, catcher):
    """Refuse a change that leaves this catcher while the kit's own Codex hooks are registered: an older one ignores the
    routing key and captures nested foreign repositories, and without a file the hooks fail on every event."""
    if os.path.lexists(root/STATE/'codex-capture.json') and not routes_by_git(catcher):
        raise ValueError('codex capture blocks this change')


DASHBOARD_PUBLISHER = 'tools/project_dashboard.py'
BINARY_PUBLISHER = re.compile(rb'^DASHBOARD_BINARY_API = 2$', re.M)


def dashboard_gate(root, publisher):
    if publisher is not None and BINARY_PUBLISHER.search(publisher):
        return
    raw = regular(root / STATE / 'dashboard.json')
    if raw is None: return
    config = json.loads(raw)
    if not isinstance(config, dict): raise ValueError('invalid dashboard configuration')
    if config.get('schema') == 2:
        raise ValueError('dashboard blocks this change')


def worker_gate(root, worker):
    """Refuse a change that leaves no capture_worker.py (None) while the supervisor of this home starts it: it would fail forever."""
    if worker is None and os.path.lexists(root/STATE/'workers.json'):
        raise ValueError('capture worker blocks this change')


def completed(root, tx):
    """An applied update, with no transaction of any kind under way."""
    return tx['status'] == 'APPLIED' and not any((root/STATE/name).exists() for name in
        ('pending.json', 'capture-update-pending.json', 'instruction-update-pending.json'))


def endpoint_gate(root, tx):
    """Refuse to undo a completed update when capture would silently change its destination.

    A dispatcher without the ARCHIVE_ENDPOINT_API line posts to port 8780 whatever archive.json says. Recovery
    of any pending transaction passes: every rollback writes its marker before it restores a file."""
    state = root/STATE
    if not completed(root, tx): return
    entry = next((e for e in tx['plan']['changes'] if e['path'] == CAPTURE_DISPATCHER), None)
    if entry is None or entry['before'] is None: return
    restored = regular(state/'objects'/entry['before']['sha256'])
    if restored is None or READS_ENDPOINT.search(restored): return  # a missing backup is refused by the plan itself
    if not os.path.lexists(state/'archive.json') or not (state/'capture-registration.json').exists(): return
    try:
        if read_json(state/'archive.json')['endpoint'] == OLD_ENDPOINT: return
    except (ValueError, KeyError, TypeError): pass  # unreadable: 8780 is not proven
    try:
        listed = state/'projects.json'
        captured = (read_json(listed)['routes'] if listed.exists()
                    else read_json(state/'capture-registration.json')['spec']['projects'])
    except (ValueError, KeyError, TypeError): captured = True
    if captured: raise ValueError('archive endpoint blocks rollback')


def rollback_plan(root, txid, *, keeps_capture=True):
    """keeps_capture=False: the same outer transaction also removes the capture registration."""
    root=safe_root(root)
    if not re.fullmatch('[a-f0-9]{32}',txid):raise ValueError('invalid transaction id')
    tx=read_tx(root/STATE/'receipts'/(txid+'.json'))
    if tx['id']!=txid or tx['plan']['root']!=str(root):raise ValueError('receipt/root mismatch')
    if tx['status']=='ROLLED_BACK':return {'status':'NOOP','transaction':txid,'changes':[]}
    if txid not in (current(root)['latest'],pending(root)):raise ValueError('rollback must target latest/pending transaction')
    if keeps_capture: endpoint_gate(root, tx)
    dashboard = next((e for e in tx['plan']['changes'] if e['path'] == DASHBOARD_PUBLISHER), None)
    if dashboard is not None and completed(root, tx):
        dashboard_gate(root, regular(root/STATE/'objects'/dashboard['before']['sha256']) if dashboard['before'] else None)
    codex = next((e for e in tx['plan']['changes'] if e['path'] == CODEX_CATCHER), None)
    if codex is not None and completed(root, tx):
        codex_gate(root, regular(root/STATE/'objects'/codex['before']['sha256']) if codex['before'] else None)
    if completed(root, tx) and any(e['path'] == CAPTURE_WORKER and e['before'] is None for e in tx['plan']['changes']):
        worker_gate(root, None)
    allowed = {str(root/relative(e['path'])) for e in tx['plan']['changes'] if e['before'] is None}
    stages = creation_rollback(tx, allowed)
    restorations = {name: restoration_state(name, record) for name, record in tx.get('restorations', {}).items()}
    changes=[]
    for e in reversed(tx['plan']['changes']):
        relative(e['path']);now=signature(root/e['path'])
        if now==e['before']:continue  # never written or already restored after interruption
        if now!=e['after']:raise ValueError('concurrent change blocks rollback: '+e['path'])
        if e['before'] is None:
            require_created(tx, root/e['path'])
        if e['before']:
            b=regular(root/STATE/'objects'/e['before']['sha256'])
            if b is None or digest(b)!=e['before']['sha256']:raise ValueError('missing/corrupt backup')
        changes.append(e)
    if changes: receipt_bound(root, tx)  # a receipt issued without this bound must not outgrow the reader
    terminal_bound(root, tx, changes)
    result={'status':'PLANNED','transaction':txid,'changes':changes,'before':tx['before'],'creations':stages,'restorations':restorations}
    result['plan_id']=digest(encode(result));return result


def rollback(root,txid,expected_plan):
    instruction_barrier(root)
    pre=rollback_plan(root,txid)
    if pre['status']=='NOOP':
        if pending(root)==txid:
            with lock(root):
                tx=read_tx(Path(root)/STATE/'receipts'/(txid+'.json'))
                if current(root)!=tx['before']:raise ValueError('rollback state mismatch')
                (Path(root)/STATE/'pending.json').unlink()
        return pre
    if pre['plan_id']!=expected_plan:raise ValueError('stale rollback plan')
    with lock(root):
        p=rollback_plan(root,txid)
        if p.get('plan_id')!=expected_plan:raise ValueError('rollback state changed')
        root=Path(root);state=root/STATE
        atomic(state/'pending.json',encode({'id':txid}))
        txn=state/'receipts'/(txid+'.json');tx=read_tx(txn)
        remove_stages(tx)
        # Only restorations are adopted; pure additions need no earlier receipt.
        chain=lineage(root,tx) if tx.get('restorations') or any(e['before'] for e in p['changes']) else []
        note=restoration_log(tx,lambda t:write_tx(txn,t))
        for e in p['changes']:
            if e['before'] is None:
                require_created(tx, root/e['path'])
            data=regular(state/'objects'/e['before']['sha256']) if e['before'] else None
            # Every restoring stage is logged before publication; adoption below stays conditional.
            hook=note if e['before'] else None
            path = root/e['path']
            record = tx.get('restorations', {}).get(str(path))
            if record is not None:
                resume_restoration(path, record)
            else:
                guarded_write(path,e['after'],e['before'],data,hook,hook)
        for name,restored in tx.get('restorations',{}).items():  # also finishes an interrupted run
            owner=creator(root,chain,str(Path(name).relative_to(root)))
            if owner and adopt_restoration(owner[2],name,restored):write_tx(owner[0],owner[1])
        atomic(state/'installed.json',encode(p['before']))
        txn=state/'receipts'/(txid+'.json');tx=read_tx(txn);tx['status']='ROLLED_BACK';write_tx(txn,tx)
        if pending(root)==txid:(state/'pending.json').unlink()
        return {'status':'ROLLED_BACK','transaction':txid}


def recovery_state(root, history=None):
    """Read-only recovery assessment. Never writes, creates or mutates anything."""
    root = safe_root(root)
    state_dir = root / STATE
    if not state_dir.is_dir():
        return {'state': 'CLEAN', 'id': None, 'receipts': {}, 'paths': [],
                'unproven': [], 'plans': {}}
    rel = lambda p: str(Path(p).relative_to(root))
    receipts = {}
    txs = {}
    plans = {}
    paths = [rel(state_dir)]
    unproven = []

    def owned(p, kind):
        # kind 'dir' or 'file'. True only for a real (not symlink) object of
        # that kind owned by os.getuid(), not writable by group or others;
        # files must also have st_nlink == 1.
        try:
            st = os.lstat(p)
        except OSError:
            return False
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o022:
            return False
        if kind == 'dir':
            return stat.S_ISDIR(st.st_mode)
        return stat.S_ISREG(st.st_mode) and st.st_nlink == 1

    def ambiguous():
        return {'state': 'AMBIGUOUS', 'id': None, 'receipts': receipts,
                'paths': [], 'unproven': sorted(set(unproven)), 'plans': plans}

    if not owned(state_dir, 'dir'):
        return ambiguous()

    lock = state_dir / 'lock'
    if os.path.lexists(lock):
        paths.append(rel(lock))
        try:
            if not owned(lock, 'file') or os.lstat(lock).st_size != 0:
                return ambiguous()
        except OSError:
            return ambiguous()

    rdir = state_dir / 'receipts'
    if os.path.lexists(rdir):
        paths.append(rel(rdir))
        if not owned(rdir, 'dir'):
            return ambiguous()
        try:
            for entry in sorted(rdir.iterdir()):
                if entry.name.startswith('.kit-'):
                    unproven.append(rel(entry))
                elif re.fullmatch(r'[a-f0-9]{32}\.json', entry.name):
                    if not owned(entry, 'file'):
                        return ambiguous()
                    tx = read_tx(entry)
                    if tx.get('id') != entry.name[:-5] or tx['plan']['root'] != str(root):
                        return ambiguous()
                    receipts[tx['id']] = tx['status']
                    txs[tx['id']] = tx
                    plans[tx['id']] = tx['plan'].get('plan_id')
                    paths.append(rel(entry))
                else:
                    return ambiguous()
        except (OSError, ValueError, KeyError, TypeError):
            return ambiguous()

    objects = state_dir / 'objects'
    if os.path.lexists(objects):
        paths.append(rel(objects))
        if not owned(objects, 'dir'):
            return ambiguous()
        try:
            for entry in sorted(objects.iterdir()):
                if re.fullmatch(r'[a-f0-9]{64}', entry.name):
                    if not owned(entry, 'file'):
                        return ambiguous()
                    data = regular(entry)  # bounded read, as at backup time
                    if data is None or digest(data) != entry.name:
                        return ambiguous()
                    paths.append(rel(entry))
                elif entry.name.startswith('.kit-'):
                    unproven.append(rel(entry))
                else:
                    return ambiguous()
        except (OSError, ValueError):
            return ambiguous()

    for name in ('pending.json', 'installed.json'):
        if os.path.lexists(state_dir / name):
            paths.append(rel(state_dir / name))
            if not owned(state_dir / name, 'file'):
                return ambiguous()
    try:
        for entry in sorted(state_dir.iterdir()):
            if entry.name.startswith('.kit-'):
                unproven.append(rel(entry))
    except OSError:
        return ambiguous()

    def payload_paths(tx, judged):
        # judged=True: existing change paths must carry a receipt-consistent signature.
        seen_dirs = set()
        for e in tx['plan']['changes']:
            p = root / e['path']
            if judged and os.path.lexists(p):
                if signature(p) in (e['before'], e['after']):
                    paths.append(rel(p))
                else:
                    unproven.append(rel(p))
            parent = p.parent
            while parent != root and parent != parent.parent:
                if os.path.isdir(parent) and not os.path.islink(parent):
                    paths.append(rel(parent))
                parent = parent.parent
            pdir = p.parent
            if pdir not in seen_dirs and os.path.isdir(pdir) and not os.path.islink(pdir):
                seen_dirs.add(pdir)
                recorded_stages = set(
                    Path(rec['stage']).name
                    for nm, rec in tx.get('creations', {}).items()
                    if Path(nm).parent == pdir
                ) | set(
                    Path(rec['stage']).name
                    for nm, rec in tx.get('restorations', {}).items()
                    if Path(nm).parent == pdir
                )
                for entry in os.listdir(pdir):
                    if entry.startswith('.kit-') and entry not in recorded_stages:
                        unproven.append(rel(pdir / entry))
        for name, record in tx.get('creations', {}).items():
            stage = Path(name).parent / record['stage']
            if os.path.lexists(stage):
                try:
                    staged = creation_state(Path(name), record) == 'staged'
                except ValueError:
                    staged = False
                if staged:
                    paths.append(rel(stage))
                else:
                    unproven.append(rel(stage))
        for name, record in tx.get('restorations', {}).items():
            stage = Path(name).parent / record['stage']
            if os.path.lexists(stage):
                try:
                    staged = restoration_state(Path(name), record) == 'staged'
                except ValueError:
                    staged = False
                if staged:
                    paths.append(rel(stage))
                else:
                    unproven.append(rel(stage))

    def finish(state, txid):
        return {'state': state, 'id': txid, 'receipts': receipts,
                'paths': sorted(set(paths)), 'unproven': sorted(set(unproven)), 'plans': plans}

    try:
        pend = pending(root)
        cur = current(root)
        if pend is not None:
            if pend not in txs:
                return ambiguous()
            payload_paths(txs[pend], True)
            return finish('PENDING', pend)
        applying = [i for i, s in receipts.items() if s == 'APPLYING']
        if any(txs[i].get('applied') or txs[i].get('creations') for i in applying):
            return ambiguous()  # progress without a pending marker cannot happen
        if cur['latest'] and receipts.get(cur['latest']) == 'APPLIED':
            # Receipts written before their marker, with no progress, stay as history.
            return finish('COMMITTED', cur['latest'])
        applying_new = [i for i in applying if history is not None and i not in history]
        if len(applying_new) > 1:
            return ambiguous()
        if len(applying_new) == 1:
            i = applying_new[0]
            payload_paths(txs[i], True)
            return finish('UNREFERENCED', i)
        if applying and not cur['files'] and not any(s == 'ROLLED_BACK' for s in receipts.values()):
            # Every APPLYING receipt was already seen by an earlier attempt: unreferenced, no id.
            # Without a history the sole receipt is the unreferenced one.
            return finish('UNREFERENCED', applying[0] if history is None and len(applying) == 1 else None)
        rolled = [i for i, s in receipts.items() if s == 'ROLLED_BACK']
        if not cur['files'] and receipts and all(s == 'ROLLED_BACK' or i in applying for i, s in receipts.items()) and rolled:
            rolled_new = [i for i in rolled if history is None or i not in history]
            rid = rolled_new[0] if len(rolled_new) == 1 else (rolled[0] if len(rolled) == 1 else None)
            for i in rolled:
                payload_paths(txs[i], False)
            return finish('ROLLED_BACK', rid)
        if not receipts and not cur['files']:
            return finish('CLEAN', None)
        return ambiguous()
    except (OSError, ValueError, KeyError, TypeError):
        return ambiguous()


def blocked_reason(exc):
    # Specific, actionable category WITHOUT echoing any path, name or file content.
    if isinstance(exc, json.JSONDecodeError):
        return 'MALFORMED_JSON: a manifest, checksum or receipt file is not valid JSON.'
    if isinstance(exc, OSError):
        return 'IO_ERROR: a filesystem operation failed; inspect the receipt and permissions, do not force.'
    if isinstance(exc, (KeyError, TypeError)):
        return 'MALFORMED_METADATA: required manifest/receipt fields are missing or the wrong type.'
    msg = str(exc)
    if msg == 'capture recovery package changed':
        return ('CAPTURE_PACKAGE_CHANGED: in an exclusive window, restore the original verified export for this update '
                'at plan.package from the capture receipt and re-plan rollback. The rollback preview verifies the export. '
                'plan.release_sha256 hashes the re-encoded manifest, not the file on disk.')
    if msg == 'uncertain delegated transaction; manual reconciliation required':
        return ('DELEGATION_UNCERTAIN: rollback could not establish which child update started. Nothing was changed. '
                'Compare the instruction receipt with the kit or capture receipts, pending markers and installed files '
                'before retrying. Keep the markers in place.')
    if msg.startswith('interpreter changed'):
        return 'interpreter changed; use kit.py python set'
    if msg.startswith('interpreter differs'):
        return 'interpreter differs from host.json; use kit.py python set'
    # A hand-edited instruction target: re-emit only a strictly matched suffix (position, fixed recipe name, hash prefixes).
    if re.fullmatch('(rollback target drift|capture rollback target changed|newer dependency update blocks rollback): settings[.]json', msg):
        return ('SETTINGS_EDITED: ~/.claude/settings.json is not as this transaction left it, so it cannot be rolled back. '
                'If the dashboard reminder changed it, first run `kit.py project dashboard --no-reminder --apply`. Keep your '
                'edit aside, put the file back to the bytes the transaction left, roll back, then make the edit again '
                '(docs/managed-capture.md).')
    edited = 'instruction user edit blocks rollback'
    if msg.startswith(edited):
        reason = ('INSTRUCTION_TARGET_EDITED: a managed instruction target differs from both recorded states; '
                  'put it back to the expected bytes (docs/reference/managed-kit-connections/edits.md), then re-plan.')
        m = re.fullmatch(edited + r': (target \d+ recipe [a-z0-9-]+ sha256 (?:[0-9a-f]{12}|none) expected '
                         r'(?:[0-9a-f]{12}|none)(?: or (?:[0-9a-f]{12}|none))?)', msg)
        return reason + (' ' + m.group(1) if m else '')
    m = re.fullmatch(r'component is a package now: ([a-z0-9-]{1,64})', msg)
    if m:
        return 'COMPONENT_IS_A_PACKAGE: ' + package_step(m.group(1)) + '; run this command without that --component.'
    m = re.fullmatch(r'component was removed: ([a-z0-9-]{1,64})', msg)
    if m:
        return (f'COMPONENT_REMOVED: component {m.group(1)} was removed from the kit together with the native handoff '
                '(docs/reference/managed-kit-connections/handoff.md); run this command without that --component.')
    # Our own words about hook files: the owner needs their exact paths, never a command from them.
    if msg.startswith('handoff hooks remain: '):
        return ('HANDOFF_HOOKS_REMAIN: hooks in ' + msg.split(': ', 1)[1] + ' still run the native handoff of this kit, which this '
                'release removed; they would fail on every event. Nothing was changed. Remove each hook there whose command names '
                'session-size, then repeat the command (docs/reference/managed-kit-connections/handoff.md, "The removed native handoff").')
    if msg.startswith('handoff hooks unknown: '):
        return ('HANDOFF_HOOKS_UNKNOWN: this release has no native handoff, and whether a hook still runs its scripts cannot be '
                'read. Nothing was changed. ' + msg.split(': ', 1)[1])
    drift = 'owned seed drift'
    if msg.startswith(drift):
        m = re.fullmatch(drift + r': (recipe seed-[a-z]+-entry sha256 (?:[0-9a-f]{12}|none) expected [0-9a-f]{12})', msg)
        return ('SEED_TARGET_CHANGED: a seeded global instruction entry is missing or edited; restore the generated '
                'bytes or roll back the registration, then re-plan.' + (' ' + m.group(1) if m else ''))
    if msg == 'archive endpoint blocks rollback':
        return ('ARCHIVE_ENDPOINT_BLOCKS_ROLLBACK: capture is on and archive.json does not record port 8780, but the release to '
                'restore posts captured turns to 127.0.0.1:8780 only. Nothing was changed. Keep this release, or first let the '
                'queues empty and then either turn capture off for every project (`kit.py project install --no-capture`, or '
                '`kit.py project remove` where the kit manages the archive access), or serve the archive on 127.0.0.1:8780 and '
                'record it with `kit.py project archive --endpoint http://127.0.0.1:8780`; then roll back.')
    if msg == 'dashboard blocks this change':
        return ('DASHBOARD_BLOCKS_THIS_CHANGE: the target kit cannot publish with dashboard schema 2. '
                'Keep a compatible release or run `kit.py project dashboard --remove --apply` first. '
                'Remove the container and dashboard folder by hand if retiring them.')
    if msg == 'codex capture blocks this change':
        return ('CODEX_CAPTURE_BLOCKS_THIS_CHANGE: the Codex capture hooks of this kit are registered, but the release or the components to '
                'install have no catcher that selects a project by its Git root. Nothing was changed. Keep this release with its '
                'codex-capture component, or first turn Codex capture off with `kit.py project codex --disable --all`; then repeat.')
    if msg == 'capture worker blocks this change':
        return ('CAPTURE_WORKER_BLOCKS_THIS_CHANGE: the capture worker of this kit is installed, but the release or the components to install '
                'have no capture_worker.py, so it could not start any more. Nothing was changed. Keep this release with its capture-bridge '
                'component, or first remove the worker with `kit.py project worker --remove --apply`; then repeat.')
    bound = 'home already bound to another managed root'
    if msg.startswith(bound):
        # The one path echoed: the existing kit root, only when it is a plain absolute path.
        m = re.fullmatch(re.escape(bound) + r': (/[A-Za-z0-9._ /-]{1,512})', msg)
        return ('HOME_BOUND_TO_ANOTHER_KIT: the global kit for this home is installed at ' + (m.group(1) if m else 'another directory')
                + '; run install/update from that kit. A kit is not moved: for another home or computer, clone the repository, '
                  'install a new kit there and connect the projects to it.')
    groups = [
        (('explicit canonical absolute path required', 'symlink refused', 'noncanonical release path',
          'invalid release path', 'sensitive/reserved release path', 'choose a dedicated toolkit directory',
          'root is not a directory', 'source and destination must not overlap', 'file in destination parent'),
         'UNSAFE_OR_INVALID_PATH: a path is non-canonical, a symlink, reserved, or source/destination overlap; fix the path, do not weaken the guard.'),
        (('initial unpinned install requires a fresh root',),
         'Initial unpinned install requires a fresh root.'),
        (('package belongs to another root',),
         'WRONG_ROOT: the installation at --root belongs to another package; each package has its own root, check --root and --package.'),
        (('stale or wrong plan', 'plan changed before lock', 'plan never executes', 'stale rollback plan',
          'rollback state changed', 'plan id and exclusive writer window required'),
         'STALE_OR_MISSING_PLAN: recompute the plan and re-run with the fresh --plan-id and --exclusive-window.'),
        (('instruction update cannot change capture configuration',),
         'CAPTURE_CHANGE_REFUSED: with registered instructions only a first capture registration (--capture-spec) or an interpreter '
         'rebuild is admitted. A first registration needs an unchanged kit payload and instruction targets, a project list without '
         'captured projects, the same home, no earlier registration, and a specification with "projects": [] and no "retire".'),
        (('settings.json already has a capture dispatcher hook',),
         'CAPTURE_HOOK_EXISTS: a hook in ~/.claude/settings.json already runs a capture dispatcher; a second one would capture every '
         'turn twice. Remove that hook, or keep it and do not register.'),
        (('capture rebuild needs a captured project',),
         'CAPTURE_REBUILD_NEEDS_A_PROJECT: no project is captured yet. Turn capture on for one project first (`kit.py project capture '
         '--enable`) and then rebuild, or roll the first registration back and register again.'),
        (('captured projects block rollback of the first capture registration',),
         'CAPTURED_PROJECTS_BLOCK_ROLLBACK: listed projects still use this capture registration; `kit.py project remove` them first.'),
        (('unfinished instruction update',),
         'UNFINISHED_INSTRUCTION_UPDATE: an instruction transaction did not finish; roll it back first (`kit.py rollback --transaction`: '
         'the id is the name of its receipt in .ai-factory-state/instruction-updates).'),
        (('unfinished transaction: rollback first',),
         'UNFINISHED_TRANSACTION: a previous transaction did not finish; roll it back before planning again.'),
        (('local edit or unmanaged collision',),
         'LOCAL_EDIT_COLLISION: a managed file was modified or an unmanaged file is in the way; reconcile it before install/update.'),
        (('concurrent edit', 'concurrent change blocks rollback', 'post-write mismatch', 'invalid replacement bytes',
          'baseline changed', 'corrupt backup', 'missing/corrupt backup', 'creation parent or stage changed',
          'creation destination already occupied', 'creation identity or content changed', 'unowned creation blocks rollback'),
         'CONCURRENT_OR_CORRUPT_STATE: files changed under the operation or a backup is missing/corrupt; do not force, inspect the receipt.'),
        (('use update for managed installation',),
         'ALREADY_INSTALLED: this root already has a managed install; use "update" instead of "install".'),
        (('use install for new destination',),
         'NOT_INSTALLED: this root has no managed install yet; use "install" instead of "update".'),
        (('transaction required', 'invalid transaction id', 'receipt/root mismatch',
          'rollback must target latest/pending transaction', 'rollback state mismatch', 'receipt integrity mismatch'),
         'INVALID_TRANSACTION: the transaction id/receipt does not match this root or is not the latest/pending one.'),
        (('state directory must be private and owned',),
         'STATE_PERMISSIONS: the .ai-factory-state directory must be private (0700) and owned by the current user.'),
        (('missing release manifest', 'unsupported release schema', 'unknown component', 'component dependency cycle',
          'invalid dependencies', 'invalid required components', 'duplicate/invalid component path', 'release hash mismatch', 'missing checksums',
          'invalid checksums', 'checksum inventory mismatch', 'unlisted package file', 'checksum mismatch',
          'symlink in package', 'invalid root Git metadata file', 'missing metadata',
          'nonregular/hardlinked/oversized file refused', 'package required'),
         'INVALID_PACKAGE: the release package failed integrity/inventory verification; re-export or re-fetch it.'),
    ]
    for needles, reason in groups:
        if any(msg.startswith(n) for n in needles):
            return reason
    return 'INVALID_OR_UNSAFE_INPUT: validation rejected the input/state; inspect the receipt without forcing.'


def project_report(root,out):
    """S6/A6: after update or rollback, check every listed project read-only and report each one (tools/projects.py)."""
    if out.get('status')=='BLOCKED':return out
    import importlib.util
    try:
        if not (root/STATE/'projects.json').exists():return out
        path=root/'tools'/'projects.py'
        if not path.exists():raise ValueError('this release cannot check projects')
        spec=importlib.util.spec_from_file_location('_factory_projects_report',path)
        module=importlib.util.module_from_spec(spec)
        with redirect_stdout(sys.stderr):
            spec.loader.exec_module(module)
            if not hasattr(module,'check_projects'):
                raise ValueError('this release cannot check projects')
            rows=module.check_projects(root)
        if not isinstance(rows,list):raise ValueError('project checker returned no project rows for the existing list')
        json.dumps(rows,indent=2)
    except (Exception,SystemExit) as exc:
        # A restored checker can predate this API or the current project list format.
        reason=str(exc) if isinstance(exc,ValueError) and str(exc) else type(exc).__name__
        rows={'status':'NOT_CHECKED','reason':reason}
    return {**out,'projects':rows}


def _sibling(name):
    import importlib.util
    spec=importlib.util.spec_from_file_location('_factory_'+name,Path(__file__).absolute().parent/(name+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module



HOST = 'host.json'

# P1 rules: (a) launches, (b) interpreter-embedding writes, (c) other
# writes/rendering, (d) pending guarded restores. Bootstrap rows belong here
# when its entry point is introduced. Branch-specific guards live at effects.
INTERPRETER_EFFECTS = {
    'kit': {'plan': 'c preview prospective effects', 'install': 'c (fresh unpinned initial installation)',
            'update': 'b capture registration; c otherwise',
            'rollback': 'b capture registration; c payload; d pending',
            'project': 'dispatch', 'vendor': 'dispatch', 'python': 'dispatch'},
    'python': {'status': 'c', 'set': 'a,b reviewed approval exception'},
    'projects': {'list': 'c', 'install': 'b worker plist; a worker start; c otherwise',
                 'remove': 'c', 'group': 'c', 'move-root': 'c', 'migrate': 'c',
                 'archive': 'b launchd configuration; c none', 'capture': 'b worker plist; a worker start; c otherwise',
                 'codex': 'b Codex hook write; c disable or unchanged hooks',
                 'worker': 'b unit or plist write; a worker start; c remove',
                 'dashboard': 'b reminder write or repair; c remove/config-only with unchanged hooks; d pending undo',
                 'status': 'c', 'queue': 'c', 'dashboard-import': 'c'},
    'vendors': {'add': 'c', 'update': 'c', 'assign': 'c', 'show': 'c'},
    'connect-capture': {'plan': 'c preview prospective effects', 'apply': 'b', 'verify': 'c',
                        'rollback-plan': 'c', 'rollback': 'b prior registration; d pending'},
    'connect-skills': {'bootstrap invocation': 'a (caller validates before launch)'},
    'worker_repair': {'prepare': 'b progress record of both identities; new selector must equal the pin',
                      'finish': 'a,b', 'undo': 'a,b; d interrupted undo restores files, defers unapproved restarts'},
}



def read_pin(root):
    path = safe_root(root) / STATE / HOST
    raw = regular(path, mode=0o600)
    if raw is None:
        return None
    if path.stat().st_uid != os.getuid():
        raise ValueError('host.json must be owned by the current user')
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError('duplicate host.json key')
        return result
    data = json.loads(raw, object_pairs_hook=pairs)
    if not isinstance(data, dict) or set(data) != {'schema', 'python'} or type(data['schema']) is not int or data['schema'] != 1:
        raise ValueError('invalid host.json schema')
    pin = data['python']
    if (not isinstance(pin, dict) or set(pin) != {'path', 'resolved', 'sha256', 'approved_at'}
            or any(not isinstance(v, str) or not v for v in pin.values())
            or any(not pin[key].startswith('/') or '\x00' in pin[key] for key in ('path', 'resolved'))
            or not re.fullmatch('[a-f0-9]{64}', pin['sha256'])):
        raise ValueError('invalid host.json interpreter pin')
    return pin


def interpreter_identity(path):
    signature = _sibling('interpreter_trust').interpreter_signature(path)
    return {key: signature[key] for key in ('path', 'resolved', 'sha256')}


def approved_interpreter(root, explicit=None, *, default=None):
    """Compare the pin in the caller before an embedding write or launch."""
    pin = read_pin(root)
    if pin is None:
        return explicit if explicit is not None else default
    if explicit is not None and os.fspath(explicit) != pin['path']:
        raise ValueError('interpreter differs from host.json; use kit.py python set')
    try:
        observed = interpreter_identity(pin['path'])
    except (ValueError, OSError) as exc:
        raise ValueError('interpreter changed: ' + str(exc)) from exc
    if observed != {key: pin[key] for key in observed}:
        raise ValueError('interpreter changed; use kit.py python set')
    return pin['path']


def approved_prior(root, python, recorded):
    """Before republishing a prior record, bind its recorded identity to the pin."""
    path = approved_interpreter(root, python)
    if read_pin(root) is not None:
        trust = _sibling('interpreter_trust')
        try:
            current = trust.interpreter_signature(path)
        except (ValueError, OSError) as exc:
            raise ValueError('interpreter changed: ' + str(exc)) from exc
        if not isinstance(recorded, dict) or not trust.signature_matches(recorded, current):
            raise ValueError('interpreter changed: recorded prior identity differs from host.json')
    return path


def python_plan(root, path):
    root = safe_root(root)
    prior = read_pin(root)
    identity = interpreter_identity(path)
    data = {'root': str(root), 'before': prior, 'after': identity}
    return {**data, 'plan_id': digest(encode(data)),
            'status': 'NOOP' if prior and all(prior[key] == value for key, value in identity.items()) else 'PLANNED'}


def python_set(root, path, expected):
    import datetime
    import subprocess
    root = safe_root(root)
    if python_plan(root, path)['plan_id'] != expected:
        raise ValueError('stale interpreter plan')
    with lock(root):
        p = python_plan(root, path)
        if p['plan_id'] != expected:
            raise ValueError('interpreter plan changed before lock')
        if p['status'] == 'NOOP':
            return p
        try:
            subprocess.run([p['after']['resolved'], '-I', '-B', '-c',
                            'import sys; sys.exit(0 if sys.version_info >= (3, 13) else 1)'],
                           env={}, stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError('interpreter version probe failed (Python 3.13+ required)') from exc
        if python_plan(root, path)['plan_id'] != expected:
            raise ValueError('interpreter changed during probe')
        pin = {**p['after'], 'approved_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        atomic(root / STATE / HOST, encode({'schema': 1, 'python': pin}))
        return {**p, 'status': 'APPLIED', 'after': pin}


def python_main(argv):
    parser = argparse.ArgumentParser(prog='kit.py python')
    commands = parser.add_subparsers(dest='action', required=True)
    for name in ('status', 'set'):
        command = commands.add_parser(name)
        command.add_argument('--root', type=Path, required=True)
        if name == 'set':
            command.add_argument('path')
            command.add_argument('--plan-id')
            command.add_argument('--exclusive-window', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.action == 'status':
            pin = read_pin(args.root)
            approved_interpreter(args.root)
            result = {'status': 'APPROVED' if pin else 'UNPINNED', 'python': pin}
        elif args.plan_id or args.exclusive_window:
            if not args.plan_id or not args.exclusive_window:
                raise ValueError('plan id and exclusive writer window required')
            result = python_set(args.root, args.path, args.plan_id)
        else:
            result = python_plan(args.root, args.path)
        print(json.dumps(result, indent=2)); return 0
    except (ValueError, OSError, TypeError, KeyError) as exc:
        print(json.dumps({'status': 'BLOCKED', 'reason': blocked_reason(exc)})); return 1

def main():
    # Older releases could move a kit; one they left half-moved is recovered with that release before anything else touches it.
    roots=[sys.argv[i+1] for i,a in enumerate(sys.argv[1:-1],1) if a=='--root']+[a[7:] for a in sys.argv[1:] if a.startswith('--root=')]
    for value in roots:
        marked=Path(value)/STATE/'move-interrupted.json'
        if marked.is_absolute() and marked.exists():
            print(json.dumps({'status':'BLOCKED','reason':'an older release left this kit in an interrupted move: recover it with '
                              'that release\'s `kit.py move --root '+str(marked.parent.parent)+' --recover` first'}));return 1
    if sys.argv[1:2]==['project']:
        # One project list: tools/projects.py (list/install/remove/migrate); no barrier, own lock and backups.
        import importlib.util
        ps=importlib.util.spec_from_file_location('_factory_projects',Path(__file__).absolute().parent/'projects.py')
        projects=importlib.util.module_from_spec(ps);ps.loader.exec_module(projects)
        return projects.main(sys.argv[2:])
    if sys.argv[1:2]==['python']:
        return python_main(sys.argv[2:])
    if sys.argv[1:2]==['vendor']:
        return _sibling('vendors').main(sys.argv[2:], sys.modules[__name__])
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('action',nargs='?',default='plan',choices=['plan','install','update','rollback'])
    ap.add_argument('--package',type=Path);ap.add_argument('--root',type=Path,required=True)
    ap.add_argument('--component',action='append',default=[])
    ap.add_argument('--transaction');ap.add_argument('--plan-id')
    ap.add_argument('--capture-spec',type=Path,help='explicit initial global Claude capture registration; subsequent updates reconcile the pinned registration')
    ap.add_argument('--capture-rebuild',type=Path,help='explicit rebuild of registered capture with a changed interpreter')
    ap.add_argument('--instruction-spec',type=Path,help='explicit initial registration: exact legacy-instruction migration or seed of absent global entries; later normal updates reconcile pinned scope')
    ap.add_argument('--execute',action='store_true')
    ap.add_argument('--exclusive-window',action='store_true',help='confirm no uncoordinated writer during apply/restore')
    a=ap.parse_args()
    try:
        # This optional companion never activates unless explicitly selected once.
        import importlib.util
        companion_path=Path(__file__).absolute().parent/'capture_update.py'
        capture=None
        if companion_path.exists():
            cs=importlib.util.spec_from_file_location('_factory_capture_update',companion_path)
            capture=importlib.util.module_from_spec(cs);cs.loader.exec_module(capture)
        if a.capture_rebuild is not None and (a.capture_spec or a.instruction_spec or a.action != 'update'):
            raise ValueError('capture rebuild requires update and is exclusive of ordinary spec flags')
        registered = a.capture_rebuild is not None or a.capture_spec is not None or (a.root/STATE/'capture-registration.json').exists() or (a.root/STATE/'capture-update-pending.json').exists()
        if registered and capture is None:raise ValueError('capture update companion missing')
        if a.capture_spec and a.action not in ('plan','update'):raise ValueError('capture registration requires update')
        instruction_path=Path(__file__).absolute().parent/'instruction_update.py'
        instructions=None
        instruction_registered = a.instruction_spec is not None or any((a.root/STATE/n).exists() for n in ('instruction-registration.json','instruction-update-pending.json'))
        if instruction_registered:
            if not instruction_path.exists(): raise ValueError('instruction update companion missing')
            ins=importlib.util.spec_from_file_location('_factory_instruction_update',instruction_path)
            instructions=importlib.util.module_from_spec(ins);ins.loader.exec_module(instructions)
            if a.instruction_spec is not None and a.action not in ('plan','update'):
                raise ValueError('instruction registration requires update')
        # Rolled-back outer transactions remain addressable after registration restoration.
        if a.action=='rollback' and not instructions and instruction_path.exists():
            ins=importlib.util.spec_from_file_location('_factory_instruction_update',instruction_path)
            candidate=importlib.util.module_from_spec(ins);ins.loader.exec_module(candidate)
            if candidate.is_transaction(sys.modules[__name__],a.root,a.transaction): instructions=candidate
        if instructions:
            if a.action=='rollback':
                if not a.transaction or not instructions.is_transaction(sys.modules[__name__],a.root,a.transaction):
                    raise ValueError('registered instructions require outer rollback transaction')
                out=instructions.rollback_plan(sys.modules[__name__],a.root,a.transaction)
                if a.execute:
                    if not a.exclusive_window or not a.plan_id: raise ValueError('plan id and exclusive writer window required')
                    out=instructions.rollback(sys.modules[__name__],a.root,a.transaction,a.plan_id,True)
            else:
                if not a.package: raise ValueError('package required')
                out=instructions.plan(sys.modules[__name__],a.package,a.root,a.component,a.instruction_spec,a.capture_spec,rebuild_path=a.capture_rebuild)
                if a.execute:
                    if a.action!='update' or not current(a.root)['files']: raise ValueError('instruction migration requires installed update')
                    if not a.exclusive_window or not a.plan_id: raise ValueError('plan id and exclusive writer window required')
                    out=instructions.apply(sys.modules[__name__],a.package,a.root,a.component,a.instruction_spec,a.capture_spec,a.plan_id,True,rebuild_path=a.capture_rebuild)
            pub=instructions.public(out)
            if a.action=='update' or (a.action=='rollback' and a.execute):pub=project_report(a.root,pub)
            print(json.dumps(pub,indent=2));return 1 if out.get('status')=='BLOCKED' else 0
        if a.action=='rollback':
            if not a.transaction:raise ValueError('transaction required')
            combined=capture is not None and capture.is_transaction(sys.modules[__name__],a.root,a.transaction)
            out=capture.rollback_plan(sys.modules[__name__],a.root,a.transaction) if combined else rollback_plan(a.root,a.transaction)
            if registered and not combined:raise ValueError('registered capture requires combined update rollback transaction')
            if a.execute:
                if not a.exclusive_window or not a.plan_id:raise ValueError('plan id and exclusive writer window required')
                out=capture.rollback(sys.modules[__name__],a.root,a.transaction,a.plan_id,a.exclusive_window) if combined else rollback(a.root,a.transaction,a.plan_id)
        else:
            if not a.package:raise ValueError('package required')
            def bootstrap_record_only(root):
                """True when root holds only the private state directory with only bootstrap-run.json."""
                entries = list(root.iterdir())
                if [e.name for e in entries] != [STATE]: return False
                state = root / STATE
                info = state.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700: return False
                if [e.name for e in state.iterdir()] != ['bootstrap-run.json']: return False
                record = (state / 'bootstrap-run.json').lstat()
                return stat.S_ISREG(record.st_mode) and record.st_nlink == 1 and record.st_uid == os.getuid() and stat.S_IMODE(record.st_mode) == 0o600
            def recovery_admitted(root):
                """True when an interrupted or rolled-back install left only classifier-accounted paths."""
                rs = recovery_state(root)
                if rs['state'] not in ('CLEAN', 'UNREFERENCED', 'ROLLED_BACK') or rs['unproven']: return False
                allowed = set(rs['paths']) | {STATE + '/bootstrap-run.json'}
                for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                    rel_dir = os.path.relpath(dirpath, root)
                    if rel_dir != '.' and (rel_dir not in allowed or os.path.islink(dirpath)): return False
                    for name in dirnames + filenames:
                        rel = os.path.join(rel_dir, name) if rel_dir != '.' else name
                        if rel not in allowed or os.path.islink(os.path.join(dirpath, name)): return False
                return True
            # A first unpinned CLI install must start fresh. An installed empty
            # before-record from guarded rollback is a managed retry. Bootstrap's
            # run record alone still counts as a fresh root; bootstrap will use
            # the child-owned admission contract for its run journal.
            if (a.action == 'install' and not current(a.root)['files']
                    and read_pin(a.root) is None and not (a.root / STATE / 'installed.json').exists()
                    and a.root.exists() and any(a.root.iterdir()) and not bootstrap_record_only(a.root)
                    and not recovery_admitted(a.root)):
                raise ValueError('initial unpinned install requires a fresh root')
            out=capture.plan(sys.modules[__name__],a.package,a.root,a.component,a.capture_spec,rebuild_path=a.capture_rebuild) if registered else plan(a.package,a.root,a.component)
            if a.execute:
                if a.action=='plan':raise ValueError('plan never executes')
                if not a.exclusive_window or not a.plan_id:raise ValueError('plan id and exclusive writer window required')
                if a.action=='install' and current(a.root)['files'] and out['status']!='NOOP':raise ValueError('use update for managed installation')
                if a.action=='update' and not current(a.root)['files']:raise ValueError('use install for new destination')
                out=capture.apply(sys.modules[__name__],a.package,a.root,a.component,a.capture_spec,a.plan_id,a.exclusive_window,rebuild_path=a.capture_rebuild) if registered else apply(a.package,a.root,a.component,a.plan_id)
        pub=capture.public(out) if capture else out
        if a.action=='update' or (a.action=='rollback' and a.execute):pub=project_report(a.root,pub)
        print(json.dumps(pub,indent=2));return 1 if out.get('status')=='BLOCKED' else 0
    except (ValueError,OSError,KeyError,TypeError,json.JSONDecodeError) as exc:
        print(json.dumps({'status':'BLOCKED','reason':blocked_reason(exc)}));return 1


if __name__=='__main__':sys.exit(main())
