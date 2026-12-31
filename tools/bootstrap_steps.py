"""Bootstrap step functions used by bootstrap_host.py phase1 (P5-P7)."""

import argparse
import json
from pathlib import Path

import vendors

PRESET = Path(__file__).resolve().parents[1] / 'ai-factory' / 'vendors' / 'routing-preset.json'


def _load_preset():
    with open(PRESET) as fh:
        return json.load(fh)


def desired_routing():
    """Build the desired routing state from the preset (stdlib-only, no I/O)."""
    preset = _load_preset()
    data = {'schema_version': 1, 'vendors': {}, 'roles': {}}
    for v in ('claude', 'codex'):
        vendors.change_profile(
            argparse.Namespace(command='add', name=v, from_example=v,
                               host={'claude': 'claude-code', 'codex': 'codex-cli'}[v],
                               tier=[]),
            data['vendors'])
    for role, cands in preset['roles'].items():
        vendors.assign(f"{role}={','.join(cands)}", preset['fallback'], data)
    vendors.validate_state(data)
    return data


def same_routing(a, b):
    """Canonical JSON equality (keeps 1, 1.0 and true distinct, unlike ==)."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def plan_routing(kit, root, desired=None):
    """Compare the desired routing state against the current state file.

    Returns {'status': 'CREATE'|'NOOP'|'DIFFERENT', 'roles': {role: status}}
    where role statuses come from vendors.show_role against the current state
    (or the desired state when no file exists yet). The comparison is on the
    decoded JSON, so an equivalent file with other formatting is NOOP.
    """
    path = Path(root) / kit.STATE / vendors.FILENAME
    want = desired_routing() if desired is None else desired
    raw, data = vendors.read_state(kit, path)
    if raw is None:
        state, base = 'CREATE', want
    else:
        state, base = ('NOOP' if same_routing(data, want) else 'DIFFERENT'), data
    return {'status': state,
            'roles': {role: vendors.show_role(role, base, None)['status']
                      for role in vendors.ROLES}}


def apply_routing(kit, root):
    """Create the routing state file when absent; never overwrite a DIFFERENT one.

    A CREATE is performed as one complete atomic write under the state lock
    (re-checked to avoid a race). A DIFFERENT file is kept as-is and reported
    as 'KEPT'. Raises ValueError if any role does not resolve to 'CONFIGURED'.
    Returns {'status': 'CREATED'|'NOOP'|'KEPT', 'roles': {role: status}}.
    """
    path = Path(root) / kit.STATE / vendors.FILENAME
    want = desired_routing()
    p = plan_routing(kit, root, want)
    created = False
    if p['status'] == 'CREATE':
        with vendors.write_lock(kit, Path(root)):
            raw, _ = vendors.read_state(kit, path)
            if raw is None:
                kit.atomic(path, vendors.encode_routing(want), mode=0o600)
                created = True

    raw, data = vendors.read_state(kit, path)
    roles = {}
    unbound = []
    for role in vendors.ROLES:
        status = vendors.show_role(role, data, None)['status']
        roles[role] = status
        if status != 'CONFIGURED':
            unbound.append(role)
    if unbound:
        raise ValueError(f"roles not configured: {', '.join(unbound)}")
    if created:
        status = 'CREATED'
    else:
        # Not written by this call: judge the file actually present now.
        status = 'NOOP' if same_routing(data, want) else 'KEPT'
    return {'status': status, 'roles': roles}


import hashlib
import os
import stat
import uuid


def load_owned(kit, root):
    path = Path(root) / kit.STATE / 'bootstrap-owned.json'
    raw = kit.regular(path, mode=0o600)
    if raw is None:
        return {}
    if path.stat().st_uid != os.getuid():
        raise ValueError('bootstrap ownership record is not owned by the current user: %s' % path)
    data = json.loads(raw)
    if data.get('schema') != 1 or not isinstance(data.get('objects'), dict):
        raise ValueError('invalid bootstrap ownership record')
    return data['objects']


def recorded_state(kit, owned, path):
    """None when path has no ownership record; otherwise 'published', 'staged', 'absent'
    or 'changed' (the recorded object was replaced, or both names exist)."""
    rec = owned.get(str(path))
    if rec is None:
        return None
    try:
        return kit.creation_state(Path(path), rec)
    except (ValueError, OSError, KeyError, TypeError):
        return 'changed'


HOME_STAGE_DIRS = ('.agents', '.claude', '.claude/agents')


def home_stages(kit, root, home):
    """(accounted, candidates): '.kit-*' entries in the home folders bootstrap publishes into.
    accounted holds the stages of ownership records that still verify as staged."""
    owned = load_owned(kit, root)
    accounted, candidates = set(), set()
    for rel in HOME_STAGE_DIRS:
        d = Path(home) / rel
        if not d.is_dir() or d.is_symlink():
            continue
        for entry in sorted(d.iterdir()):
            if entry.name.startswith('.kit-'):
                candidates.add(str(entry))
    for name, rec in owned.items():
        try:
            stage = Path(name).parent / rec['stage']
        except (KeyError, TypeError):
            continue
        if str(stage) in candidates and recorded_state(kit, owned, name) == 'staged':
            accounted.add(str(stage))
    return accounted, candidates


def publish_new(kit, root, path, kind, target=None):
    path = Path(path)
    rec = load_owned(kit, root).get(str(path))
    if rec:
        state = kit.creation_state(path, rec)
        if state == 'published':
            return 'NOOP'
        if state == 'staged':
            kit.rename_exclusive(path.parent / rec['stage'], path)
            kit.sync_directory(path.parent)
            return 'RESUMED'
    if os.path.lexists(path):
        raise ValueError('destination exists and is not recorded: %s' % path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.parent / ('.kit-' + uuid.uuid4().hex)
    if kind == 'directory':
        os.mkdir(stage, 0o755)
    else:
        os.symlink(target, stage)
    kit.sync_directory(path.parent)
    record = kit.creation_record(path, stage, kind)
    kit.save_bootstrap_owned(root, path, record)
    kit.rename_exclusive(stage, path)
    kit.sync_directory(path.parent)
    if kit.creation_state(path, record) != 'published':
        raise ValueError('post-write mismatch: %s' % path)
    return 'CREATED'


# P6 owner agents: plan_agents and apply_agents.
AGENT_FILES = ('gate-reviewer.md', 'spec-author.md', 'log-reader.md')


def check_entry(path):
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError('entry is not a regular file (symlink?): %s' % path)
    if st.st_nlink != 1:
        raise ValueError('entry has unexpected link count (hardlink?): %s' % path)
    if st.st_uid != os.getuid():
        raise ValueError('entry is not owned by the current user: %s' % path)


def read_agents(src, limit):
    src = Path(src)
    st = os.lstat(src)
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError('src is not a real directory: %s' % src)
    if st.st_uid != os.getuid():
        raise ValueError('src directory is not owned by the current user: %s' % src)
    if st.st_mode & 0o022:
        raise ValueError('src directory is group/world writable: %s' % src)
    names = sorted(os.listdir(src))
    if names != sorted(list(AGENT_FILES) + ['SHA256SUMS']):
        raise ValueError('src entries are not exactly the agent files plus SHA256SUMS: %s' % names)
    for name in list(AGENT_FILES) + ['SHA256SUMS']:
        check_entry(src / name)
        size = os.lstat(src / name).st_size
        if size > limit:
            raise ValueError('input file too large: %s (%d bytes, limit %d)' % (name, size, limit))
    data = {}
    for name in AGENT_FILES:
        with open(src / name, 'rb') as fh:
            blob = fh.read(limit + 1)
            if len(blob) > limit:
                raise ValueError('input file too large: %s (%d bytes, limit %d)' % (name, len(blob), limit))
            data[name] = blob
    with open(src / 'SHA256SUMS', 'rb') as fh:
        blob = fh.read(limit + 1)
        if len(blob) > limit:
            raise ValueError('input file too large: SHA256SUMS (%d bytes, limit %d)' % (len(blob), limit))
        text = blob.decode('utf-8')
    expected = {}
    hexdigits = '0123456789abcdefABCDEF'
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split('  ')
        if len(parts) != 2:
            raise ValueError('malformed SHA256SUMS line: %s' % line)
        digest, name = parts[0], parts[1].strip()
        if len(digest) != 64 or any(c not in hexdigits for c in digest):
            raise ValueError('malformed SHA256SUMS line: %s' % line)
        if name in expected:
            raise ValueError('duplicate SHA256SUMS entry: %s' % name)
        expected[name] = digest
    for name in AGENT_FILES:
        if name not in expected:
            raise ValueError('SHA256SUMS does not list %s' % name)
        if expected[name] != hashlib.sha256(data[name]).hexdigest():
            raise ValueError('checksum mismatch for %s' % name)
    return data


def plan_agents(kit, root, home, src, data=None):
    if src is None:
        return {'status': 'SKIPPED'}
    if data is None:
        data = read_agents(src, kit.MAX)
    dest = Path(home) / '.claude' / 'agents'
    owned = load_owned(kit, root)
    dest_state = recorded_state(kit, owned, dest)
    if dest_state == 'changed' or (dest_state is None and os.path.lexists(dest)
                                   and not stat.S_ISDIR(os.lstat(dest).st_mode)):
        files = {name: 'BLOCK' for name in AGENT_FILES}
        return {'status': 'BLOCKED', 'files': files}
    files = {}
    for name in AGENT_FILES:
        target = dest / name
        rec = owned.get(str(target))
        if rec is not None:
            try:
                state = kit.creation_state(target, rec)
            except ValueError:
                state = 'changed'
            if state == 'published' and rec.get('identity', {}).get('sha256') == kit.digest(data[name]):
                action = 'NOOP'
            elif state == 'staged':
                action = 'RESUME'
            elif state == 'absent':
                action = 'CREATE'
            else:
                action = 'BLOCK'
        elif not os.path.lexists(target):
            action = 'CREATE'
        else:
            action = 'BLOCK'
        files[name] = action
    status = 'BLOCKED' if any(action == 'BLOCK' for action in files.values()) else 'PLANNED'
    return {'status': status, 'files': files}


def apply_agents(kit, root, home, src):
    data = None
    if src is not None:
        data = read_agents(src, kit.MAX)
    p = plan_agents(kit, root, home, src, data)
    if p['status'] == 'SKIPPED':
        return {'status': 'SKIPPED'}
    if p['status'] == 'BLOCKED':
        blocked = sorted(name for name, action in p['files'].items() if action == 'BLOCK')
        raise ValueError('blocked agent files: %s' % ', '.join(blocked))
    dest = Path(home) / '.claude' / 'agents'
    if str(dest) in load_owned(kit, root) or not os.path.lexists(dest):
        # A recorded directory is validated (and a recorded stage resumed) by publish_new.
        publish_new(kit, root, dest, 'directory')
    elif not stat.S_ISDIR(os.lstat(dest).st_mode):
        raise ValueError('destination is not a real directory: %s' % dest)
    owned = load_owned(kit, root)
    for name in AGENT_FILES:
        action = p['files'][name]
        if action == 'NOOP':
            continue
        b = data[name]
        desired = {'sha256': kit.digest(b), 'mode': 0o644}
        target = dest / name
        if action == 'CREATE':
            kit.create_new(target, desired, b,
                           remember=lambda path, record: kit.save_bootstrap_owned(root, Path(path), record))
        elif action == 'RESUME':
            rec = owned.get(str(target))
            kit.create_new(target, desired, b, record=rec)
        else:
            raise ValueError('unexpected action for %s: %s' % (name, action))
    return {'status': 'APPLIED', 'files': p['files']}


# P5 skills folder: shared skills dir under home/.agents/skills, linked from
# home/.claude/skills, one symlink per SKILL.md directory plus aliases.
def skill_inventory(root):
    """(dirs, aliases) for every skill directory under root/skills.

    dirs: sorted POSIX relative paths of directories holding a regular
    SKILL.md, pruning the top-level 'synced' directory and dot names.
    aliases: {leaf: rel_dir} for grouped rel_dirs whose leaf name is not a
    top-level directory name and occurs exactly once as a grouped leaf.
    """
    src = Path(root) / 'skills'
    dirs = []
    for dirpath, dirnames, filenames in os.walk(src):
        base = Path(dirpath)
        rel = base.relative_to(src).as_posix()
        if rel == '.':
            dirnames[:] = [n for n in dirnames
                           if n != 'synced' and not n.startswith('.')]
        else:
            dirnames[:] = [n for n in dirnames if not n.startswith('.')]
        if rel != '.' and 'SKILL.md' in filenames:
            if (base / 'SKILL.md').is_file() and not (base / 'SKILL.md').is_symlink():
                dirs.append(rel)
    dirs.sort()
    top = {d.split('/')[0] for d in dirs}
    leaves = {}
    for rel in dirs:
        if '/' in rel:
            leaves.setdefault(rel.rsplit('/', 1)[1], []).append(rel)
    return dirs, {leaf: rels[0] for leaf, rels in leaves.items()
                  if leaf not in top and len(rels) == 1}


def plan_skills(kit, root, home):
    shared = Path(home) / '.agents' / 'skills'
    link = Path(home) / '.claude' / 'skills'
    owned = load_owned(kit, root)
    # A recorded object is judged by its record: replaced or doubled -> 'other';
    # a recorded stage -> 'absent' (publish_new resumes it).
    recorded = {'published': None, 'staged': 'absent', 'absent': 'absent', 'changed': 'other'}
    shared_recorded = recorded_state(kit, owned, shared)
    shared_state = recorded.get(shared_recorded)
    if shared_state is None:
        if os.path.lexists(shared):
            st = os.lstat(shared)
            shared_state = 'dir' if stat.S_ISDIR(st.st_mode) else 'other'
        else:
            shared_state = 'absent'
    link_recorded = recorded_state(kit, owned, link)
    link_state = recorded.get(link_recorded)
    if link_recorded == 'published':
        # The recorded link stays valid while its recorded target is being resumed.
        link_state = 'ok' if os.readlink(link) == str(shared) and shared_state in ('dir', 'absent') else 'other'
    elif link_state is None:
        if os.path.lexists(link):
            if os.path.islink(link) and os.readlink(link) == str(shared) \
                    and shared_state == 'dir':
                link_state = 'ok'
            else:
                link_state = 'other'
        else:
            link_state = 'absent'
    allowed = {('absent', 'absent'), ('dir', 'absent'), ('dir', 'ok')}
    if link_recorded == 'published' and shared_recorded == 'staged':
        allowed.add(('absent', 'ok'))
    status = 'READY' if (shared_state, link_state) in allowed else 'BLOCKED'
    return {'status': status, 'shared': shared_state, 'link': link_state}


def skill_problems(root, home):
    """(skill count, alias count, names not linked to this kit's skills) for the shared skills folder."""
    dirs, aliases = skill_inventory(root)
    shared = Path(home) / '.agents' / 'skills'
    problems = []
    for rel_dir in dirs:
        path = shared / rel_dir
        if not path.is_symlink() or \
                os.path.realpath(path) != os.path.realpath(
                    Path(root) / 'skills' / rel_dir):
            problems.append(rel_dir)
    for leaf, rel_dir in aliases.items():
        alias = shared / leaf
        if not alias.is_symlink() or os.readlink(alias) != rel_dir:
            problems.append(leaf)
    return len(dirs), len(aliases), problems


def diagnostic_tail(text, limit=500):
    """Keep complete words so the display filter can recognise private paths."""
    start = len(text) - limit
    if start <= 0:
        return text
    if not text[start - 1].isspace():
        while start < len(text) and not text[start].isspace():
            start += 1
    return text[start:]


def apply_skills(kit, root, home, python):
    import subprocess
    p = plan_skills(kit, root, home)
    if p['status'] == 'BLOCKED':
        raise ValueError('blocked skills state: shared=%s link=%s'
                         % (p['shared'], p['link']))
    if not skill_inventory(root)[0]:
        raise ValueError('INCOMPLETE: no installed skills under '
                         + str(Path(root) / 'skills'))
    shared = Path(home) / '.agents' / 'skills'
    link = Path(home) / '.claude' / 'skills'
    if p['shared'] == 'absent':
        (Path(home) / '.agents').mkdir(parents=True, exist_ok=True)
        publish_new(kit, root, shared, 'directory')
    if p['link'] == 'absent':
        link.parent.mkdir(parents=True, exist_ok=True)
        publish_new(kit, root, link, 'symlink', target=str(shared))
    proc = subprocess.run(['sh', str(Path(root) / 'tools' / 'connect-skills.sh'),
                           '--python', python, str(shared)],
                          env={'HOME': str(home), 'PATH': '/usr/bin:/bin'},
                          stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=120)
    if proc.returncode != 0:
        raise ValueError('connect-skills.sh failed (rc=%d): %s'
                         % (proc.returncode, diagnostic_tail(proc.stderr or '')))
    problems = []
    for line in proc.stdout.splitlines():
        if line.startswith('CONFLICT') or line.startswith('IDENTICAL'):
            problems.append(line.strip())
    skills, aliases, unlinked = skill_problems(root, home)
    problems += unlinked
    if problems:
        raise ValueError('INCOMPLETE: ' + '; '.join(problems))
    return {'status': 'APPLIED', 'skills': skills, 'aliases': aliases}
