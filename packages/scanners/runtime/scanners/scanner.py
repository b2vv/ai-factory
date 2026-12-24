#!/usr/bin/env python3
"""Explicit, fail-closed local scanners. Stdlib only; importing/validating never calls Docker."""
import argparse
from contextlib import suppress
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
EXIT = {'CLEAN': 0, 'FINDINGS': 1, 'ERROR': 2, 'BLOCKED': 3}
SHA = re.compile(r'^[a-f0-9]{64}$')
PIN = re.compile(r'^[a-z0-9][a-z0-9./_-]*@sha256:[a-f0-9]{64}$')
ENGINE_NAMES = ('semgrep', 'trivy')
SOURCE_EXT = {'.js', '.jsx', '.ts', '.tsx', '.py'}
MAX_FILE = 10 * 1024 * 1024
MAX_TOTAL = 100 * 1024 * 1024
MAX_INPUTS = 10000
EXTERNAL = 'semgrep-rules/'
REVISION = re.compile(r'[0-9a-f]{40}')
DB_REPOSITORIES = ('mirror.gcr.io/aquasec/trivy-db', 'ghcr.io/aquasecurity/trivy-db')
DB_DOWNLOAD_REPOSITORY = DB_REPOSITORIES[1]
CRANE_IMAGE = ('gcr.io/go-containerregistry/crane@sha256:'
               '8ded7b0344751259e3b43b7bdf2b655ba1d2d270cf25b1a0ee8f6f466d13e340')
CRANE_PLATFORM = 'linux/arm64'
CRANE_ENTRYPOINT = '/ko-app/crane'
MANIFEST_BYTES = 1024 * 1024
OCI_MANIFEST = 'application/vnd.oci.image.manifest.v1+json'
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
LEGACY_PIN_FIELDS = {'digest', 'repositories', 'snapshot', 'UpdatedAt'}
CONTENT_PIN_FIELDS = {'manifest_digest', 'layer_digest', 'config_digest', 'repositories', 'snapshot', 'UpdatedAt'}
# Scan inputs are limited to source files and dependency metadata. Token-named middleware is common.
SENSITIVE = re.compile(r'(?i)(secret|credential|private[ _-]?key)')
CREDENTIAL = re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:ghp_|github_pat_|AKIA)[A-Za-z0-9]{16,}')
SAFE_IMAGE_ENV = {'PATH', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
                  'PYTHONPATH', 'PYTHONUNBUFFERED', 'PYTHONDONTWRITEBYTECODE'}


def close_control_fd(fd):
    # These descriptors carry no buffered output. Do not retry a failed close.
    with suppress(OSError):
        os.close(fd)


class Blocked(ValueError):
    pass


def need(condition, reason):
    if not condition:
        raise Blocked(reason)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''):
            h.update(b)
    return h.hexdigest()


def path_entry(path):
    """Return the no-follow stat, or None when the entry is absent."""
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def canonical(value, exists=True):
    p = Path(value)
    need(p.is_absolute() and '..' not in p.parts and not any(c in str(p) for c in '$,\n\r'),
         'explicit absolute path without interpolation required')
    for q in (p, *p.parents):
        info = path_entry(q)
        need(info is None or not stat.S_ISLNK(info.st_mode), 'symlink path refused')
    need(p.resolve() == p, 'noncanonical path refused')
    need(not exists or path_entry(p) is not None, 'required path missing')
    return p


def regular(p, limit=None):
    p = canonical(p)
    s = p.stat()
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, 'regular non-hardlinked file required')
    need(limit is None or s.st_size <= limit, 'input too large')
    return p


def strict_walk(root):
    """Yield each descendant and its no-follow stat, propagating filesystem errors."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def walk(path, fd):
        with os.scandir(fd) as entries:
            for entry in entries:
                info = os.stat(entry.name, dir_fd=fd, follow_symlinks=False)
                need(not stat.S_ISLNK(info.st_mode), 'symlink path refused')
                need(not any(c in entry.name for c in '$,\n\r'), 'unsafe path component')
                child = path / entry.name
                yield child, info
                if stat.S_ISDIR(info.st_mode):
                    child_fd = os.open(entry.name, flags, dir_fd=fd)
                    try:
                        yield from walk(child, child_fd)
                    finally:
                        os.close(child_fd)

    fd = os.open(root, flags)
    try:
        yield from walk(root, fd)
    finally:
        os.close(fd)


def strict_json(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            need(key not in result, 'duplicate JSON key')
            result[key] = value
        return result

    def invalid(_):
        raise Blocked('invalid JSON constant')

    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid)


def bounded_bytes(path, limit=MAX_FILE):
    with regular(path, limit).open('rb') as stream:
        data = stream.read(limit + 1)
    need(len(data) <= limit, 'input too large')
    return data


def read_json(p):
    return strict_json(bounded_bytes(p))


def write_json(p, obj):
    p.write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n')


def install_roots():
    """What this copy must not write into or scan as a whole. The package has its own root beside the kit, so the
    kit is found from there: <kit>-packages/NAME when installed, packages/NAME in a checkout of the repository."""
    package = HERE.parent.parent
    beside = package.parent
    if beside.name.endswith('-packages') and beside.name != '-packages':
        return [beside, beside.with_name(beside.name[:-len('-packages')])]
    if beside.name == 'packages' and path_entry(beside.parent / 'release-manifest.json') is not None:
        return [beside.parent]
    return [package]


def disjoint(*paths):
    for i, p in enumerate(paths):
        for q in paths[i + 1:]:
            need(p != q and p not in q.parents and q not in p.parents, 'paths overlap')


def timestamp(value):
    """Return a UTC-comparable datetime and the nanoseconds below its precision."""
    match = re.fullmatch(
        r'([0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2})'
        r'(?:\.([0-9]{1,9}))?([Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])',
        value if isinstance(value, str) else '')
    need(match is not None, 'invalid DB timestamp')
    whole, fraction, offset = match.groups()
    fraction = (fraction or '').ljust(9, '0')
    zone = '+00:00' if offset.upper() == 'Z' else offset
    try:
        instant = dt.datetime.fromisoformat(f'{whole.upper()}.{fraction[:6]}{zone}')
    except ValueError as error:
        raise Blocked('invalid DB timestamp') from error
    # Truncate for parsing, but compare the remainder at future/expiry and ordering boundaries.
    return instant, int(fraction[6:])


def load_manifest(path=HERE / 'manifest.json'):
    m = read_json(path)
    need(m.get('schema_version') == 1, 'unsupported scanner manifest')
    for name in ('semgrep', 'trivy'):
        e = m['engines'][name]
        need(isinstance(e.get('image'), str) and PIN.fullmatch(e['image']), name + ': reviewed digest pin missing')
        need(e.get('version') and e.get('platform') in ('linux/arm64', 'linux/amd64'), name + ': version/platform missing')
        need(e.get('provenance_review') == 'ACCEPTED' and e.get('review_evidence') and
             e.get('license_review') == 'ACCEPTED', name + ': provenance/license review missing')
    need(m['rules']['review'] == 'ACCEPTED', 'rules review missing')
    need(m['db']['license_review'] == 'ACCEPTED' and m['db'].get('review_evidence'), 'DB terms review missing')
    need(isinstance(m['db']['schema'], int) and m['db']['schema'] > 0, 'DB schema missing')
    need(isinstance(m['db']['max_age_hours'], int) and 0 < m['db']['max_age_hours'] <= 168,
         'invalid DB freshness limit')
    return m


def map_digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def selected_name(name):
    path = Path(name)
    return path.suffix in SOURCE_EXT or path.name in ('package.json', 'yarn.lock')


def safe_relative(name):
    path = Path(name)
    return (bool(path.parts) and not path.is_absolute() and str(path) == name
            and all(not part.startswith('.') for part in path.parts)
            and not any(char in name for char in '\t\n\r,$\x00'))


def tree_files(root, expected=None):
    root = canonical(root)
    need(stat.S_ISDIR(root.stat().st_mode), 'input root must be a real directory')
    files = set()
    parents = {str(parent) for name in expected or () for parent in Path(name).parents}
    def failed(error):
        raise error
    for directory, dirs, names in os.walk(root, onerror=failed):
        base = Path(directory)
        for name in dirs:
            child = base / name
            need(stat.S_ISDIR(child.lstat().st_mode), 'linked input directory')
            need(expected is None or child.relative_to(root).as_posix() in parents,
                 'unexpected input directory')
        for name in names:
            path = regular(base / name)
            files.add(path.relative_to(root).as_posix())
    return files


def rule_selection(m):
    rules = m['rules']
    files = rules['files']
    need(isinstance(files, dict) and 'baseline.yaml' in files and len(files) <= 2000,
         'reviewed baseline required')
    external = {}
    for name, digest in files.items():
        need(safe_relative(name) and isinstance(digest, str) and SHA.fullmatch(digest),
             'invalid rule path/hash')
        if name != 'baseline.yaml':
            need(name.startswith(EXTERNAL) and Path(name).suffix in ('.yml', '.yaml'),
                 'unexpected rules closure')
            external[name.removeprefix(EXTERNAL)] = digest
    need(external, 'external rules not acquired')
    need(REVISION.fullmatch(rules.get('revision', '')), 'reviewed external revision required')
    need(isinstance(rules.get('terms'), str) and rules['terms'].strip()
         and isinstance(rules.get('upstream'), str) and rules['upstream'].startswith('https://'),
         'reviewed rule upstream and terms required')
    notices = rules.get('notices')
    need(isinstance(notices, dict) and not external.keys() & notices.keys()
         and all(safe_relative(n) and Path(n).suffix not in ('.yml', '.yaml')
                 and isinstance(h, str) and SHA.fullmatch(h) for n, h in notices.items()),
         'invalid external notice map')
    return external, notices


def rule_sources(m, external_root, baseline_root=None):
    external, notices = rule_selection(m)
    root = canonical(external_root)
    need(tree_files(root, external.keys() | notices.keys()) == external.keys() | notices.keys(), 'unexpected/missing external rule or notice')
    baseline = (baseline_root or HERE / 'rules') / 'baseline.yaml'
    sources = {'baseline.yaml': baseline}
    sources.update({EXTERNAL + name: root / name for name in external})
    total = 0
    for name, path in sources.items():
        info = regular(path, MAX_FILE).stat()
        total += info.st_size
        need(name == 'baseline.yaml' or stat.S_IMODE(info.st_mode) == 0o444, 'unsealed external rule')
        need(total <= MAX_TOTAL and sha(path) == m['rules']['files'][name], 'rules hash/size mismatch')
    for name, digest in notices.items():
        path = regular(root / name, MAX_FILE)
        need(stat.S_IMODE(path.stat().st_mode) == 0o444 and sha(path) == digest, 'unsealed or changed notice')
    return sources


def rules_files(m, rules_dir=None):
    root = canonical(rules_dir if rules_dir is not None else HERE / 'rules')
    need(stat.S_ISDIR(root.stat().st_mode), 'rules root must be directory')
    files = m['rules']['files']
    need(isinstance(files, dict) and 0 < len(files) <= 2000, 'explicit bounded rules allowlist required')
    total = 0
    for n, h in files.items():
        need(isinstance(n, str), 'invalid rule path')
        rel = Path(n)
        need(not rel.is_absolute() and str(rel) == n and '..' not in rel.parts and
             all(not part.startswith('.') for part in rel.parts), 'unsafe rule relative path')
        need(n == 'baseline.yaml' or (len(rel.parts) > 1 and rel.parts[0] == 'semgrep-rules' and
             rel.suffix in {'.yaml', '.yml'}), 'unexpected rules closure')
        p = regular(root / rel, MAX_FILE)
        total += p.stat().st_size
        need(total <= MAX_TOTAL and isinstance(h, str) and SHA.fullmatch(h) and sha(p) == h,
             'rules hash/size mismatch')
    return files


def stage_rules(m, destination, external_root=None):
    sources = (rule_sources(m, external_root) if external_root is not None else
               {name: HERE / 'rules' / name for name in rules_files(m)})
    for n, source in sources.items():
        h = m['rules']['files'][n]
        dst = destination / n
        dst.parent.mkdir(parents=True, exist_ok=True)
        with dst.open('xb') as stream:
            stream.write(source.read_bytes())
        need(sha(dst) == h and sha(source) == h, 'rules changed during staging')
        dst.chmod(0o444)
    need(tree_files(destination, sources) == set(sources), 'unexpected staged rules')


def source_files(config):
    need(config.get('schema_version') == 1 and config.get('sanitized_inputs_reviewed') is True,
         'explicit sanitized input review required')
    root = canonical(config['root'])
    need(stat.S_ISDIR(root.stat().st_mode), 'source root must be directory')
    selected = config['files']
    need(isinstance(selected, dict) and 0 < len(selected) <= MAX_INPUTS, 'explicit bounded file allowlist required')
    total = 0
    for n, expected in selected.items():
        p = Path(n)
        need(safe_relative(n), 'unsafe selected relative path')
        need(not SENSITIVE.search(n), 'sensitive filename refused')
        need(selected_name(n), 'unsupported input kind')
        f = regular(root / p, MAX_FILE)
        total += f.stat().st_size
        need(total <= MAX_TOTAL and SHA.fullmatch(expected) and sha(f) == expected,
             'source snapshot hash/size mismatch')
        # Conservative rejection, not a universal secret detector. Owner review is also mandatory.
        data = f.read_bytes()
        need(not CREDENTIAL.search(data),
             'possible credential in selected input')
    need(any(Path(n).suffix in SOURCE_EXT for n in selected), 'source coverage empty')
    locks = [n for n in selected if Path(n).name == 'yarn.lock']
    need(locks, 'baseline dependency coverage requires yarn.lock')
    for n in locks:
        parent = str(Path(n).with_name('package.json'))
        need(parent in selected, 'yarn.lock requires paired package.json')
    for name in selected:
        if Path(name).name != 'package.json':
            continue
        p = read_json(root / name)
        need(isinstance(p, dict) and isinstance(p.get('devDependencies'), dict) and p['devDependencies'],
             'baseline requires explicit dev dependency coverage')
    return root, selected, locks


def store_root(value):
    root = canonical(value)
    need(stat.S_ISDIR(root.stat().st_mode) and read_json(root / 'owner.json') == {'owner': 'AI Factory', 'schema_version': 1},
         'Factory-owned DB storage required')
    need(not any(path_entry(p / '.git') is not None for p in (root, *root.parents)), 'DB storage must be outside Git')
    return root


def validate_snapshot(store, snapshot, m, now=None, *, source=None, allow_expired=False):
    store = store_root(store)
    need(isinstance(snapshot, str) and SHA.fullmatch(snapshot), 'explicit content-addressed snapshot required')
    base = canonical(store / snapshot)
    need(stat.S_ISDIR(base.stat().st_mode), 'snapshot missing')
    meta = read_json(base / 'snapshot.json')
    need(isinstance(meta, dict) and meta.get('schema_version') == 1
         and meta.get('engine_image') == m['engines']['trivy']['image'],
         'snapshot engine mismatch')
    need(meta.get('db_source') == (source or m['db'].get('repository')) and isinstance(meta.get('db_source'), str) and PIN.fullmatch(meta['db_source']), 'DB provenance mismatch')
    expected = meta.get('files', {})
    need(isinstance(expected, dict) and set(expected) == {'db/trivy.db', 'db/metadata.json'},
         'invalid DB snapshot closure')
    actual = set()
    for p, info in strict_walk(base):
        mode = info.st_mode
        need(not mode & 0o222, 'snapshot is writable')
        if stat.S_ISDIR(mode):
            need(p == base / 'db', 'unexpected snapshot directory')
        else:
            need(stat.S_ISREG(mode), 'nonregular snapshot entry')
            need(info.st_nlink == 1, 'regular non-hardlinked file required')
            actual.add(str(p.relative_to(base)))
    need(actual == set(expected) | {'snapshot.json'}, 'unexpected snapshot file')
    need(not base.stat().st_mode & 0o222, 'snapshot directory is writable')
    for n, h in expected.items():
        need(SHA.fullmatch(h) and sha(base / n) == h, 'DB snapshot hash mismatch')
    identity = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()
    need(identity == snapshot, 'snapshot identity mismatch')
    db = read_json(base / 'db/metadata.json')
    need(isinstance(db, dict) and db.get('Version') == m['db']['schema'], 'DB schema incompatible')
    now = now or dt.datetime.now(dt.timezone.utc)
    updated = timestamp(db.get('UpdatedAt'))
    oldest = now - dt.timedelta(hours=m['db']['max_age_hours'])
    need(updated <= (now, 0) and (allow_expired or updated >= (oldest, 0)),
         'DB stale or timestamp in future')
    return base, meta


def db_policy(m):
    db = m['db']
    need(tuple(db.get('repositories', ())) == DB_REPOSITORIES and db.get('tag') == '2'
         and db['max_age_hours'] == 24 and db['schema'] == 2, 'unreviewed DB policy')
    return DB_REPOSITORIES


def legacy_pin(pin):
    return isinstance(pin, dict) and set(pin) == LEGACY_PIN_FIELDS


def pin_fields(pin, m):
    repos = db_policy(m)
    legacy = legacy_pin(pin)
    fields = ('digest',) if legacy else ('manifest_digest', 'layer_digest', 'config_digest')
    need(isinstance(pin, dict) and (legacy or set(pin) == CONTENT_PIN_FIELDS)
         and pin['repositories'] == list(repos)
         and all(type(pin[key]) is str and DIGEST.fullmatch(pin[key]) for key in fields)
         and type(pin['snapshot']) is str and SHA.fullmatch(pin['snapshot']), 'invalid DB pin')
    repository = repos[0] if legacy else DB_DOWNLOAD_REPOSITORY
    return repository + '@' + pin[fields[0]], timestamp(pin['UpdatedAt'])


def registry_reader(m):
    reader = m['tools']['registry_reader']
    need(reader['image'] == CRANE_IMAGE and reader['platform'] == CRANE_PLATFORM
         and reader['version'] == 'v0.22.1', 'unreviewed registry reader')
    return reader['image']


def registry_reference(m, reference):
    need(reference in tuple(repo + ':' + m['db']['tag'] for repo in db_policy(m)),
         'unreviewed DB registry reference')
    return reference


def registry_service(m, reference, user):
    return {'image': registry_reader(m), 'user': user, 'entrypoint': [CRANE_ENTRYPOINT],
            'command': ['manifest', registry_reference(m, reference)],
            'environment': {
                'HOME': '/tmp',
                'PATH': '/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin:/ko-app',
                'SSL_CERT_FILE': '/etc/ssl/certs/ca-certificates.crt',
                'KO_DATA_PATH': '/var/run/ko',
            }, 'volumes': []}


def validate_pin(store, pin, m, now=None, *, allow_expired=False):
    source, updated = pin_fields(pin, m)
    base, meta = validate_snapshot(store, pin['snapshot'], m, now, source=source,
                                   allow_expired=allow_expired)
    need(timestamp(read_json(base / 'db/metadata.json')['UpdatedAt']) == updated,
         'DB pin timestamp mismatch')
    return base, meta


def compose_plugin(config):
    """Optional explicit, hash-bound locally installed executable; never read account config."""
    spec = config.get('compose_plugin')
    if spec is None:
        return None
    need(isinstance(spec, dict) and set(spec) == {'path', 'sha256'}, 'invalid Compose plugin declaration')
    path = regular(spec['path'], 64 * 1024 * 1024)
    need(isinstance(spec['sha256'], str) and SHA.fullmatch(spec['sha256']) and
         sha(path) == spec['sha256'] and os.access(path, os.X_OK), 'Compose plugin hash/permission mismatch')
    return path, spec['sha256']


def stage_compose_plugin(config, home):
    pinned = compose_plugin(config)
    if pinned is None:
        return
    path, expected = pinned
    directory = home / 'cli-plugins'; directory.mkdir(mode=0o700)
    target = directory / 'docker-compose'
    data = path.read_bytes()
    need(hashlib.sha256(data).hexdigest() == expected, 'Compose plugin changed during staging')
    with target.open('xb') as stream:
        stream.write(data)
    need(sha(target) == expected, 'Compose plugin staging mismatch')
    target.chmod(0o500)
    write_json(home / 'config.json', {'cliPluginsExtraDirs': [str(directory)]})


def prepare(config, m):
    root, selected, locks = source_files(config)
    compose_plugin(config)
    reports = canonical(config['reports'], exists=False)
    parent = path_entry(reports.parent)
    need(path_entry(reports) is None and parent is not None and stat.S_ISDIR(parent.st_mode),
         'fresh reports directory with existing parent required')
    store = store_root(config['db_store'])
    disjoint(root, reports, store, *install_roots())
    db, snapshot = validate_snapshot(store, config['db_snapshot'], m)
    rules_files(m)
    return root, reports, db, selected, locks, snapshot


def render(m, source, rules, db, reports):
    doc = read_json(HERE / 'compose.yaml')
    for name, s in doc['services'].items():
        s['image'] = m['engines'][name]['image']
        s['platform'] = m['engines'][name]['platform']
        s['user'] = str(os.getuid()) + ':' + str(os.getgid())
        bindings = [(source, '/src', True), (reports, '/reports', False)]
        bindings += [(rules, '/rules', True)] if name == 'semgrep' else [(db, '/cache', True)]
        s['volumes'] = [{'type': 'bind', 'source': str(p), 'target': target,
                         'read_only': ro, 'bind': {'create_host_path': False}} for p, target, ro in bindings]
    return doc


def verify_tmpfs(tmpfs, *, max_bytes=256 * 1024 * 1024):
    """Validate inspect scratch options, accepting reordered flags and byte/unit sizes."""
    need(isinstance(tmpfs, dict) and set(tmpfs) == {'/tmp'}, 'unexpected scratch mounts')
    value = tmpfs['/tmp']
    need(isinstance(value, str), 'invalid scratch options')
    options = [part.strip() for part in value.split(',')]
    flags = set(); size = None
    for option in options:
        if option.startswith('size='):
            need(size is None, 'duplicate scratch size')
            match = re.fullmatch(r'size=([0-9]+)([kKmMgG]?)', option)
            need(match is not None, 'invalid scratch size')
            size = int(match[1]) * (1024 ** {'': 0, 'k': 1, 'm': 2, 'g': 3}[match[2].lower()])
        else:
            need(option in {'rw', 'noexec', 'nosuid', 'nodev'} and option not in flags,
                 'unsafe or duplicate scratch option')
            flags.add(option)
    need({'rw', 'noexec', 'nosuid'} <= flags and size is not None and 0 < size <= max_bytes,
         'scratch must be noexec/nosuid and within the caller size bound')


ABSENT = object()
RESOURCE_LIMITS = {'NanoCpus': 2000000000, 'Memory': 2 * 1024**3,
                   'MemorySwap': 2 * 1024**3, 'PidsLimit': 128}
LOG_OPTIONS = {'max-size': '1m', 'max-file': '1', 'compress': 'false'}
ISOLATION_FIELDS = {
    'ReadonlyRootfs': (True,), 'Privileged': (False,),
    'CapAdd': (None, []), 'CapDrop': (['ALL'],),
    'SecurityOpt': (['no-new-privileges'], ['no-new-privileges:true']),
    'Devices': (ABSENT, None, []), 'DeviceRequests': (ABSENT, None, []),
    'VolumesFrom': (ABSENT, None, []), 'PortBindings': (ABSENT, None, {}),
    'PidMode': ('',), 'IpcMode': ('private',),
    **{key: (value,) for key, value in RESOURCE_LIMITS.items()},
}


def inspect_fields(obj, schema, path='inspect'):
    """Validate named fields with exact types, leaving additional daemon fields alone.

    A dictionary describes nested fields. A tuple enumerates exact alternatives.
    A pair of type and predicate describes values whose allowed set is computed.
    """
    need(type(obj) is dict, 'invalid ' + path)
    for key, rule in schema.items():
        value = obj.get(key, ABSENT)
        field = path + '.' + key
        if type(rule) is dict:
            inspect_fields(value, rule, field)
        elif len(rule) == 2 and isinstance(rule[0], type) and callable(rule[1]):
            need(type(value) is rule[0] and rule[1](value), 'invalid ' + field)
        else:
            need(any(type(value) is type(allowed) and value == allowed for allowed in rule),
                 'invalid ' + field)
    return obj


def inspect_object(objects):
    need(type(objects) is list and len(objects) == 1 and type(objects[0]) is dict,
         'expected one inspect object')
    return objects[0]


def read_inspect(path):
    return inspect_object(read_json(path))


def command_inspect(output):
    # Legacy callers validate command output in memory rather than staging it.
    raw = output.encode('utf-8')
    need(len(raw) <= MAX_FILE, 'inspect output too large')
    return inspect_object(strict_json(raw))


def strings(values):
    return all(type(value) is str for value in values)


def image_inspect(obj, pin, platform, *, image_id=None):
    os_name, architecture = platform.split('/')
    fields = {
        'Id': (image_id,) if image_id is not None else (str, lambda value: re.fullmatch(r'sha256:[a-f0-9]{64}', value) is not None),
        'Os': (os_name,), 'Architecture': (architecture,),
        'Size': (int, lambda value: 0 < value <= 2 * 1024**3),
        'RepoDigests': (list, lambda values: strings(values)
                        and len(values) == len(set(values)) and pin in values),
    }
    return inspect_fields(obj, fields, 'image inspect')['Id']


def read_cid(path):
    val = regular(path, 65).read_bytes()
    need(re.fullmatch(rb'[a-f0-9]{64}\n', val) is not None, 'invalid saved container ID')
    return val[:-1].decode('ascii')


def verify_engine_ids(ids):
    need(set(ids) == set(ENGINE_NAMES), 'exact engine identity keys required')
    need(all(type(cid) is str and SHA.fullmatch(cid) for cid in ids.values()),
         'full engine container IDs required')
    need(len(set(ids.values())) == len(ENGINE_NAMES), 'distinct engine container IDs required')


def verify_start_receipt(work, updater=False):
    targets = {'cid': 'updater'} if updater else {name: name for name in ENGINE_NAMES}
    filename = 'updater-verified.json' if updater else 'verified.json'
    receipt = read_json(work / filename)
    expected = {key: read_cid(work / (name + '.cid')) for key, name in targets.items()}
    need(receipt == expected, 'verification receipt does not match saved container IDs')
    if not updater:
        verify_engine_ids(receipt)
    return [receipt[key] for key in targets]


def identity_fields(cid=None, name=None, owner=None):
    fields = {}
    if cid is not None:
        fields['Id'] = (cid,)
    if name is not None:
        fields['Name'] = ('/' + name,)
    if owner is not None:
        fields['Config'] = {'Labels': {'ai-factory.run': (owner,)}}
    return fields


def state_fields(*, created=False):
    return {
        'Status': ('created' if created else 'exited',),
        'Running': (False,), 'Paused': (False,), 'Restarting': (False,),
        'OOMKilled': (False,), 'Dead': (False,), 'Error': ('',),
        'ExitCode': (0,) if created else (int, lambda value: True),
    }


def inspect_exit_code(state):
    return inspect_fields(state, state_fields(), 'inspect.State')['ExitCode']


def inspect_terminal(obj, cid, *, owner=None, name=None):
    need(type(cid) is str and SHA.fullmatch(cid), 'full terminal container ID required')
    schema = identity_fields(cid, name=name, owner=owner)
    schema['State'] = state_fields()
    return inspect_fields(obj, schema)['State']['ExitCode']


def inspect_binds(mounts):
    """Allow Docker to omit the declared /tmp from the Mounts list."""
    need(type(mounts) is list, 'invalid inspect mounts')
    binds = []
    scratch = 0
    for mount in mounts:
        inspect_fields(mount, {'Type': ('bind', 'tmpfs')}, 'inspect.Mounts[]')
        if mount['Type'] == 'bind':
            inspect_fields(mount, {'Source': (str, lambda value: value != ''),
                                   'Destination': (str, lambda value: value != ''),
                                   'RW': (bool, lambda value: True)}, 'inspect bind')
            binds.append(mount)
        else:
            inspect_fields(mount, {'Source': ('',), 'Destination': ('/tmp',),
                                   'RW': (True,)}, 'inspect tmpfs')
            scratch += 1
    need(scratch <= 1, 'duplicate scratch mount')
    return binds


def inspect_environment(values, required, allowed):
    env = {}
    for assignment in values:
        need(type(assignment) is str, 'invalid environment assignment')
        key, separator, value = assignment.partition('=')
        need(separator == '=' and key != '' and env.get(key, ABSENT) is ABSENT,
             'invalid or duplicate environment name')
        env[key] = value
    return set(env) <= set(required) | allowed and all(
        type(v) is str and k in env and env[k] == v for k, v in required.items())


def verify_container(obj, service, image_id, *, path_identity=None, route='engine',
                     cid=None, name=None, owner=None, log=False):
    identify = canonical if path_identity is None else path_identity
    helper = route == 'helper'
    updater = route == 'updater'
    registry = route == 'registry'
    targets = {v['target'] for v in service['volumes']}
    # The renderer pins access per destination. Reject malformed expectation
    # evidence before deriving any writable flags from it.
    for volume in service['volumes']:
        mode = volume.get('read_only')
        need(type(mode) is bool, 'invalid expected read_only')
        if route in ('engine', 'semgrep', 'trivy'):
            need(volume['target'] in {'/src', '/rules', '/cache', '/reports'} and
                 mode is (volume['target'] != '/reports'), 'unexpected engine mount policy')
    need(len(targets) == len(service['volumes']), 'duplicate expected mount destination')
    scan_targets = {'semgrep': {'/src', '/rules', '/reports'}, 'trivy': {'/src', '/cache', '/reports'}}
    if route in scan_targets:
        need(targets == scan_targets[route], 'unexpected scan bind destinations')
    expected = {(str(identify(v['source'])), v['target'], not v['read_only']) for v in service['volumes']}

    def matching_binds(mounts):
        binds = inspect_binds(mounts)
        actual = {(str(identify(v['Source'])), v['Destination'], v['RW']) for v in binds}
        return len(binds) == len(expected) and actual == expected

    def scratch(tmpfs):
        max_mib = 16 if registry else (1024 if updater else 256)
        verify_tmpfs(tmpfs, max_bytes=max_mib * 1024**2)
        return True

    schema = identity_fields(cid, name, owner)
    config = schema.setdefault('Config', {})
    config.update({
        'Image': (str, lambda value: value == service['image']),
        'User': (str, lambda value: value == service['user']),
        'Entrypoint': (list, lambda values: strings(values) and values == service['entrypoint']),
        'Cmd': (list, lambda values: strings(values) and values == service['command']),
        'Env': (list, lambda values: inspect_environment(
            values, service['environment'], set() if helper or registry else SAFE_IMAGE_ENV)),
    })
    # Only the helper and engines set an explicit working directory.
    if not (updater or registry):
        config['WorkingDir'] = ('/src',)
    tmpfs = ({'/tmp': 'rw,noexec,nosuid,size=256m'},) if helper else (dict, scratch)
    host = dict(ISOLATION_FIELDS, NetworkMode=('bridge' if updater or registry else 'none',), Tmpfs=tmpfs)
    if registry:
        config.update(Tty=(False,), Volumes=(ABSENT, None, {}), WorkingDir=('',))
        host.update(Binds=(ABSENT, None, []), Mounts=(ABSENT, None, []), AutoRemove=(False,))
    if log:
        host['LogConfig'] = {'Type': ('local',), 'Config': (LOG_OPTIONS,)}
    schema.update(Image=(str, lambda value: value == image_id), HostConfig=host, Mounts=(list, matching_binds))
    if helper:
        schema['Platform'] = ('linux',)
    if cid is not None:
        schema['State'] = state_fields(created=True)
    inspect_fields(obj, schema)
    return obj


def classify(name, report, code, selected, root):
    if code != 0 or not isinstance(report, dict):
        return 'ERROR'
    if name == 'semgrep':
        if not isinstance(report.get('results'), list) or report.get('errors') != []:
            return 'ERROR'
        paths = report.get('paths')
        if not isinstance(paths, dict): return 'ERROR'
        scanned = paths.get('scanned')
        if not isinstance(scanned, list) or any(not isinstance(p, str) for p in scanned): return 'ERROR'
        if any(not isinstance(r, dict) or not isinstance(r.get('check_id'), str) or not r['check_id'] for r in report['results']): return 'ERROR'
        required = {n for n in selected if Path(n).suffix in SOURCE_EXT}
        normalized = {p.removeprefix('/src/').removeprefix('./') for p in scanned}
        if not required <= normalized:
            return 'ERROR'
        return 'FINDINGS' if report['results'] else 'CLEAN'
    if type(report.get('SchemaVersion')) is not int or report['SchemaVersion'] != 2 or not isinstance(report.get('Results'), list):
        return 'ERROR'
    results = report['Results']
    def text_field(obj, key):
        return isinstance(obj.get(key), str) and bool(obj[key].strip())
    for result in results:
        if not isinstance(result, dict) or not all(text_field(result, k) for k in ('Target', 'Type')):
            return 'ERROR'
        packages = result.get('Packages')
        # This baseline explicitly requests inventory with --list-all-pkgs.
        # Omitted/null inventory is not evidence of a completed dependency scan.
        if not isinstance(packages, list) or any(
                not isinstance(p, dict) or not all(text_field(p, k) for k in ('Name', 'Version'))
                for p in packages):
            return 'ERROR'
        vulnerabilities = result.get('Vulnerabilities')
        # Trivy may omit or emit null for an empty optional vulnerability collection.
        # Only those forms and an actual list are accepted, never falsey {} or "".
        if vulnerabilities is not None and (
                not isinstance(vulnerabilities, list) or any(
                    not isinstance(v, dict) or not all(text_field(v, k) for k in
                                                     ('VulnerabilityID', 'PkgName', 'InstalledVersion'))
                    for v in vulnerabilities)):
            return 'ERROR'
    for lock in (n for n in selected if Path(n).name == 'yarn.lock'):
        matches = [r for r in results if r.get('Target', '').removeprefix('/src/').removeprefix('./') == lock]
        if len(matches) != 1 or matches[0].get('Type') != 'yarn' or not matches[0].get('Packages'):
            return 'ERROR'
        packages = matches[0]['Packages']
        dev = read_json(root / Path(lock).with_name('package.json'))['devDependencies']
        # No zero-findings PASS if any direct dev dependency vanished from scanner inventory.
        if not set(dev) <= {p.get('Name') for p in packages}:
            return 'ERROR'
    return 'FINDINGS' if any(r.get('Vulnerabilities') for r in results) else 'CLEAN'


def docker_call(prefix, args, env, timeout=600):
    return subprocess.run(prefix + args, env=env, capture_output=True, text=True, timeout=timeout, check=False)


def run_scan(config, m, socket):
    need(config.get('compose_plugin') is not None, 'scan needs a pinned compose_plugin')
    root, reports, db, selected, locks, snapshot = prepare(config, m)
    need(str(socket).startswith('/'), 'explicit local Docker socket required')
    # No Docker call happens before all validation. Never pull or build.
    reports.mkdir(mode=0o700)
    outcome = {'status': 'ERROR', 'runtime_acceptance': 'NOT_ESTABLISHED', 'engines': {},
               'input_hashes': selected, 'manifest_sha256': sha(HERE / 'manifest.json'),
               'snapshot': snapshot, 'image_pins': {k: v['image'] for k, v in m['engines'].items()}}
    with tempfile.TemporaryDirectory(prefix='factory-scan-') as temp:
        work = Path(temp).resolve()
        source, rules = work / 'source', work / 'rules'
        source.mkdir(); rules.mkdir(); (work / 'home').mkdir()
        stage_compose_plugin(config, work / 'home')
        for n, h in selected.items():
            src = regular(root / n, MAX_FILE)
            need(sha(src) == h, 'source changed before staging')
            dst = source / n; dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes()); need(sha(dst) == h, 'source changed during staging'); dst.chmod(0o444)
        stage_rules(m, rules)
        doc = render(m, source, rules, db, reports)
        compose = work / 'compose.json'; write_json(compose, doc)
        write_json(reports / 'resolved-compose.json', doc)
        project = 'factory-scan-' + uuid.uuid4().hex
        env = {'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin', 'HOME': str(work / 'home'),
               'DOCKER_CONFIG': str(work / 'home'), 'COMPOSE_DISABLE_ENV_FILE': '1'}
        prefix = ['docker', '--host', 'unix://' + str(socket)]
        cp = ['compose', '--project-name', project, '--project-directory', str(work), '-f', str(compose)]
        created = False
        try:
            images = {}
            for name, service in doc['services'].items():
                r = docker_call(prefix, ['image', 'inspect', service['image']], env)
                need(r.returncode == 0, 'pinned image not available locally')
                images[name] = image_inspect(command_inspect(r.stdout), service['image'], service['platform'])
            created = True  # cleanup also on partial create
            r = docker_call(prefix, cp + ['create', '--pull', 'never', '--no-build'], env)
            need(r.returncode == 0, 'container creation failed')
            verified = {}
            for name, service in doc['services'].items():
                r = docker_call(prefix, cp + ['ps', '--all', '--quiet', '--no-trunc', name], env)
                ids = r.stdout.split()
                need(r.returncode == 0 and len(ids) == 1 and re.fullmatch('[a-f0-9]{64}', ids[0]), 'container identity missing')
                cid = ids[0]
                r = docker_call(prefix, ['inspect', cid], env)
                need(r.returncode == 0, 'container inspect failed')
                obj = verify_container(command_inspect(r.stdout), service, images[name], cid=cid, route=name)
                verified[name] = obj
            verify_engine_ids({name: obj['Id'] for name, obj in verified.items()})
            for name, obj in verified.items():
                cid = obj['Id']
                write_json(reports / (name + '-inspect.json'), obj)
                validate_snapshot(config['db_store'], config['db_snapshot'], m)
                r = docker_call(prefix, ['start', '--attach', cid], env)
                # Attach return code is not trusted as the container exit status.
                exit_result = docker_call(prefix, ['inspect', cid], env)
                need(exit_result.returncode == 0, 'final state unavailable')
                exit_code = inspect_terminal(command_inspect(exit_result.stdout), cid)
                report_path = reports / (name + '.json')
                result = classify(name, read_json(report_path), exit_code, selected, root)
                if r.returncode != 0:
                    result = 'ERROR'
                outcome['engines'][name] = {'status': result, 'exit_code': exit_code,
                                            'report_sha256': sha(report_path)}
            validate_snapshot(config['db_store'], config['db_snapshot'], m)
            source_files(config)  # detect changes to original snapshot too
            statuses = [e['status'] for e in outcome['engines'].values()]
            outcome['status'] = 'ERROR' if 'ERROR' in statuses else ('FINDINGS' if 'FINDINGS' in statuses else 'CLEAN')
        except Blocked as e:
            outcome.update(status='BLOCKED', reason=str(e))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            outcome.update(status='ERROR', reason='execution or structured report failure')
        finally:
            if created:
                try:
                    r = docker_call(prefix, cp + ['down', '--timeout', '5'], env)
                    if r.returncode != 0:
                        outcome.update(status='ERROR', reason='scoped container cleanup failed', project=project)
                except (OSError, subprocess.SubprocessError):
                    outcome.update(status='ERROR', reason='scoped cleanup outcome unknown', project=project)
    write_json(reports / 'result.json', outcome)
    return outcome


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('action', choices=['validate', 'scan'])
    ap.add_argument('--config', type=Path, required=True)
    ap.add_argument('--execute', action='store_true')
    ap.add_argument('--socket', type=Path)
    a = ap.parse_args()
    try:
        config = read_json(canonical(a.config)); m = load_manifest()
        if a.action == 'scan':
            need(a.execute and a.socket, 'scan needs explicit --execute and local --socket')
            result = run_scan(config, m, a.socket)
        else:
            prepare(config, m)
            result = {'status': 'VALIDATED', 'runtime_acceptance': 'NOT_RUN'}
    except Blocked as e:
        result = {'status': 'BLOCKED', 'reason': str(e)}
    except (OSError, ValueError, KeyError, TypeError):
        result = {'status': 'ERROR', 'reason': 'invalid input/configuration'}
    print(json.dumps(result, indent=2))
    return EXIT.get(result['status'], 0)


if __name__ == '__main__':
    raise SystemExit(main())
