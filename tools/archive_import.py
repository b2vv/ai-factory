"""Take a private restore set from an explicitly selected, running Compose archive."""
import datetime
import io
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex
import shutil
import stat
import tarfile
import tempfile
import time
from urllib.parse import urlsplit, unquote

import archive_backup as backup
import archive_init as init
import export_release

Blocked = init.Blocked
DATA = {'postgres': '/var/lib/postgresql/data', 'mongo': '/data/db'}
PASSWORD = {'postgres': 'POSTGRES_PASSWORD_FILE', 'mongo': 'MONGO_INITDB_ROOT_PASSWORD_FILE'}


def require(ok, message):
    if not ok:
        raise Blocked(message)


def inspect(engine, ident, *, full=False, foreign_name=None):
    template = '{{json .}}' if full else '[{{json .Id}},{{json .State}},{{json .Mounts}}]'
    result = engine.run('container', 'inspect', '--format', template, ident)
    if result is None or result.returncode:
        if foreign_name is not None:
            current = engine.listed('container')
            if foreign_name not in current and all(row[2] != ident for row in current.values()):
                return None
        raise Blocked('cannot inspect an archive container')
    c = json.loads(result.stdout)
    if not full:
        actual, state, mounts = c
        c = dict(Id=actual, State=state, Mounts=mounts)
    require(c['Id'] == ident, 'container replaced during inspection')
    return c


def mounts(c):
    return {m['Destination']: m for m in c['Mounts'] or []}


def mounted(c, path):
    require(isinstance(path, str) and path.startswith('/') and '..' not in PurePosixPath(path).parts,
            'expected an absolute container path')
    parts = PurePosixPath(path)
    table = mounts(c)
    for prefix in (parts, *parts.parents):
        if str(prefix) in table:
            m = table[str(prefix)]
            require(m['Type'] in ('bind', 'volume'), 'expected a bind or volume')
            return m
    raise Blocked('missing mount for archive data or credentials')


def shares(c, sources):
    for m in c['Mounts'] or []:
        if m['Type'] in ('bind', 'volume'):
            path = PurePosixPath(m.get('Name') or m['Source'])
            if any(path.is_relative_to(s) or PurePosixPath(s).is_relative_to(path) for s in sources):
                return True
    return False


def validate(origin):
    def strings(items):
        return all(isinstance(v, str) and v.strip() for v in items)

    def timestamp(value):
        if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z', value):
            return False
        try:
            datetime.datetime.strptime(value[:19], '%Y-%m-%dT%H:%M:%S')
            return not value.startswith('0001-')
        except ValueError:
            return False

    def mount_key(value):
        if value.startswith('/'):
            return value != '/' and '..' not in PurePosixPath(value).parts
        return re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*', value)

    require(isinstance(origin, dict) and origin.keys() == {'engine_id', 'project', 'containers', 'mounts'}
            and strings([origin['engine_id'], origin['project']])
            and re.fullmatch(r'[a-z0-9][a-z0-9_-]*', origin['project'])
            and origin['project'] != init.PREFIX
            and isinstance(origin['mounts'], list) and len(origin['mounts']) == 3 and strings(origin['mounts'])
            and len(set(origin['mounts'])) == 3
            and all(mount_key(p) for p in origin['mounts'])
            and isinstance(origin['containers'], dict) and origin['containers'].keys() == set(init.SERVICES)
            and all(isinstance(v, dict) and v.keys() == {'id', 'finished_at'} and strings(v.values())
                    and timestamp(v['finished_at']) and re.fullmatch('[0-9a-f]{64}', v['id'])
                    for v in origin['containers'].values())
            and len({v['id'] for v in origin['containers'].values()}) == 3, 'invalid imported_from')


def guard(engine, origin):
    validate(origin)
    left = {}
    for key, source in zip((*DATA, 'factory'), origin['mounts']):
        service = origin['containers'][key]
        left[service['id']] = service['finished_at'], source
    for name, (_, project, ident) in engine.listed('container').items():
        c = inspect(engine, ident, foreign_name=None if ident in left else name)
        if c is None:
            continue
        state = c['State']
        if ident in left:
            finished, expected = left.pop(ident)
            require(expected in {m.get('Name') or m['Source'] for m in mounts(c).values()}, 'original data mount differs')
            require(project == origin['project'] and state['Status'] == 'exited'
                    and state['FinishedAt'] == finished, 'original archive ran or changed since import')
        elif state['Status'] != 'exited' and shares(c, origin['mounts']):
            raise Blocked('another container uses original archive data')
    require(not left, 'original archive container missing or replaced')


def start_command(context, containers):
    start = ['docker', '--context', context, 'start']
    databases = shlex.join(start + [containers[k]['id'] for k in ('postgres', 'mongo')])
    server = shlex.join(start + [containers['factory']['id']])
    return databases + '\n# Wait for both databases to be ready, then start the server.\n' + server


def rollback(folder, record, origin):
    down = shlex.join(['docker', '--context', record['context'], 'compose', '-p', init.PREFIX, '-f', str(folder / init.COMPOSE), 'down'])
    context = record['context'] if record['engine_id'] == origin['engine_id'] else 'ORIGINAL_CONTEXT'
    return ('Turns recorded since restore stay only in the new volumes. To go back, run\n%s\n'
            'Move %s aside, then run\n%s' % (down, shlex.quote(str(folder)), start_command(context, origin['containers'])))


def flags(args):
    values = {}
    args = iter(args)
    for arg in args:
        key, eq, value = arg.partition('=')
        if key.startswith('--'):
            key = key[1:]
        require(key not in values, 'duplicate factory flag')
        if key in ('-dev-allow-nonloopback', '-session-extracts'):
            require(not eq or value in ('true', 'false'), 'invalid boolean flag')
            values[key] = not eq or value == 'true'
        elif key in ('-state', '-config', '-operator-token', '-listen'):
            values[key] = value if eq else next(args, '')
            require(values[key] and not values[key].startswith('-'), 'missing value of ' + key)
        else:
            raise Blocked('unsupported factory flag ' + (key if re.fullmatch(r'--?[\w-]+', key) else '(argument)'))
    require(all(k in values for k in ('-state', '-config', '-operator-token')), 'missing factory paths')
    return values


def read(engine, ident, path):
    data = engine.do('cp', ident + ':' + path, '-', quote=False)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        member = tar.next()
        require(member and member.isfile() and 0 < member.size <= 1024 * 1024, 'empty or invalid archive file')
        return tar.extractfile(member).read().decode()


def setup(engine, containers, options):
    c = containers['factory']
    raw = {}
    for name, key in [('config.json', '-config'), ('operator.json', '-operator-token')]:
        mounted(c, options[key])
        raw[name] = read(engine, c['Id'], options[key])
    operator = json.loads(raw['operator.json'])
    require(operator.get('id') == 'operator' and isinstance(operator.get('secret'), str)
            and operator['secret'].strip(), 'invalid operator')
    config = json.loads(raw['config.json'])
    require(all(config.get(k) is True for k in ('mongo_enabled', 'postgres_enabled', 'capture_enabled')), 'enable both databases and capture')
    secret = {'operator': operator['secret']}
    for db, key, scheme, port in [('postgres', 'postgres_dsn', 'postgres', 5432), ('mongo', 'mongo_uri', 'mongodb', 27017)]:
        url = urlsplit(config[key])
        require(not any(c.isspace() for c in config[key]) and url.scheme == scheme
                and url.hostname == db and url.port == port and url.username and url.password,
                'invalid ' + db + ' host, port or credentials')
        require(not re.search(r'%(?![0-9a-fA-F]{2})', url.password), 'invalid escape in database password')
        secret[db] = unquote(url.password, errors='strict')
        c = containers[db]
        paths = [v.split('=', 1)[1] for v in c['Config']['Env'] if v.startswith(PASSWORD[db] + '=')]
        if not paths:
            paths = [d for d, m in mounts(c).items() if d.startswith('/run/secrets/')
                     and any('bootstrap' in Path(value).name for value in (d, m.get('Name') or m['Source']))]
        require(len(paths) == 1, 'expected one bootstrap password for ' + db)
        mounted(c, paths[0])
        password = read(engine, c['Id'], paths[0]).removesuffix('\n')
        require(password.strip(), 'empty bootstrap password for ' + db)
        secret[db + ' root'] = password
    files = init.setup_files(secret)
    files['server-config'] = ('/config', [(name, text, 0, 0o400) for name, text in raw.items()])
    return files, raw['operator.json']


def ready(c):
    state = c['State']
    health = state.get('Health') or {}
    return (state['Status'] == 'running' and not state.get('Paused') and not state.get('Restarting')
            and health.get('Status', 'healthy') == 'healthy')


def listen_port(address):
    message = 'expected a non-loopback -listen address with a valid port'
    match = re.fullmatch(r'(?:\[([0-9a-fA-F:.]+)\]|([0-9.]+)):([0-9]{1,5})', address)
    require(match, message)
    try:
        host = ipaddress.ip_address(match[1] or match[2])
    except ValueError:
        raise Blocked(message) from None
    port = int(match[3])
    require((host.version == 6) == bool(match[1]), message)
    if isinstance(host, ipaddress.IPv6Address):
        host = host.ipv4_mapped or host
    require(not host.is_loopback and 1 <= port <= 65535, message)
    return str(port) + '/tcp'


def discover(engine, project, dest):
    found, others = {}, []
    listed = engine.listed('container')

    def refuse(message):
        leftovers = sorted(str(p) for p in dest.iterdir() if p.name.endswith(('.partial', '.start.txt')))
        hint = '. Check the previous import: ' + ', '.join(leftovers) if leftovers else ''
        raise Blocked(message + hint)

    if sum(label == project for _, label, _ in listed.values()) != 3:
        refuse('expected three Compose services')
    for name, (_, label, ident) in listed.items():
        if label != project:
            c = inspect(engine, ident, foreign_name=name)
            if c is not None and c['State']['Status'] not in ('created', 'exited'):
                others.append(c)
            continue
        c = inspect(engine, ident, full=True)
        roles = [role for role, path in DATA.items() if path in mounts(c)]
        if c['Path'] == '/factory':
            roles.append('factory')
        require(len(roles) == 1 and roles[0] not in found, 'ambiguous or unexpected Compose service')
        if c['HostConfig']['RestartPolicy']['Name'] == 'always':
            command = shlex.join(['docker', '--context', engine.context, 'update', '--restart', 'unless-stopped', ident])
            refuse(roles[0] + ' would restart with Docker. Run ' + command)
        if not ready(c):
            refuse('all original services must be running and healthy')
        found[roles[0]] = c
    require(found.keys() == set(init.SERVICES), 'expected one running factory, postgres and mongo')
    factory = found['factory']
    for item in factory['Config']['Env'] or []:
        key = item.partition('=')[0]
        if key.startswith('STORAGE_'):
            raise Blocked('unsupported factory environment: ' + re.sub(r'\W.*', '', key))
    options = flags(factory['Args'])
    ports = factory['NetworkSettings']['Ports']
    bindings = ports.get(listen_port(options.get('-listen', ''))) or []
    require(len(bindings) == 1 and bindings[0]['HostIp'] == '127.0.0.1'
            and sum(len(rows or []) for rows in ports.values()) == 1, 'publish factory -listen only on 127.0.0.1')
    paths = dict(DATA, factory=options['-state'])
    sources = []
    for service, path in paths.items():
        mount = mounted(found[service], path)
        sources.append(mount.get('Name') or mount['Source'])
    require(len(set(sources)) == 3 and '/' not in sources, 'expected three distinct archive data mounts')
    require(not any(shares(c, sources) for c in others), 'another container uses archive data')
    return found, options, paths, sources, int(bindings[0]['HostPort'])


def bind_size(factory, path):
    mount = mounted(factory, path)
    if mount['Type'] != 'bind':
        return None
    root = Path(mount['Source']) / PurePosixPath(path).relative_to(mount['Destination'])
    try:
        for parent in reversed(root.parents):
            if parent.is_symlink():
                return None
        if not stat.S_ISDIR(root.lstat().st_mode):
            return None
        total = 0
        pending = [root]
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(entry.path)
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
        return total
    except OSError:
        return None


def preview(a, home, root):
    folder = init.folder_of(home)
    if os.path.lexists(folder / init.RECORD) and init.read_record(folder)['state'] == 'UPDATING':
        raise init.Blocked(init.RESUME_UPDATE)
    manifest = init.storage_manifest()
    require(manifest.is_file(), 'the storage package is missing: run import from a checkout of the repository')
    require(root.is_dir() and not os.path.lexists(folder / init.RECORD) and not init.without_record(folder),
            'import needs a kit and no managed archive')
    dest = backup.destination(a.to, folder, root)
    require(re.fullmatch(r'[a-z0-9][a-z0-9_-]*', a.compose_project) and a.compose_project != init.PREFIX,
            'choose a different, valid Compose project')
    notes = [backup.WARNING, 'The original archive stays stopped on success.']
    engine, target = backup.select_engine(home, a.context, None, notes, ('Compose', 'buildx'))
    found, options, paths, sources, port = discover(engine, a.compose_project, dest)
    config = init.projects.private_json(root / init.kit.STATE / init.archive.CONFIG)
    require(config and init.archive.check_endpoint(config) == 'http://127.0.0.1:%d' % port, 'archive.json missing or factory port differs')
    require(1024 <= port <= 65535, 'factory must use an unprivileged host port')
    binds = [m['Source'] for c in found.values() for m in mounts(c).values() if m['Type'] == 'bind']
    require(not any(backup.host.inside_same(place, Path(s)) for place in (folder, dest) for s in binds),
            'keep the destination outside original data')
    for field in ('capture_dir', 'search_dir'):
        if isinstance(config.get(field), str) and config[field]:
            notes.append('Keep the original project credentials in ' + config[field])
    setup_files, operator = setup(engine, found, options)
    pins = json.loads((manifest.parent / init.IMAGES).read_bytes())['runtime_images']
    for db, binary in [('postgres', 'postgres'), ('mongo', 'mongod')]:
        version = pins[db]['ref'].split(':')[-1]
        answer = engine.do('exec', found[db]['Id'], binary, '--version', quote=False).decode()
        require(re.search(r'(?:PostgreSQL\) |db version v)' + re.escape(version) + r'(?=\s|$)', answer), db + ' version differs from ' + version)
    sizes = {}
    for service, path in paths.items():
        r = engine.run('exec', found[service]['Id'], 'du', '-sk', path)
        if r and not r.returncode and re.match(rb'^\d+\s', r.stdout):
            sizes[service] = int(r.stdout.split()[0]) * 1024
        elif service == 'factory':
            size = bind_size(found[service], path)
            if size is not None:
                sizes[service] = size
        if service not in sizes:
            notes.append('Unknown size of ' + service + ' data.')
    need = sum(sizes.values()) + backup.RESERVE
    free = shutil.disk_usage(dest).free
    require(free >= need, 'free at least %d bytes for the import' % need)
    notes.append('Allow extra space for the server image, tar headers and Docker build cache.')
    facts = {k: [c['Id'], c['State']['StartedAt'], sorted(c['Mounts'], key=lambda m: m['Destination'])]
             for k, c in found.items()}
    release = backup.checksum(manifest)
    approval = backup.host.preview_id(['import', str(home), str(root), str(dest), init.detect.same_folder(dest), target,
                                       a.compose_project, facts, options, port, release, setup_files])
    result = dict(status='PREVIEW', preview_id=approval, target=str(dest), volumes=sizes, required=need,
                  reserve=backup.RESERVE, free=free, notes=notes)
    record = dict(target, schema=1, kit=str(root), port=port, state='HEALTHY', run=secrets.token_hex(16),
                  started=init.now(), healthy=init.now(), release=release)
    if options.get('-session-extracts'):
        record['server_flags'] = ['-session-extracts']
    return result, Source(engine, a.compose_project, record, found, sources, paths, setup_files, operator, result)


def root_owned(source, path):
    """Repack one entry at a time. Keep link targets, timestamps and permissions."""
    with source, os.fdopen(os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600), 'wb') as out:
        with tarfile.open(fileobj=source, mode='r|') as src, tarfile.open(fileobj=out, mode='w|') as dst:
            for member in src:
                member.uid = member.gid = 0
                member.uname = member.gname = ''
                for key in ('uid', 'gid', 'uname', 'gname'):
                    member.pax_headers.pop(key, None)
                dst.addfile(member, src.extractfile(member) if member.isfile() else None)
                src.members.clear()
                dst.members.clear()
            require(src.fileobj.read(512) == bytes(512), 'incomplete state tar')
        out.flush()
        os.fsync(out.fileno())
    return dict(size=path.stat().st_size, sha256=backup.checksum(path))


class Source:
    stopping = False

    def __init__(self, engine, project, record, found, sources, paths, files, operator, result):
        self.engine, self.project, self.record = engine, project, record
        self.paths, self.files, self.operator, self.result = paths, files, operator, result
        self.states = {init.named(k): (found[k]['Id'], 'running', found[k]['State']['StartedAt']) for k in init.SERVICES}
        self.origin = dict(engine_id=record['engine_id'], project=project, mounts=sources,
                           containers={k: dict(id=c['Id']) for k, c in found.items()})

    def recovery_file(self, final, dest):
        command = start_command(self.engine.context, self.origin['containers'])
        self.start_file = final.with_suffix('.start.txt')
        backup.copy_file(io.BytesIO((command + '\n').encode()), self.start_file)
        backup.sync(dest)
        self.result.update(start_file=str(self.start_file), start_command=command)

    def copy(self, partial, files, check):
        for service, data in self.origin['containers'].items():
            state = inspect(self.engine, data['id'])['State']
            require(state['StartedAt'] == self.states[init.named(service)][2], 'original container restarted during stop')
            data['finished_at'] = state['FinishedAt']
        self.confirm(self.origin)
        for volume, service in zip(init.VOLUMES[:3], ('factory', 'postgres', 'mongo')):
            check()
            name = 'volumes/' + volume + '.tar'
            source = self.origin['containers'][service]['id'] + ':' + self.paths[service].rstrip('/') + '/.'
            files[name] = backup.stream_volume(self.engine, source, volume, partial / name,
                                               root_owned if service == 'factory' else backup.copy_file)
        for volume, (_, entries) in self.files.items():
            name = 'volumes/' + volume + '.tar'
            files[name] = backup.copy_file(io.BytesIO(init.tarball(entries)), partial / name)
            backup.check_tar(volume, partial / name)
        init.write_json(partial / init.RECORD, self.record)
        init.write_json(partial / init.COMPOSE, init.compose_model(self.record))
        init.kit.atomic(partial / init.OPERATOR, self.operator.encode())
        os.replace(self.engine.folder / init.SERVER_TAR, partial / init.SERVER_TAR)
        (partial / init.SERVER_TAR).chmod(0o600)
        for name in backup.CORE:
            files[name] = dict(size=(partial / name).stat().st_size, sha256=backup.checksum(partial / name))
        return self.origin

    def confirm(self, origin):
        guard(self.engine, origin)

    def restart(self):
        deadline = time.monotonic() + init.WAIT
        containers = self.origin['containers']
        databases = ('postgres', 'mongo')
        failed = []
        for service in databases:
            ident = containers[service]['id']
            try:
                if inspect(self.engine, ident)['State']['Status'] != 'running':
                    self.engine.do('start', ident, quote=False)
            except (OSError, ValueError):
                failed.append(service)
        require(not failed, 'could not restart ' + ', '.join(failed))
        while not all(ready(inspect(self.engine, containers[k]['id'])) for k in databases):
            require(time.monotonic() < deadline, 'check the original database health')
            time.sleep(init.POLL)

        factory = containers['factory']['id']
        if inspect(self.engine, factory)['State']['Status'] != 'running':
            self.engine.do('start', factory, quote=False)
        init.kit.atomic(self.engine.folder / init.OPERATOR, self.operator.encode())
        while True:
            problem = init.answer(self.engine.folder, self.record['port'])
            if problem is None and ready(inspect(self.engine, factory)):
                break
            require(time.monotonic() < deadline, problem[1] if problem else 'check the original server')
            time.sleep(init.POLL)
        self.start_file.unlink()
        self.result.pop('start_file', None)


def run(a):
    home, root = init.kit.absolute(a.home), init.kit.absolute(a.kit)
    require(not a.apply or a.preview_id and a.exclusive_window, '--apply requires --preview-id and --exclusive-window')
    step = 'reading the old archive'
    try:
        result, old = preview(a, home, root)
        if not a.apply:
            return result
        require(result['preview_id'] == a.preview_id, 'archive changed since preview')
        step = 'preparing images'
        with init.locked(home), tempfile.TemporaryDirectory(dir=result['target'], prefix='.archive-import-') as tmp:
            package = Path(tmp) / 'package'
            export_release.export(init.detect.CLONE, package, 'storage')
            engine = init.Engine(home, old.engine.context, Path(tmp))
            (engine.folder / 'buildx').mkdir(mode=0o700)
            images, release = init.images(engine, package, old.record['arch'])
            with (engine.folder / init.SERVER_TAR).open('xb') as writer:
                engine.stream('save', images['server']['tag'], writer=writer)
                writer.flush()
                os.fsync(writer.fileno())
            step = 'reading the old archive'
            result, old = preview(a, home, root)
            require(result['preview_id'] == a.preview_id and old.record['release'] == release, 'archive or package changed since preview')
            old.engine = engine
            old.record.update(images=images)
            step = 'creating the import set'
            return backup.apply(home, root, Path(result['target']), result, engine, old.record, old.states, old)
    except Blocked:
        raise
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, tarfile.TarError) as exc:
        raise Blocked('%s failed (%s)' % (step, type(exc).__name__)) from None
