"""Five exact legacy-instruction migrations and three persistent global seeds, explicitly registered for normal update.

Public plans contain hashes only. Private durable preimages, lineage and delegated
receipt correlation support guarded rollback; the group is not an atomic transaction.
"""
import base64
from contextlib import contextmanager
import fcntl
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

REG = 'instruction-registration.json'
PENDING = 'instruction-update-pending.json'
CURRENT = 'instruction-current.json'
RECEIPTS = 'instruction-updates'
HOME_STATE = '.agents/.ai-factory-instructions'
MAX_DOCUMENT = 128 * 1024
MAX_SPEC = 128 * 1024
MAX_RECEIPTS = 4096


def sibling(name):
    path = Path(__file__).absolute().with_name(name + '.py')
    spec = importlib.util.spec_from_file_location('_instruction_' + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


capture = sibling('capture_update')
KNOWN = {
    'empty-codex-entry': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    'legacy-project-size-1': '3772859776cc3c688a5bc654bfbbfbbc00df06d3d72fa2e389347f02921cef52',
    'legacy-project-size-2': 'ae2a224321eea03fa5afbff98d45d8f2039a7794e71a26660ec66e602c1deb48',
    'legacy-agents-entry': 'a23de2cf90cca685bff8b9d10a5b6e2e8d9162bc58ebf6fa20b6fc6d258d5337',
    'legacy-claude-entry': 'c2f04a1c168518fa8df9d881a0d3423b23c8c5e41c0b29f00f0cfbf9354351f6',
}
SEED = {
    'seed-agents-entry': '.agents/AGENTS.md',
    'seed-claude-entry': '.claude/CLAUDE.md',
    'seed-codex-entry': '.codex/AGENTS.md',
}

# Earlier recipe ids that existing registrations may still name. Only their
# SHA256 is kept (no private names in the package); a registered spec is never
# rewritten, so its stored id stays byte-identical across updates.
RETIRED_RECIPES = {
    '1d0f44c0ec0a9b1ab02f6969f617108aef5fc40093705e19cd65c409fa9f0a73': 'legacy-project-size-1',
    '9f7cd2586db11535db30cb972a173cd59d9263ca54637f15504b1f8b5944b834': 'legacy-project-size-2',
}


def known_recipe(recipe):
    """Return the current KNOWN id for a recipe id, or None if unrecognized."""
    if recipe in KNOWN or recipe in SEED: return recipe
    return RETIRED_RECIPES.get(hashlib.sha256(recipe.encode('utf-8')).hexdigest())

# Conflict detection only, never broad regex rewriting of unrelated user prose.
# Exact codepoint-length/SHA256 commitments to reviewed legacy residues. This
# avoids bundling personal instruction text; it is not a language-gate exemption.
RESIDUES = (
    (22, '71ef1641123db6f877b91818ccbc1d4fb6ff9758beae6428ea444f6386d98e8f'),
    (16, '4abaad7e28de34f4ace0ea67c2a67440bf7e6ff526c5620229bbbdd5d9c40529'),
    (26, '47a7030a180cb209cb7bde62d10d698886322c1eeeadf12207c69b621d39180a'),
    (26, '1cefdb8b0e54fec74a51a57827a3c8ef7ccdc2e49a39f81d7177431dc6460f7a'),
)


def has_residue(text):
    # Documents are bounded by MAX_DOCUMENT; no unbounded regex or semantic match.
    return any(hashlib.sha256(text[start:start + length].encode('utf-8')).hexdigest() == digest
               for length, digest in RESIDUES for start in range(max(0, len(text) - length + 1)))


def replacement(root, recipe):
    entry = str(root / 'rules/agent-entry.md')
    if recipe.endswith('-entry'):
        text = ('# AI Factory shared instructions\n\n'
                f'Before work, skills or delegation, read `{entry}` and follow its current rules.\n'
                'The installed shared kit is the single source for cross-project rules and skills; '
                'project rules and current owner instructions keep their precedence.\n'
                'After identifying the verified repository root, read its AGENTS.local.md if present '
                'for scoped project routes and local rules; do not assume it is automatically discovered.\n'
                'Before nontrivial delegation, read its linked `agent-stream-to-file.md`: assign a '
                'separate progress file, consume bounded progress/results, never load full raw agent '
                'JSONL transcripts into context. Count launched versus returned agents; silence is '
                'not a clean result. If a progress file is empty, one authorized retry in a fresh '
                'context with a sufficiently strong reviewer is permitted; the same model may be used.\n'
                'Use the canonical task-resume and archive-search routes, not stale copied rules.\n')
        return text + (f'\n@{entry}\n' if recipe in ('legacy-claude-entry', 'seed-claude-entry') else '')
    return (f'Session continuation follows the current shared rules at `{entry}`. '
            'Use the active task record and current host context-budget configuration; '
            'raw transcript bytes and compaction counts are not restart thresholds.')


def active(k, root, spec=None):
    return spec is not None or any((Path(root) / k.STATE / n).exists() for n in (REG, PENDING))


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_dir(k, path, create=False):
    path = k.absolute(path)
    if create and not path.exists():
        path.mkdir(mode=0o700)
        sync_dir(path.parent)
    if path.exists():
        s = path.stat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) & 0o077:
            raise ValueError('instruction state directory must be private and owned')


def private_json(k, path, limit=None):
    raw = k.regular(path)
    if raw is not None and limit is not None and len(raw) > limit:
        raise ValueError('instruction metadata too large')
    return capture.private_json(k, path)


def read_receipt(k, path):
    private_json(k, path)
    return k.read_tx(path)


MOVE_RECORDS = 'move-records'  # left by an older release that moved the kit; read only to verify a moved lineage start


def parent_receipt(k, root, parent, signature):
    """The receipt that wrote `parent`, or {} for a verified move-created lineage start.

    The kit move of older releases gave the moved root a fresh lineage start (parent None) and recorded
    the created file's signature in its move record; no instruction transaction created it, so
    there is nothing to adopt. Every other parent must have its own receipt.
    """
    if parent is None: return {}
    path = root/k.STATE/RECEIPTS/(parent['id']+'.json')
    if os.path.lexists(path) or parent.get('parent') is not None or signature is None:
        return read_receipt(k, path)
    directory = root/k.STATE/MOVE_RECORDS
    if os.path.lexists(directory):
        s = directory.lstat()  # the move created it with the default umask; each record is private
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid(): raise ValueError('invalid move records directory')
        records = sorted(directory.glob('*.json'))
        if len(records) > MAX_RECEIPTS: raise ValueError('too many move records')
        current = str(root/k.STATE/CURRENT)
        for record in records:
            data = private_json(k, record, k.MAX)
            if not isinstance(data, dict) or data.get('to') != str(root): continue
            for entry in data.get('entries') or []:
                if (isinstance(entry, dict) and entry.get('path') == current
                        and entry.get('before') is None and entry.get('after') == signature):
                    return {}
    raise ValueError('missing instruction parent receipt')


def b64(raw):
    return base64.b64encode(raw).decode() if raw is not None else None


def decode(k, encoded, signature):
    if signature is None:
        if encoded is not None: raise ValueError('unexpected backup bytes')
        return None
    if not isinstance(encoded, str): raise ValueError('missing backup bytes')
    raw = base64.b64decode(encoded, validate=True)
    if k.digest(raw) != signature['sha256']: raise ValueError('corrupt instruction backup')
    return raw


def metadata(k, path):
    raw = k.regular(path)
    if raw is not None: private_json(k, path)
    return {'signature': k.signature(path), 'bytes': b64(raw)}


def disjoint(paths):
    """Reject aliases conservatively, including case-insensitive macOS volumes."""
    for index, path in enumerate(paths):
        a = str(path).casefold().rstrip('/')
        for other in paths[:index]:
            b = str(other).casefold().rstrip('/')
            if a == b or a.startswith(b + '/') or b.startswith(a + '/'):
                raise ValueError('overlapping instruction paths')
            if path.exists() and other.exists() and os.path.samefile(path, other):
                raise ValueError('aliased instruction paths')


def validate_spec(k, root, spec):
    if not isinstance(spec, dict) or set(spec) != {'schema', 'home', 'managed_root', 'targets'} or type(spec['schema']) is not int or spec['schema'] != 1:
        raise ValueError('invalid instruction specification')
    if spec['managed_root'] != str(root): raise ValueError('instruction root mismatch')
    home = k.absolute(spec['home'])
    if not home.is_dir(): raise ValueError('instruction home missing')
    targets = spec['targets']
    if not isinstance(targets, list) or not 1 <= len(targets) <= 5:
        raise ValueError('invalid instruction target count')
    seen = set(); result = []
    for target in targets:
        if not isinstance(target, dict) or set(target) != {'recipe', 'project', 'fragment'}:
            raise ValueError('invalid instruction target')
        fragment = target['fragment']
        recipe = known_recipe(target['recipe']) if isinstance(target['recipe'], str) else None
        if recipe is None or recipe in seen or not isinstance(fragment, str):
            raise ValueError('unknown instruction recipe')
        raw = fragment.encode('utf-8')
        if recipe in SEED:
            if raw: raise ValueError('seed recipe requires an empty fragment')
        elif (not raw and recipe != 'empty-codex-entry') or len(raw) > 16384 or k.digest(raw) != KNOWN[recipe]:
            raise ValueError('unknown instruction fragment')
        seen.add(recipe)
        if recipe.endswith('-entry'):
            if target['project'] is not None: raise ValueError('global instruction has project')
            path = home / {'legacy-agents-entry': '.agents/AGENTS.md', 'legacy-claude-entry': '.claude/CLAUDE.md', 'empty-codex-entry': '.codex/AGENTS.md', **SEED}[recipe]
        else:
            project = k.absolute(target['project'])
            if project == home or home not in project.parents or not project.is_dir() or not (project / '.git').is_dir():
                raise ValueError('explicit canonical project checkout beneath home required')
            path = project / 'CLAUDE.local.md'
        result.append((target, k.absolute(path)))
    return home, result


def discovery_guard(k, home, targets):
    if not any(target['recipe'] in ('empty-codex-entry', 'seed-codex-entry') for target, _ in targets): return None
    default = k.absolute(home/'.codex')
    override = os.environ.get('CODEX_HOME')
    if override is not None and override != str(default):
        raise ValueError('unexpected CODEX_HOME; default discovery not verified')
    if os.path.lexists(default/'AGENTS.override.md'):
        raise ValueError('Codex instruction override exists; preserve and reconcile explicitly')
    return {'CODEX_HOME': override, 'override_absent': True}


def classify(raw, root, target):
    text = raw.decode('utf-8')
    if text.startswith('\ufeff') or '\r' in text:
        raise ValueError('unknown instruction encoding or line endings')
    old = target['fragment']; new = replacement(root, target['recipe'])
    if target['recipe'] == 'empty-codex-entry':
        if raw == b'': return new.encode('utf-8')
        if raw == new.encode('utf-8'): return raw
        raise ValueError('unknown nonempty Codex entry; preserved')
    if text.count(old) == 1 and new not in text:
        start = text.index(old)
        if target['recipe'].endswith('-entry') and start != 0:
            raise ValueError('unknown global instruction prefix')
        tail = text[:start] + text[start + len(old):]
        if has_residue(tail):
            raise ValueError('unrecognized legacy continuation instruction remains')
        return (text[:start] + new + text[start + len(old):]).encode('utf-8')
    if old not in text and text.count(new) == 1:
        if target['recipe'].endswith('-entry') and not text.startswith(new):
            raise ValueError('unknown canonical instruction placement')
        tail = text.replace(new, '', 1)
        if has_residue(tail):
            raise ValueError('unrecognized legacy continuation instruction remains')
        return raw
    raise ValueError('unknown or ambiguous instruction content; preserved')


def writable(path):
    """Preflight a planned write: the nearest existing ancestor must allow adding and syncing an entry."""
    parent = Path(path).parent
    while not os.path.lexists(parent): parent = parent.parent
    if not os.access(parent, os.R_OK | os.W_OK | os.X_OK, follow_symlinks=False):
        raise ValueError('instruction target parent not writable/readable')
    fd = os.open(parent, os.O_RDONLY)
    os.close(fd)


def host_plan(k, root, targets, *, registered=False):
    entries = []
    for target, path in targets:
        before = k.signature(path); raw = k.regular(path)
        recipe = target['recipe']
        if raw is not None:
            if before is None or len(raw) > MAX_DOCUMENT or k.digest(raw) != before['sha256']:
                raise ValueError('oversized or changing instruction target')
            if path.stat().st_uid != os.getuid() or not before['mode'] & 0o444 or not os.access(path, os.R_OK):
                raise ValueError('instruction target must be readable and owned')
        if recipe in SEED:
            parent = path.parent
            if parent.exists() and (not parent.is_dir() or parent.stat().st_uid != os.getuid()):
                raise ValueError('invalid seed parent')
            desired = replacement(root, recipe).encode('utf-8')
            if registered and raw != desired:
                observed = 'none' if raw is None else k.digest(raw)[:12]
                raise ValueError(f'owned seed drift: recipe {recipe} sha256 {observed} expected {k.digest(desired)[:12]}')
            if not registered and raw is not None and not (recipe == 'seed-codex-entry' and raw == b''):
                raise ValueError('foreign seed target')
        else:
            if raw is None: raise ValueError('missing instruction target')
            desired = classify(raw, root, target)
        if len(desired) > MAX_DOCUMENT: raise ValueError('instruction result too large')
        if before is None or k.digest(desired) != before['sha256']: writable(path)
        if k.signature(path) != before: raise ValueError('instruction changed while planning')
        entries.append({'path': str(path), 'recipe': recipe, 'before': before,
                        'after': {'sha256': k.digest(desired), 'mode': before['mode'] if before else 0o644},
                        'old': b64(raw), 'new': b64(desired)})
    return entries


def inventory(k, root, combined):
    directory = root / k.STATE / (capture.RECEIPTS if combined else 'receipts')
    names = sorted(p.stem for p in directory.glob('*.json'))
    if len(names) > MAX_RECEIPTS or any(not re.fullmatch('[a-f0-9]{32}', n) for n in names):
        raise ValueError('delegated receipt inventory out of bounds')
    return names


def fingerprint(k, root, spec=None):
    files = [root/k.STATE/n for n in ('installed.json', 'pending.json', capture.REG, capture.PENDING)]
    if spec is not None:
        registration = k.absolute(Path(spec['registration_root']) / k.STATE)
        files.extend([registration/'current.json', registration/'pending.json'])
        current_path = registration/'current.json'
        if current_path.exists():
            current = read_receipt(k, current_path)
            ident = current.get('id')
            if not isinstance(ident, str) or not re.fullmatch('[a-f0-9]{32}', ident):
                raise ValueError('invalid capture current receipt')
            receipt = registration/'receipts'/(ident+'.json')
            read_receipt(k, receipt)
            files.append(receipt)
            declared = current.get('files')
            if not isinstance(declared, dict) or len(declared) > 256:
                raise ValueError('invalid capture file inventory')
            files.extend(k.absolute(name) for name in declared)
    return {str(path): k.signature(path) for path in files}


def capture_context(bp, combined):
    return bp['_capture']['binding']['spec'] if combined else None


def check_home(k, home, root):
    directory = k.absolute(home/HOME_STATE)
    private_dir(k, directory)
    owner = private_json(k, directory/'owner.json')
    if owner is not None and owner != {'schema': 1, 'root': str(root)}:
        bound = owner.get('root') if isinstance(owner, dict) else None
        raise ValueError('home already bound to another managed root' + (f': {bound}' if isinstance(bound, str) else ''))
    return directory


def first_capture(k, root, bp, home):
    """The host baseline {path: signature} of an admitted first capture registration; None for any other change.

    Admitted: the kit payload is a NOOP; no capture registration, and every earlier capture receipt is ROLLED_BACK;
    a project list without capture rows and without an interrupted write; the same home; `projects: []` and no
    `retire`; the one host file that changes is ~/.claude/settings.json, and none of its hooks names a capture
    dispatcher yet (of any kit or mapping). The caller checks the instruction targets.
    """
    binding = bp['_capture']['binding']; cp = bp['_capture']['connector']; spec = binding['spec']
    settings = Path(home)/'.claude/settings.json'
    if (bp['_capture']['kit']['status'] != 'NOOP' or binding['registration_before'] is not None
            or cp['prior'] is not None or cp.get('operation') is not None
            or spec['home'] != str(home) or spec['projects'] != [] or 'retire' in spec
            or [e['path'] for e in cp['changes']] != [str(settings)] or set(cp['files']) != {str(settings)}):
        return None
    for directory in (root/k.STATE/capture.RECEIPTS, k.absolute(Path(spec['registration_root'])/k.STATE/'receipts')):
        if any(read_receipt(k, path)['status'] != 'ROLLED_BACK' for path in directory.glob('*.json')): return None
    projects = sibling('projects')
    listed = projects.load(root)
    if listed is None or projects.mapping_rows(listed) or (root/k.STATE/projects.MARKER).exists(): return None
    hooks = json.loads(k.regular(settings) or b'{}').get('hooks', {})  # its shape was checked by the connector's plan
    if any(Path(capture.DISPATCHER).name in str(hook.get('command'))
           for groups in hooks.values() for group in groups for hook in group['hooks']):
        raise ValueError('settings.json already has a capture dispatcher hook')
    mapping = k.absolute(spec['mapping_path'])
    projects.check_mapping(root, {'mapping': mapping}, listed)
    return {str(path): k.signature(path) for path in (settings, mapping)}


def captured_projects(root):
    projects = sibling('projects')
    return projects.mapping_rows(projects.load(root) or projects.empty())


def plan(k, package, root, components=(), spec_path=None, capture_spec=None, *, rebuild_path=None):
    root = k.safe_root(root); package = k.absolute(package)
    state = root/k.STATE
    for directory in (state, state/RECEIPTS): private_dir(k, directory)
    if (state/PENDING).exists(): raise ValueError('unfinished instruction update: explicit rollback required')
    for path in (state/RECEIPTS).glob('*.json'):
        tx = read_receipt(k, path)
        if (tx['status'] not in ('APPLIED', 'ROLLED_BACK')
                and (rebuild_path is not None or tx['plan']['base'].get('capture', {}).get('operation') == 'rebuild'
                     or tx['plan']['_instructions'].get('first_capture') is not None)):
            raise ValueError('unfinished instruction update receipt: explicit rollback required')
    if rebuild_path is not None and spec_path is not None: raise ValueError('capture rebuild is exclusive of instruction spec')
    combined = rebuild_path is not None or capture.active(k, root, capture_spec)
    bp = capture.plan(k, package, root, components, capture_spec, rebuild_path=rebuild_path) if combined else k.plan(package, root, components)
    _, selected, _ = k.payload(package, components)
    required = {'rules/agent-entry.md', 'tools/kit.py', 'tools/capture_update.py', 'tools/instruction_update.py'}
    if not required <= set(selected): raise ValueError('canonical entry or instruction updater not selected')
    selected['rules/agent-entry.md'].decode('utf-8')
    previous = private_json(k, state/REG)
    if previous and previous.get('spec_sha256') != k.digest(k.encode(previous['spec'])):
        raise ValueError('instruction registration integrity mismatch')
    spec = private_json(k, k.absolute(spec_path), MAX_SPEC) if spec_path is not None else (previous or {}).get('spec')
    if spec is None: raise ValueError('explicit instruction specification required')
    if previous and previous['spec'] != spec: raise ValueError('instruction registration scope changed')
    home, targets = validate_spec(k, root, spec)
    discovery = discovery_guard(k, home, targets)
    homedir = check_home(k, home, root)
    extra = [package, root, homedir]
    if spec_path is not None: extra.append(k.absolute(spec_path))
    context = capture_context(bp, combined)
    if combined:
        extra.extend(k.absolute(p) for p in bp['_capture']['connector']['files'])
        extra.extend([k.absolute(context['registration_root']), k.absolute(context['mapping_path'])])
    # Extra resources may overlap each other (e.g. capture mapping inside registration);
    # only target-v-target and target-v-resource overlap is forbidden here.
    paths = [p for _, p in targets]; disjoint(paths)
    for path in paths:
        for other in extra: disjoint([path, other])
    if previous and any(t['recipe'] in SEED for t, _ in targets) and not (homedir/'owner.json').exists():
        raise ValueError('seed owner binding missing')
    files = host_plan(k, root, targets, registered=previous is not None)
    registration = {'schema': 1, 'spec': spec, 'spec_sha256': k.digest(k.encode(spec))}
    baseline = {name: metadata(k, state/name) for name in (REG, CURRENT)}
    current = private_json(k, state/CURRENT)
    if current and (current.get('root') != str(root) or not re.fullmatch('[a-f0-9]{32}', current.get('id', ''))):
        raise ValueError('invalid instruction lineage')
    if previous and any(e['recipe'] in SEED for e in files):
        if current is None: raise ValueError('seed current receipt missing')
        prior = read_receipt(k, state/RECEIPTS/(current['id']+'.json'))
        for entry in files:
            if entry['recipe'] in SEED:
                path = Path(entry['path'])
                if prior.get('seed_ownership', {}).get(str(path)) != k.object_identity(path):
                    raise ValueError('seed ownership changed')
    for entry in files:
        if entry['recipe'] in SEED and entry['before'] is not None:
            entry['seed_identity'] = k.object_identity(Path(entry['path']))
    binding = {'base_plan_id': bp['plan_id'], 'capture': combined, 'files': files,
               'registration': registration, 'baseline': baseline, 'parent': current,
               'dependencies': fingerprint(k, root, context), 'inventory': inventory(k, root, combined),
               'home': str(home), 'discovery': discovery}
    if bp['status'] != 'NOOP' and len(binding['inventory']) >= MAX_RECEIPTS:
        # Keep room for the delegated child's receipt, so an interrupted update stays recoverable.
        raise ValueError('delegated receipt history is full; archive old receipts first')
    rawreg = k.encode(registration)
    regafter = {'sha256': k.digest(rawreg), 'mode': 0o600}
    binding['registration_after'] = regafter
    if combined and (bp['capture']['changes'] or bp['capture']['registration_changed']):
        first = (first_capture(k, root, bp, home) if capture_spec is not None and baseline[REG]['signature'] == regafter
                 and all(e['before'] == e['after'] for e in files) else None)
        if first is not None:
            binding['first_capture'] = first
        elif not (rebuild_path is not None and bp['capture'].get('operation') == 'rebuild'
                and bp['_capture']['kit']['status'] == 'NOOP'
                and bp['_capture']['connector'].get('operation') == 'rebuild'
                and len(bp['capture']['changes']) == 1
                and bp['capture']['changes'][0]['path'] == str(Path(context['home']) / '.claude/settings.json')
                and bp['capture']['registration_changed']
                and all(e['before'] == e['after'] for e in files)
                and baseline[REG]['signature'] == regafter):
            raise ValueError('instruction update cannot change capture configuration')
    noop = bp['status'] == 'NOOP' and all(e['before'] == e['after'] for e in files) and baseline[REG]['signature'] == regafter
    if not noop:
        for path in [state/CURRENT, state/REG, state/RECEIPTS/'receipt.json', homedir/'lock']:
            # The receipt directory and home state may themselves be created and synced.
            writable(path)
    result = {'status': 'NOOP' if noop else 'PLANNED', 'plan_id': k.digest(k.encode(binding)),
              'root': str(root), 'package': str(package), 'components': list(components), 'base': bp, '_instructions': binding}
    if len(k.encode(result)) > k.MAX - 65536: raise ValueError('instruction receipt preflight too large')
    return result


def public(p):
    if '_instructions' not in p:
        return {key: value for key, value in p.items() if not key.startswith('_')}
    b = p['_instructions']
    return {'status': p['status'], 'plan_id': p['plan_id'], 'root': p['root'],
            'base': capture.public(p['base']),
            'instructions': [{'path': e['path'], 'recipe': e['recipe'], 'before': e['before'], 'after': e['after']} for e in b['files']],
            'registration_changed': b['baseline'][REG]['signature'] != b['registration_after']}


@contextmanager
def locks(k, root, home):
    # A home binding survives rollback intentionally: one writer-root owns these targets.
    agents = k.absolute(home/'.agents')
    if not agents.exists():
        agents.mkdir(mode=0o700); sync_dir(home)
    directory = check_home(k, home, root)
    private_dir(k, directory, create=True)
    state = root/k.STATE; private_dir(k, state, create=True)
    handles = []
    try:
        for path in (directory/'lock', state/'instruction-lock'):
            if path.exists(): private_json_lock(k, path)
            fd = os.open(k.absolute(path), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            handles.append(fd); fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check_home(k, home, root)
        yield directory
    finally:
        for fd in reversed(handles): os.close(fd)


def private_json_lock(k, path):
    k.regular(path)
    s = path.stat()
    if s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) & 0o077:
        raise ValueError('instruction lock must be private and owned')


@contextmanager
def delegate(k, root, ident):
    # Internal in-process ownership, not an environment variable or CLI bypass flag.
    previous = getattr(k, '_instruction_context', None)
    k._instruction_context = (str(root), ident)
    try: yield
    finally: k._instruction_context = previous


def save(k, root, tx):
    directory = root/k.STATE/RECEIPTS; private_dir(k, directory, create=True)
    if len(k.encode({**tx, 'integrity': '0'*64})) > k.MAX: raise ValueError('instruction receipt too large')
    k.write_tx(directory/(tx['id']+'.json'), tx)


def clear_pending(k, root, ident):
    path = root/k.STATE/PENDING
    if path.exists():
        if private_json(k, path) != {'id': ident}: raise ValueError('different pending instruction update')
        path.unlink(); sync_dir(path.parent)


def apply(k, package, root, components, spec_path, capture_spec, expected, exclusive, *, rebuild_path=None):
    if not exclusive: raise ValueError('exclusive writer window required')
    root = k.safe_root(root)
    pre = plan(k, package, root, components, spec_path, capture_spec, rebuild_path=rebuild_path)
    if pre['plan_id'] != expected: raise ValueError('stale instruction update plan')
    if pre['status'] == 'NOOP': return {'status': 'NOOP', 'plan_id': expected}
    with locks(k, root, Path(pre['_instructions']['home'])) as homedir:
        p = plan(k, package, root, components, spec_path, capture_spec, rebuild_path=rebuild_path)
        if p['plan_id'] != expected: raise ValueError('instruction update changed')
        b = p['_instructions']; ident = uuid.uuid4().hex
        for entry in b['files']:
            decode(k, entry['old'], entry['before']); decode(k, entry['new'], entry['after'])
        tx = {'id': ident, 'root': str(root), 'status': 'PREPARED', 'plan': p,
              'base_result': None, 'post_dependencies': None, 'creations': {}}
        if b['parent'] is not None:
            prior = parent_receipt(k, root, b['parent'], b['baseline'][CURRENT]['signature'])
            record = prior.get('creations', {}).get(str(root/k.STATE/CURRENT))
            if record is not None:
                k.require_created(prior, root/k.STATE/CURRENT)
        save(k, root, tx)  # durable complete preimages BEFORE child mutation
        k.atomic(root/k.STATE/PENDING, k.encode({'id': ident}))
        def remember(name, evidence):
            tx['creations'][name] = evidence
            save(k, root, tx)
        if not (homedir/'owner.json').exists():
            data = k.encode({'schema': 1, 'root': str(root)})
            k.guarded_write(homedir/'owner.json', None, {'sha256': k.digest(data), 'mode': 0o600}, data, remember)
        try:
            tx['status'] = 'DELEGATING'; save(k, root, tx)
            with delegate(k, root, ident):
                result = (capture.apply(k, package, root, components, capture_spec, b['base_plan_id'], True, rebuild_path=rebuild_path)
                          if b['capture'] else k.apply(package, root, components, b['base_plan_id']))
            tx['base_result'] = result; save(k, root, tx)
            if result.get('status') not in ('APPLIED', 'NOOP'):
                raise ValueError('delegated update incomplete')
            if result['status'] == 'NOOP' and p['base']['status'] != 'NOOP':
                raise ValueError('unexpected delegated NOOP')
            tx['post_dependencies'] = fingerprint(k, root, capture_context(p['base'], b['capture']))
            tx['status'] = 'BASE_APPLIED'; save(k, root, tx)
            home, targets = validate_spec(k, root, b['registration']['spec'])
            if discovery_guard(k, home, targets) != b['discovery']: raise ValueError('discovery changed during update')
            for entry in b['files']:
                if k.signature(Path(entry['path'])) != entry['before']: raise ValueError('instruction concurrent edit')
                if 'seed_identity' in entry and k.object_identity(Path(entry['path'])) != entry['seed_identity']:
                    raise ValueError('seed ownership changed')
            tx['status'] = 'INSTRUCTIONS_APPLYING'; save(k, root, tx)
            for entry in b['files']:
                if entry['before'] != entry['after']:
                    k.guarded_write(Path(entry['path']), entry['before'], entry['after'], decode(k, entry['new'], entry['after']), remember)
            if b['baseline'][REG]['signature'] != b['registration_after']:
                k.guarded_write(root/k.STATE/REG, b['baseline'][REG]['signature'], b['registration_after'], k.encode(b['registration']), remember)
            current = {'id': ident, 'root': str(root), 'parent': (b['parent'] or {}).get('id'), 'dependencies': tx['post_dependencies']}
            raw = k.encode(current)
            k.guarded_write(root/k.STATE/CURRENT, b['baseline'][CURRENT]['signature'], {'sha256': k.digest(raw), 'mode': 0o600}, raw, remember)
            tx['current_after'] = metadata(k, root/k.STATE/CURRENT)
            tx['seed_ownership'] = {e['path']: k.object_identity(Path(e['path']))
                                    for e in b['files'] if e['recipe'] in SEED}
            for entry in b['files']:
                path = Path(entry['path'])
                if k.signature(path) != entry['after']:
                    raise ValueError('instruction changed before completion')
                if entry['before'] is None:
                    k.require_created(tx, path)
                if entry['recipe'] in SEED and entry['before'] == entry['after']:
                    if tx['seed_ownership'][str(path)] != entry['seed_identity']:
                        raise ValueError('seed ownership changed')
            if k.signature(root/k.STATE/REG) != b['registration_after'] or tx['current_after']['signature']['sha256'] != k.digest(raw):
                raise ValueError('instruction metadata changed before completion')
            if fingerprint(k, root, capture_context(p['base'], b['capture'])) != tx['post_dependencies']:
                raise ValueError('dependency changed before completion')
            tx['status'] = 'APPLIED'; save(k, root, tx); clear_pending(k, root, ident)
            return {'status': 'APPLIED', 'transaction': ident, 'base_transaction': result.get('transaction'), 'plan_id': expected}
        except Exception:
            return {'status': 'BLOCKED', 'phase': tx['status'], 'transaction': ident,
                    'reason': 'Instruction update incomplete; explicit guarded rollback required. No automatic replay.'}


def recovery_state(k, root, history=None):
    """Read-only classification of this child's own instruction-update state.

    Never writes, creates or changes anything. history names receipt ids an
    earlier attempt already saw; None means every PREPARED receipt without
    progress counts as history.
    """
    root = k.safe_root(root)
    st = root / k.STATE
    rel = lambda p: str(Path(p).relative_to(root))
    receipts = {}; txs = {}; plans = {}; paths = []; unproven = []
    def ambiguous():
        return {'state': 'AMBIGUOUS', 'id': None, 'receipts': receipts,
                'paths': [], 'unproven': sorted(set(unproven)), 'plans': plans}
    def result(state, ident):
        return {'state': state, 'id': ident, 'receipts': receipts,
                'paths': sorted(set(paths)), 'unproven': sorted(set(unproven)), 'plans': plans}
    def stray(where, tx):
        """Record '.kit-*' entries in where that are not recorded stages of tx."""
        try:
            where = Path(where)
            if not where.is_dir():
                return
            recorded = {}
            if tx is not None:
                for kind, check in (('creations', k.creation_state), ('restorations', k.restoration_state)):
                    for name, r in tx.get(kind, {}).items():
                        if Path(name).parent == where:
                            recorded[Path(r['stage']).name] = (Path(name), r, check)
            for entry in sorted(where.iterdir()):
                if not entry.name.startswith('.kit-'):
                    continue
                if entry.name in recorded:
                    name, r, check = recorded[entry.name]
                    try:
                        staged = check(name, r) == 'staged'
                    except (ValueError, OSError, KeyError, TypeError):
                        staged = False
                    if staged:
                        # A verified recorded stage of the pending transaction: accounted.
                        try:
                            paths.append(rel(entry))
                        except ValueError:
                            paths.append(str(entry))
                        continue
                try:
                    unproven.append(rel(entry))
                except ValueError:
                    unproven.append(str(entry))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    try:
        rdir = st / RECEIPTS
        if rdir.is_dir():
            paths.append(rel(rdir))
            for entry in sorted(rdir.iterdir()):
                if entry.name.startswith('.kit-'):
                    unproven.append(rel(entry))
                elif re.fullmatch(r'[a-f0-9]{32}\.json', entry.name):
                    tx = read_receipt(k, entry)
                    if tx['id'] != entry.name[:-len('.json')] or tx['root'] != str(root):
                        return ambiguous()
                    receipts[tx['id']] = tx['status']
                    txs[tx['id']] = tx
                    plans[tx['id']] = tx['plan'].get('plan_id')
                    paths.append(rel(entry))
                else:
                    return ambiguous()
        for name in (PENDING, CURRENT, REG, 'instruction-lock'):
            if (st / name).exists():
                paths.append(rel(st / name))
        marker = private_json(k, st / PENDING)
        current = private_json(k, st / CURRENT)
        pending = txs.get(marker.get('id')) if isinstance(marker, dict) else None
        stray(st, pending)
        dirs = []
        for tx in txs.values():
            ins = tx['plan']['_instructions']
            dirs.append(Path(ins['home']) / HOME_STATE)
            for entry in ins['files']:
                dirs.append(Path(entry['path']).parent)
        for d in dict.fromkeys(dirs):
            stray(d, pending)
        if marker is not None:
            if not isinstance(marker, dict) or marker.get('id') not in txs:
                return ambiguous()
            return result('PENDING', marker['id'])
        prepared = [i for i, s in receipts.items() if s == 'PREPARED']
        if any(txs[i].get('base_result') is not None or txs[i].get('creations') for i in prepared):
            return ambiguous()
        if isinstance(current, dict) and receipts.get(current.get('id')) == 'APPLIED':
            return result('COMMITTED', current['id'])
        prepared_new = [i for i in prepared if history is not None and i not in history]
        if len(prepared_new) > 1:
            return ambiguous()
        if len(prepared_new) == 1:
            return result('UNREFERENCED', prepared_new[0])
        rolled = [i for i, s in receipts.items() if s == 'ROLLED_BACK']
        if current is None and rolled and all(s == 'ROLLED_BACK' or i in prepared for i, s in receipts.items()):
            outside = [i for i in rolled if history is None or i not in history]
            ident = outside[0] if len(outside) == 1 else (rolled[0] if len(rolled) == 1 else None)
            return result('ROLLED_BACK', ident)
        if prepared and current is None:
            return result('UNREFERENCED', None)
        if not receipts and current is None:
            return result('CLEAN', None)
        return ambiguous()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ambiguous()


def is_transaction(k, root, ident):
    return bool(ident and re.fullmatch('[a-f0-9]{32}', ident) and (Path(root)/k.STATE/RECEIPTS/(ident+'.json')).exists())


def unstarted_delegation(k, root, tx, candidates):
    """Check whether a delegated update stopped before any child mutation.

    The kit writes its receipt before its pending marker and its marker before any payload
    write, so with the dependency fingerprint (installed and pending records) unchanged and
    every planned change still at its before state, nothing was published. The receipt is
    kept as history. A first capture registration counts only without a new receipt (the child
    writes it before anything else) and with settings.json and the mapping unchanged as well.
    For existing capture, the child saves its receipt before its first write. Require
    intact history and check the kit and connector preimages even on rollback resume.
    """
    b = tx['plan']['_instructions']; first = b.get('first_capture')
    resumed = tx.get('rollback_delegating') is True and tx['status'] in ('ROLLING_BACK', 'RESTORED')
    if not (tx['status'] == 'DELEGATING' or resumed) or tx.get('base_result') is not None:
        return False
    if first is not None:
        if candidates or fingerprint(k, root, capture_context(tx['plan']['base'], True)) != b['dependencies']: return False
        for path, signature in first.items():
            if k.signature(Path(path)) != signature: raise ValueError('rollback target drift: ' + Path(path).name)
        return True
    if b['capture']:
        bp = tx['plan']['base']
        if (candidates or 'base_result' not in tx or 'post_dependencies' not in tx
                or tx['post_dependencies'] is not None
                or inventory(k, root, True) != b['inventory']
                or private_json(k, root/k.STATE/CURRENT) != b['parent']
                or private_json(k, root/k.STATE/PENDING) != {'id': tx['id']}
                or fingerprint(k, root, capture_context(bp, True)) != b['dependencies']):
            return False
        child = bp['_capture']
        kit = child['kit']
        before = kit['before']['files']
        for name in before.keys() | kit['files'].keys():
            if k.signature(root/k.relative(name)) != before.get(name):
                return False
        host = child['connector']
        capture.check_host_preimage(k, child['binding']['spec'], host)
        if bp['capture'].get('operation') == 'rebuild':
            archive = host['archive']
            if k.signature(Path(archive['path'])) != archive['before']:
                return False
        return True
    if fingerprint(k, root, None) != b['dependencies']:
        return False
    for e in tx['plan']['base']['changes']:
        if k.signature(root/k.relative(e['path'])) != e['before']:
            return False
    if not candidates:
        return True
    if len(candidates) != 1:
        return False
    child = k.read_tx(root/k.STATE/'receipts'/(candidates[0]+'.json'))
    if (child['id'] != candidates[0] or child['status'] != 'APPLYING' or child.get('applied') != []
            or child.get('creations') or child.get('restorations')
            or child['plan']['plan_id'] != b['base_plan_id'] or child['plan']['root'] != str(root)):
        return False
    return True


def recover_base(k, root, tx, *, unstarted=False):
    b = tx['plan']['_instructions']; bp = tx['plan']['base']; result = tx.get('base_result') or {}
    if result.get('transaction'):
        ident = result['transaction']
        if ident in b['inventory']: raise ValueError('delegated result references historical transaction')
        candidates = [ident]
    elif bp['status'] == 'NOOP':
        if fingerprint(k, root, capture_context(bp, b['capture'])) != b['dependencies']:
            raise ValueError('NOOP dependency changed')
        return None
    else:
        candidates = sorted(set(inventory(k, root, b['capture'])) - set(b['inventory']))
        prepared = tx['status'] == 'PREPARED' or (tx.get('rollback_prepared') is True and tx['status'] in ('ROLLING_BACK', 'RESTORED'))
        if not candidates and (prepared or unstarted) and fingerprint(k, root, capture_context(bp, b['capture'])) == b['dependencies']:
            return None
        if unstarted_delegation(k, root, tx, candidates):
            return None
        if len(candidates) != 1: raise ValueError('uncertain delegated transaction; manual reconciliation required')
    directory = capture.RECEIPTS if b['capture'] else 'receipts'
    if len(candidates) != 1: raise ValueError('ambiguous delegated receipt')
    child = k.read_tx(root/k.STATE/directory/(candidates[0]+'.json'))
    if child['id'] != candidates[0] or child['plan']['plan_id'] != b['base_plan_id'] or child['plan']['root'] != str(root):
        raise ValueError('delegated receipt ownership mismatch')
    return candidates[0]


def expected_current(k, root, tx):
    b = tx['plan']['_instructions']
    if tx.get('post_dependencies') is None: return None
    raw = k.encode({'id': tx['id'], 'root': str(root), 'parent': (b['parent'] or {}).get('id'), 'dependencies': tx['post_dependencies']})
    return {'signature': {'sha256': k.digest(raw), 'mode': 0o600}, 'bytes': b64(raw)}


def validate_backups(k, tx):
    b = tx['plan']['_instructions']
    for entry in b['files']:
        decode(k, entry['old'], entry['before']); decode(k, entry['new'], entry['after'])
    for entry in b['baseline'].values(): decode(k, entry['bytes'], entry['signature'])


def terminal_cleanup_allowed(k, root, tx, baseid, actual):
    """A child terminal receipt can precede its own pending-marker cleanup.

    Only that exact owned child marker is tolerated; its rollback primitive does
    the cleanup after its normal restored-state verification. No marker is cleared
    here and no different dependency drift is normalized.
    """
    binding = tx['plan']['_instructions']
    directory = capture.RECEIPTS if binding['capture'] else 'receipts'
    child = read_receipt(k, root/k.STATE/directory/(baseid+'.json'))
    if child.get('status') != 'ROLLED_BACK': return False
    pending_path = root/k.STATE/(capture.PENDING if binding['capture'] else 'pending.json')
    if private_json(k, pending_path) != {'id': baseid}: return False
    key = str(pending_path)
    if binding['dependencies'].get(key) is not None: return False
    normalized = dict(actual); normalized[key] = None
    if normalized != binding['dependencies']: return False
    installed = k.current(root)
    for name, signature in installed['files'].items():
        if k.signature(root/k.relative(name)) != signature: return False
    if not binding['capture']:
        if installed != child['before']: return False
        for entry in child['plan']['changes']:
            if k.signature(root/k.relative(entry['path'])) != entry['before']: return False
    return True


def recipe_name(entry):
    """The current known recipe id (a retired id maps to its successor); never the raw registered text."""
    recipe = entry.get('recipe')
    return (known_recipe(recipe) if isinstance(recipe, str) else None) or 'unknown'


def edited_target(n, entry, now, permitted):
    """Name a hand-edited target by position and recipe, never by path; list only the states the plan accepts."""
    short = lambda sig: (sig or {}).get('sha256', 'none')[:12] if sig else 'none'
    expected = ' or '.join(dict.fromkeys(short(sig) for sig in permitted))
    return f"instruction user edit blocks rollback: target {n} recipe {recipe_name(entry)} sha256 {short(now)} expected {expected}"


def verify_restored(k, root, b):
    """After a rollback, every target, the registration and the current metadata must be back at their recorded baseline."""
    for n, entry in enumerate(b['files'], 1):
        if k.signature(Path(entry['path'])) != entry['before']:
            raise ValueError(f'instruction rollback did not restore target {n}')
    if k.signature(root/k.STATE/REG) != b['baseline'][REG]['signature']:
        raise ValueError('instruction rollback did not restore the registration')
    if metadata(k, root/k.STATE/CURRENT) != b['baseline'][CURRENT]:
        raise ValueError('instruction rollback did not restore the current metadata')


def unstarted_capture(k, root, tx, current):
    """A rebuild or first registration of capture stopped before delegation, also without its pending marker."""
    b = tx['plan']['_instructions']; bp = tx['plan']['base']
    retry = tx['status'] in ('ROLLING_BACK', 'RESTORED', 'BASE_ROLLED_BACK') and tx.get('rollback_unstarted') is True
    first = b.get('first_capture') is not None
    if (not (first or bp.get('capture', {}).get('operation') == 'rebuild')
            or not (tx['status'] == 'PREPARED' or retry)
            or tx.get('base_result') is not None or tx.get('post_dependencies') is not None):
        return False
    if (current != b['parent'] or inventory(k, root, b['capture']) != b['inventory']
            or fingerprint(k, root, capture_context(bp, b['capture'])) != b['dependencies']):
        raise ValueError('unstarted instruction rebuild baseline changed')
    if not first:
        archive = bp['_capture']['connector']['archive']
        if k.signature(Path(archive['path'])) != archive['before']:
            raise ValueError('unstarted instruction rebuild archive changed')
    verify_restored(k, root, b)
    return True


def rollback_plan(k, root, ident):
    root = k.safe_root(root)
    if not re.fullmatch('[a-f0-9]{32}', ident): raise ValueError('invalid instruction transaction')
    tx = read_receipt(k, root/k.STATE/RECEIPTS/(ident+'.json'))
    if tx['id'] != ident or tx['root'] != str(root): raise ValueError('instruction receipt mismatch')
    b = tx['plan']['_instructions']; validate_backups(k, tx)
    pending = private_json(k, root/k.STATE/PENDING); current = private_json(k, root/k.STATE/CURRENT)
    if pending and pending != {'id': ident}: raise ValueError('different pending instruction update')
    terminal = tx['status'] == 'ROLLED_BACK'
    unstarted = not terminal and unstarted_capture(k, root, tx, current)
    if tx['status'] == 'APPLIED' and not pending and b.get('first_capture') is not None and captured_projects(root):
        raise ValueError('captured projects block rollback of the first capture registration')
    if terminal:
        if current != b['parent']: raise ValueError('rolled-back instruction lineage changed')
    elif not pending and not unstarted and (current or {}).get('id') != ident:
        raise ValueError('rollback must target current instruction transaction')
    elif pending and current not in (b['parent'], None) and current.get('id') != ident:
        raise ValueError('instruction lineage changed during pending transaction')
    allowed = {e['path'] for e in b['files'] if e['before'] is None}
    allowed.update(str(root/k.STATE/name) for name in (REG, CURRENT) if b['baseline'][name]['signature'] is None)
    allowed.add(str(Path(b['home'])/HOME_STATE/'owner.json'))
    stages = k.creation_rollback(tx, allowed) if not terminal else {}
    restorations = {name: k.restoration_state(name, record)
                    for name, record in tx.get('restorations', {}).items()} if not terminal else {}
    files = []
    for n, entry in enumerate(b['files'], 1):
        now = k.signature(Path(entry['path']))
        permitted = (entry['before'],) if terminal else (entry['before'], entry['after'])
        if now not in permitted: raise ValueError(edited_target(n, entry, now, permitted))
        if now is not None and entry['before'] is None:
            k.require_created(tx, Path(entry['path']))
        files.append({'path': entry['path'], 'current': now})
    regnow = k.signature(root/k.STATE/REG)
    allowedreg = (b['baseline'][REG]['signature'],) if terminal else (b['baseline'][REG]['signature'], b['registration_after'])
    if regnow not in allowedreg: raise ValueError('instruction registration changed')
    if regnow is not None and b['baseline'][REG]['signature'] is None:
        k.require_created(tx, root/k.STATE/REG)
    curmeta = metadata(k, root/k.STATE/CURRENT); wantedcurrent = expected_current(k, root, tx)
    allowedcur = [b['baseline'][CURRENT]] + ([] if terminal or wantedcurrent is None else [wantedcurrent])
    if curmeta not in allowedcur: raise ValueError('instruction current metadata changed')
    if curmeta['signature'] is not None and b['baseline'][CURRENT]['signature'] is None:
        k.require_created(tx, root/k.STATE/CURRENT)
    context = capture_context(tx['plan']['base'], b['capture'])
    actual = fingerprint(k, root, context)
    if terminal or tx['status'] == 'BASE_ROLLED_BACK':
        if actual != b['dependencies']: raise ValueError('restored dependency fingerprint changed')
        baseid = None; bp = None
    else:
        baseid = recover_base(k, root, tx, unstarted=unstarted)
        if tx.get('post_dependencies') and tx['status'] not in ('ROLLING_BACK', 'RESTORED') and actual != tx['post_dependencies']:
            settings = str(Path(context['home'])/'.claude/settings.json') if context else None
            edited = settings in actual and actual[settings] != tx['post_dependencies'].get(settings)
            raise ValueError('newer dependency update blocks rollback' + (': settings.json' if edited else ''))
        if baseid:
            with delegate(k, root, ident):
                bp = capture.rollback_plan(k, root, baseid) if b['capture'] else k.rollback_plan(root, baseid)
            if bp['status'] == 'NOOP' and actual != b['dependencies']:
                if not terminal_cleanup_allowed(k, root, tx, baseid, actual):
                    raise ValueError('delegated rollback NOOP with changed dependencies')
        else:
            bp = None
            if actual != b['dependencies']: raise ValueError('unowned dependency state')
    result = {'status': 'NOOP' if terminal else 'PLANNED', 'transaction': ident, 'files': files,
              'registration_current': regnow, '_current': curmeta, 'creations': stages, 'restorations': restorations, 'base_transaction': baseid, '_base_rollback': bp}
    if unstarted: result['_unstarted_capture'] = True
    result['plan_id'] = k.digest(k.encode(result)); return result


def rollback(k, root, ident, expected, exclusive):
    if not exclusive: raise ValueError('exclusive writer window required')
    root = k.safe_root(root)
    tx = read_receipt(k, root/k.STATE/RECEIPTS/(ident+'.json'))
    with locks(k, root, Path(tx['plan']['_instructions']['home'])):
        p = rollback_plan(k, root, ident)
        if p['plan_id'] != expected: raise ValueError('stale instruction rollback')
        if p['status'] == 'NOOP': clear_pending(k, root, ident); return public(p)
        b = tx['plan']['_instructions']
        if p.get('_unstarted_capture'): tx['rollback_unstarted'] = True
        # Keep the proof that delegation never began; a resumed rollback rechecks inventory and dependencies.
        if tx['status'] == 'PREPARED': tx['rollback_prepared'] = True
        # Likewise for a delegated update that never started (see unstarted_delegation).
        if tx['status'] == 'DELEGATING' and p['base_transaction'] is None: tx['rollback_delegating'] = True
        # Resolve the parent lineage before the first rollback write; a moved lineage start has no receipt.
        prior = parent_receipt(k, root, b['parent'], b['baseline'][CURRENT]['signature'])
        tx['status'] = 'ROLLING_BACK'; save(k, root, tx)
        k.atomic(root/k.STATE/PENDING, k.encode({'id': ident}))
        pinned_files = {entry['path']: entry['current'] for entry in p['files']}
        for path, pinned in pinned_files.items():
            if k.signature(Path(path)) != pinned:
                raise ValueError('instruction changed after rollback plan')
        if (k.signature(root/k.STATE/REG) != p['registration_current']
                or k.signature(root/k.STATE/CURRENT) != p['_current']['signature']):
            raise ValueError('instruction metadata changed after rollback plan')
        k.remove_stages(tx)
        # Every restoring stage is logged before publication; when the parent created the file,
        # point the parent's record at the new inode (also on a resumed run).
        note = k.restoration_log(tx, lambda t: save(k, root, t))
        def restore(path, expected, desired, data):
            record = tx.get('restorations', {}).get(str(path))
            if record is not None:
                k.resume_restoration(path, record)
            else:
                h = note if desired is not None else None
                k.guarded_write(path, expected, desired, data, h, h)
        # Never adopt a newly observed value as the CAS baseline after planning.
        for entry in b['files']:
            expected_before_restore = pinned_files[entry['path']]
            if k.signature(Path(entry['path'])) != expected_before_restore:
                raise ValueError('instruction changed after rollback plan')
            if expected_before_restore != entry['before']:
                if entry['before'] is None:
                    k.require_created(tx, Path(entry['path']))
                restore(Path(entry['path']), expected_before_restore, entry['before'], decode(k, entry['old'], entry['before']))
        for name, pinned in ((REG, p['registration_current']), (CURRENT, p['_current']['signature'])):
            old = b['baseline'][name]
            if k.signature(root/k.STATE/name) != pinned:
                raise ValueError('instruction metadata changed after rollback plan')
            if pinned != old['signature']:
                if old['signature'] is None:
                    k.require_created(tx, root/k.STATE/name)
                restore(root/k.STATE/name, pinned, old['signature'], decode(k, old['bytes'], old['signature']))
        for name, restored in tx.get('restorations', {}).items():
            record = prior.get('creations', {}).get(name)
            if record is not None and k.adopt_restoration(record, name, restored): save(k, root, prior)
        tx['status'] = 'RESTORED'; save(k, root, tx)
        if p['base_transaction']:
            with delegate(k, root, ident):
                if b['capture']:
                    result = capture.rollback(k, root, p['base_transaction'], p['_base_rollback'].get('plan_id'), True)
                else:
                    result = k.rollback(root, p['base_transaction'], p['_base_rollback'].get('plan_id'))
            if result['status'] not in ('ROLLED_BACK', 'NOOP'): raise ValueError('delegated rollback incomplete')
        tx['status'] = 'BASE_ROLLED_BACK'; save(k, root, tx)
        rollback_plan(k, root, ident)  # Verify every restored output before completion.
        verify_restored(k, root, b)     # Strictly: the plan above still accepts the `after` states.
        tx['status'] = 'ROLLED_BACK'; save(k, root, tx)
        clear_pending(k, root, ident)
        return {'status': 'ROLLED_BACK', 'transaction': ident}
