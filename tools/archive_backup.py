"""Offline backup and restore of the local archive created by bootstrap_host.py setup."""
from concurrent.futures import ThreadPoolExecutor
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import shlex
import stat
import tarfile

import archive_init as init
import bootstrap_host as host

Blocked = init.Blocked
RESERVE = 256 * 1024 * 1024
WARNING = ('The archive is off during backup. New turns wait in local queues that refuse new turns above 1,000 items or '
           '32 MiB per project. The set contains secrets and every conversation unencrypted.')
INSPECT = ('{{.State.Status}}{{if .State.Health}}:{{.State.Health.Status}}{{end}}'
           '\t{{.State.StartedAt}}\t{{.State.ExitCode}}\t{{.State.OOMKilled}}\t{{json .Mounts}}')


def destination(path, folder, root):
    path = init.kit.absolute(path)
    init.archive.private_dir(path, 'backup destination')
    if stat.S_IMODE(path.stat().st_mode) != 0o700:
        raise Blocked('use a backup directory with mode 0700')
    if host.inside_same(path, folder) or host.inside_same(path, root):
        raise Blocked('choose a backup directory outside the kit and the archive')
    if any(os.path.lexists(d / '.git') for d in (path, *path.parents)):
        raise Blocked('choose a backup directory outside a Git worktree')
    return path


def transient(part):
    return (any(p.startswith('.kit-') for p in part.parts)
            or part.parts[:2] == ('capture', 'capture-queue')
            or part.parent == Path('capture') and part.name.endswith('.status.jsonl'))


def sources(folder):
    for name in (init.RECORD, init.OPERATOR, init.COMPOSE, init.SERVER_TAR):
        init.archive.private_file(folder / name, name)
        yield folder / name
    for name in ('capture', 'search'):
        directory = folder / name
        init.archive.private_dir(directory, name)
        for path in sorted(directory.rglob('*')):
            if transient(path.relative_to(folder)):
                continue
            if path.is_dir():
                init.archive.private_dir(path, name)
            else:
                init.archive.private_file(path, name + ' credential')
            yield path


def sizes(engine):
    """Read only the Local Volumes section. Docker reports rounded decimal sizes."""
    rows = engine.rows('system', 'df', '-v', limit=init.QUICK)
    if rows is None:
        return {}, 'docker system df -v failed or timed out'
    sizes = {}
    volumes = set(map(init.named, init.VOLUMES))
    for row in rows:
        line = ' '.join(row).split()
        if line and line[0] in volumes:
            match = re.fullmatch(r'(\d+(?:\.\d+)?)([kKMGT]?)B', line[-1])
            if match:
                sizes[line[0]] = int(float(match[1]) * 1000 ** ' KMGT'.index(match[2].upper() or ' '))
    return sizes, None if sizes.keys() == volumes else 'docker system df -v did not give every volume size'


def inspect_container(engine, name, ident, archive):
    rows = engine.rows('container', 'inspect', '--format', INSPECT, ident)
    if rows and len(rows) == 1 and len(rows[0]) == 5:
        return rows[0]
    # A short-lived container may have removed itself since the listing.
    if not archive:
        current = engine.listed('container')
        if name not in current and all(item[2] != ident for item in current.values()):
            return None
    raise init.Unavailable('cannot check containers using the archive; repeat the preview')


def containers(engine, record, notes=None, *, recovering=False):
    """Map each service to its id, state and last start, including exited containers."""
    init.only_ours(engine, record['run'])
    here = engine.listed('container')
    ours = set(map(init.named, init.SERVICES))
    volumes = set(map(init.named, init.VOLUMES))
    states = {}
    seed = None
    for name, (label, project, ident) in here.items():
        if name == init.named('seed'):
            init.backup_seed(engine, record, here[name])
            if notes is None:
                raise Blocked('seed appeared during backup')
            seed = ident
            notes.append('Remove the unstarted backup container %s (%s).' % (name, ident))
            continue
        if name in ours and label != record['run']:
            raise init.foreign(engine, 'container', name, project)
        archive = name in ours or label == record['run'] or project == init.PREFIX
        row = inspect_container(engine, name, ident, archive)
        if row is None:
            continue
        state, started, code, oom, mounts = row
        state, _, health = state.partition(':')
        if name in ours:
            command = shlex.join(['docker', '--context', engine.context, 'stop', name])
            if state not in ('running', 'exited', 'created') and not (recovering and name == init.named('factory')):
                raise Blocked('stop the unstable container first: ' + command)
            if notes is not None and state == 'running' and health == 'unhealthy':
                notes.append('To stop the unhealthy container before backup, run ' + command)
            states[name] = (ident, state, started)
        elif state not in ('exited', 'created') and any(m.get('Name') in volumes for m in json.loads(mounts) or []):
            raise Blocked('stop the other container using an archive volume before backup')
        elif label == record['run']:
            raise Blocked('unexpected archive container; check its name before backup')
    return states, seed


def check_images(engine, record):
    images, arch = record['images'], record['arch']
    for db in ('postgres', 'mongo'):
        if (engine.image(images[db]) or ('',))[0] != arch:
            raise Blocked('missing or wrong architecture: docker pull --platform linux/%s %s' % (arch, images[db]))
    tag = images['server']['tag']
    if init.server_image(engine, tag, record['release'], arch) is None:
        raise Blocked('missing or wrong server image; run docker load -i ' + str(engine.folder / init.SERVER_TAR))


def preview(home, root, target):
    folder = init.folder_of(home)
    if not os.path.lexists(folder / init.RECORD):
        raise Blocked('no archive record here; use --home for the archive created by setup or use the existing archive’s backup tool')
    init.archive.private_dir(folder, 'the archive created by setup')
    record = init.available_record(folder)
    if not record or record['state'] != 'HEALTHY':
        raise Blocked('backup needs a finished archive created by setup; run setup or use the existing archive’s own backup tool')
    if not root.is_dir() or init.detect.same_folder(record['kit']) != init.detect.same_folder(root):
        raise Blocked('the archive belongs to another kit; use --kit with the original folder')
    dest = destination(target, folder, root)
    files = list(sources(folder))
    if not compatible(folder / init.COMPOSE, record):
        raise Blocked('compose.json disagrees with the archive record; check it before backup')
    engine = init.open_engine(home, record)
    init.check_volumes(engine, record)
    check_images(engine, record)
    notes = [WARNING]
    config = init.projects.private_json(root / init.kit.STATE / init.archive.CONFIG) or {}
    if not isinstance(config, dict):
        raise Blocked('invalid archive configuration')
    outside = [config[k] for k in ('capture_dir', 'search_dir')
               if isinstance(config.get(k), str) and config[k] and not host.inside_same(Path(config[k]), folder)]
    if outside:
        notes.append('Project credentials outside the archive are absent from this set: ' + ', '.join(outside))
    states, seed = containers(engine, record, notes)
    volumes, unknown = sizes(engine)
    folder_bytes = sum(p.stat().st_size for p in files if p.is_file())
    need = sum(volumes.values()) + folder_bytes + RESERVE
    free = shutil.disk_usage(dest).free
    if free < need:
        raise Blocked('free at least %d bytes in the destination; only %d available' % (need, free))
    if unknown:
        notes.append('Volume size unknown: %s. Allow extra space for unknown volumes.' % unknown)
    if any(dest.glob('ai-factory-archive-*.partial')):
        notes.append('An older .partial directory exists; check it separately.')
    if not any(s[1] == 'running' for s in states.values()):
        notes.append('The archive is stopped and will stay stopped.')
    approval = host.preview_id(['backup', str(home), str(root), record, str(dest), init.detect.same_folder(dest), states, seed])
    report = dict(status='PREVIEW', preview_id=approval, target=str(dest), volumes=volumes, folder_bytes=folder_bytes,
                  reserve=RESERVE, required=need, free=free, notes=notes)
    return report, engine, record, states, seed


def stop(engine, states, check, notes):
    clean = True
    # Stop the server before its databases, even when a database is already down.
    for name in map(init.named, reversed(init.SERVICES)):
        if name not in states or states[name][1] != 'running':
            continue
        check()
        ident = states[name][0]
        engine.do('stop', '--time', '180', ident, limit=240, quote=False)
        rows = engine.rows('container', 'inspect', '--format', INSPECT, ident)
        if (not rows or len(rows) != 1 or len(rows[0]) != 5 or rows[0][0].partition(':')[0] != 'exited'
                or rows[0][2] == '137' or rows[0][3] != 'false'):
            raise Blocked('could not confirm a graceful stop of ' + name)
        if name != init.named('factory') and rows[0][2] != '0':
            notes.append('%s exited with code %s. A clean stop was not observed.' % (name, rows[0][2]))
            clean = False
    return clean


def sync(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def copy_file(source, path):
    """Hash the bytes as they reach the private file, including a Docker tar stream."""
    digest = hashlib.sha256()
    with source, os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as out:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            out.write(chunk)
            digest.update(chunk)
        out.flush()
        os.fsync(out.fileno())
        return {'size': out.tell(), 'sha256': digest.hexdigest()}


MARKERS = {
    'state': {'control.meta'},
    'pgdata': {'PG_VERSION'},
    'mongodata': {'WiredTiger'},
    'server-config': {'config.json', 'operator.json'},
    'postgres-setup': {'app.pw'},
    'mongo-setup': {'app.pw'},
}


def check_tar(volume, path):
    missing = MARKERS[volume].copy()
    try:
        with tarfile.open(path, 'r:') as tar:
            for member in tar:
                if member.isfile():
                    missing.discard(member.name.removeprefix('./'))
            # tarfile accepts EOF or a bad header after a valid entry. Require both end blocks.
            tar.fileobj.seek(tar.offset)
            if tar.fileobj.read(1024) != bytes(1024):
                raise Blocked('incomplete tar for ' + volume)
    except tarfile.TarError:
        raise Blocked('damaged tar for ' + volume) from None
    if missing:
        raise Blocked('missing file in tar for %s: %s' % (volume, ', '.join(sorted(missing))))


def copy_volume(engine, record, volume, path):
    with init.seed(engine, record, volume, '/data:ro') as name:
        return stream_volume(engine, name + ':/data/.', volume, path)


def stream_volume(engine, source, volume, path, copier=None):
    read, write = os.pipe()
    with ThreadPoolExecutor(1) as pool:
        with os.fdopen(write, 'wb') as writer:
            task = pool.submit(copier or copy_file, os.fdopen(read, 'rb'), path)
            try:
                engine.stream('cp', '-a', source, '-', writer=writer)
            except Exception:
                # The copier may have closed the pipe because the destination is full.
                writer.close()
                error = task.exception()
                if isinstance(error, OSError) and not isinstance(error, BrokenPipeError):
                    raise error
                raise
        metadata = task.result()
        check_tar(volume, path)
        return metadata


def save(engine, record, states, dest, check, notes, legacy=None):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    final = dest / ('ai-factory-archive-%s-%s' % (stamp, record['run'][:8]))
    partial = final.with_suffix('.partial')
    if os.path.lexists(final):
        raise Blocked('backup set already exists; repeat the backup')
    partial.mkdir(mode=0o700)
    try:
        provenance = {}
        if legacy:
            legacy.recovery_file(final, dest)
            check()
            legacy.stopping = True
        clean = stop(engine, states, check, notes)
        check()
        files = {}
        (partial / 'volumes').mkdir(mode=0o700)
        if legacy:
            provenance['imported_from'] = legacy.copy(partial, files, check)
        else:
            stopped, _ = containers(engine, record)
            expected = {name: (ident, 'exited' if state == 'running' else state, started)
                        for name, (ident, state, started) in states.items()}
            if stopped != expected:
                raise Blocked('the archive is running again; repeat backup in an exclusive window')
            for volume in init.VOLUMES:
                check()
                name = 'volumes/' + volume + '.tar'
                files[name] = copy_volume(engine, record, volume, partial / name)
            init.check_volumes(engine, record)
            if containers(engine, record)[0] != stopped:
                raise Blocked('the archive ran or changed during backup; repeat in an exclusive window')
        for directory in ('capture', 'search'):
            (partial / directory).mkdir(mode=0o700)
        local = () if legacy else sources(engine.folder)
        for source in local:
            check()
            name = str(source.relative_to(engine.folder))
            if source.is_dir():
                (partial / name).mkdir(mode=0o700)
            else:
                files[name] = copy_file(source.open('rb'), partial / name)
        manifest = {k: record[k] for k in ('run', 'arch', 'release', 'images')}
        clean = clean and len(states) == len(init.SERVICES) and all(s[1] == 'running' for s in states.values())
        init.write_json(partial / 'set.json', dict(manifest, **provenance, schema=1, time=init.now(), files=files,
                                                   clean_stop='observed' if clean else 'not observed'))
        for directory, _, _ in os.walk(partial, topdown=False):
            sync(directory)
        check()
        if os.path.lexists(final):
            raise Blocked('backup set already exists; repeat the backup')
        if legacy:
            verify_set(partial)
            legacy.confirm(provenance['imported_from'])
            check()
        partial.rename(final)
        return str(final)
    finally:
        if partial.exists():
            shutil.rmtree(partial)


def apply(home, root, target, result, engine, record, states, legacy=None):
    """Defer interruptions through cleanup. A stop can take effect even if the CLI fails."""
    signals = []

    def interrupted(number, frame):
        # Once the set is committed, a late signal must not restart its source.
        if not legacy or result.get('backup') != 'complete':
            signals.append(number)

    def check():
        if signals:
            raise Blocked('backup interrupted by ' + signal.Signals(signals[0]).name)

    running = [ident for ident, state, _ in states.values() if state == 'running']
    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    result.update(status='BLOCKED', backup='failed', restart='not needed')
    # A terminal interrupt must leave docker stop and the restart's fresh engine calls free to finish.
    token = init.detect.isolate_docker.set(True)
    path = None
    try:
        try:
            path = save(engine, record, states, target, check, result['notes'], legacy)
            sync(target)
            result['backup'] = 'complete'
            if legacy:
                check()
                result['notes'].append('Next run restore. Start the original archive only if abandoning the restore.')
                result['restart'] = 'left stopped'
            result.update(status='APPLIED', path=path)
        except Exception as exc:
            if legacy and path:
                result['backup'] = 'failed'
                shutil.rmtree(path)
            if not legacy and not isinstance(exc, (ValueError, OSError)):
                raise
            result['reason'] = host.why(exc) if isinstance(exc, (Blocked, OSError)) or not legacy else 'archive copy failed'
        finally:
            if running and (not legacy or legacy.stopping and (signals or result['backup'] != 'complete')):
                try:
                    if legacy:
                        legacy.restart()
                    elif len(running) == len(init.SERVICES):
                        init.start_locked(home, engine.folder, record)
                    else:
                        engine.do('start', *running, quote=False)
                    result['restart'] = 'started'
                except (ValueError, OSError) as exc:
                    result.update(status='BLOCKED', restart='failed', restart_reason=host.why(exc) if legacy else host.why(exc) + '; run bootstrap_host.py setup')
    finally:
        init.detect.isolate_docker.reset(token)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if signals:
        result.update(status='BLOCKED', reason='interrupted by ' + signal.Signals(signals[0]).name)
    return result


def backup(a):
    home, root = init.kit.absolute(a.home), init.kit.absolute(a.kit)
    if not a.apply:
        return preview(home, root, a.to)[0]
    if not a.preview_id or not a.exclusive_window:
        raise Blocked('--apply requires --preview-id and --exclusive-window')
    init.archive.private_dir(init.folder_of(home), 'the archive created by setup')
    with init.locked(home):
        result, engine, record, states, seed = preview(home, root, a.to)
        if a.preview_id != result['preview_id']:
            raise Blocked('something changed since the preview; run a new preview')
        if seed:
            init.remove_seed(engine, record, expected=seed)
        return apply(home, root, Path(a.to), result, engine, record, states)


def run(a):
    try:
        if a.command == 'update-archive':
            import archive_update
            result = archive_update.run(a)
        elif a.command == 'import':
            import archive_import
            result = archive_import.run(a)
        else:
            result = restore(a) if a.command == 'restore' else backup(a)
    except KeyboardInterrupt:
        result = dict(status='BLOCKED', reason=a.command + ' interrupted')
    except (ValueError, OSError) as exc:
        result = dict(status='BLOCKED', reason=host.why(exc))
    code = int(result['status'] == 'BLOCKED')
    if a.json:
        return host.emit(result, code)
    print(result['status'])
    for line in result.get('notes', []):
        print(line)
    for key in ('target', 'volumes', 'folder_bytes', 'reserve', 'required', 'free', 'preview_id', 'backup', 'path', 'reason',
                'restart', 'restart_reason', 'start_command', 'start_file'):
        if key in result:
            print('%s: %s' % (key, result[key]))
    return code


RESTORE_WARNING = (
    'The archive will lose turns after the backup. Later projects and grants will be missing. '
    'Their queued turns become blocked. Before project remove, save the ID and name with kit.py project list. '
    'Reconnect with kit.py project install --id OLD_ID. Add --name OLD_NAME if it differs from the folder name. '
    'Then use --retry-blocked. Revoked grants work again: '
    'review access before resuming capture. Free space in the Docker VM may be unknown. '
    'Set up the dashboard again if it was on another engine.')
BEFORE = 'See “Before a restore” in docs/reference/managed-kit-connections/restore.md.'
CORE = (init.RECORD, init.COMPOSE, init.OPERATOR, init.SERVER_TAR)


def checksum(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def compatible(path, record):
    """Compare the archive bindings that survive Compose template changes."""
    model = init.projects.private_json(path)
    try:
        services = model['services']
        images = record['images']
        return (model['name'] == init.PREFIX and isinstance(services, dict) and set(services) == set(init.SERVICES)
                and all(services[db]['image'] == images[db] for db in ('postgres', 'mongo'))
                and services['factory']['image'] == images['server']['tag']
                and services['factory']['ports'] == ['127.0.0.1:%d:8777' % record['port']]
                and [arg for arg in services['factory'].get('command', []) if isinstance(arg, str)
                     and arg.lstrip('-').startswith('session-extracts')] == record.get('server_flags', [])
                and model['volumes'] == {v: {'external': True, 'name': init.named(v)} for v in init.VOLUMES})
    except (TypeError, KeyError):
        return False


def verify_set(source):
    """Walk actual entries without following links. Never open a path supplied by the manifest."""
    init.archive.private_dir(source, 'backup set')
    manifest = source / 'set.json'
    init.archive.private_file(manifest, 'set.json')
    digest = checksum(manifest)
    doc = init.projects.private_json(manifest)
    if (not isinstance(doc, dict) or doc.keys() - {'imported_from'} != {'schema', 'time', 'clean_stop', 'files', 'run', 'arch', 'release', 'images'}
            or type(doc['schema']) is not int or doc['schema'] != 1
            or not isinstance(doc['files'], dict) or not isinstance(doc['time'], str)
            or doc['clean_stop'] not in ('observed', 'not observed')):
        raise Blocked('invalid set.json')
    try:
        datetime.datetime.strptime(doc['time'], '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        raise Blocked('invalid backup time') from None
    if 'imported_from' in doc:
        import archive_import
        archive_import.validate(doc['imported_from'])
    files = doc['files']
    required = set(CORE) | {'volumes/' + v + '.tar' for v in init.VOLUMES}
    directories = {'volumes', 'capture', 'search'}
    seen = set()
    for directory, dirs, names in os.walk(source, onerror=raise_walk_error):
        for name in dirs + names:
            path = Path(directory) / name
            part = str(path.relative_to(source))
            if transient(path.relative_to(source)):
                raise Blocked('unexpected temporary entry in backup: ' + repr(part))
            if name in dirs:
                init.archive.private_dir(path, 'backup directory ' + repr(part))
                if part not in directories and not part.startswith(('capture/', 'search/')):
                    raise Blocked('unexpected directory in backup: ' + repr(part))
                continue
            if part == 'set.json':
                continue
            init.archive.private_file(path, 'backup file ' + repr(part))
            meta = files.get(part)
            if (path.stat().st_nlink != 1 or part not in required and not part.startswith(('capture/', 'search/'))
                    or not isinstance(meta, dict) or set(meta) != {'size', 'sha256'}
                    or type(meta['size']) is not int or meta['size'] != path.stat().st_size or meta['sha256'] != checksum(path)):
                raise Blocked('unexpected, linked or damaged file in backup: ' + repr(part))
            seen.add(part)
    missing = (required | files.keys()) - seen
    if missing:
        raise Blocked('missing file in backup: ' + repr(min(missing)))
    if manifest.stat().st_nlink != 1:
        raise Blocked('linked file in backup: set.json')
    for name in directories:
        init.archive.private_dir(source / name, name)
    record = init.read_record(source)
    if (not record or record['state'] != 'HEALTHY' or not 1024 <= record['port'] <= 65535
            or ('imported_from' in doc and doc['imported_from']['engine_id'] != record['engine_id'])
            or any(doc[k] != record[k] for k in ('run', 'arch', 'release', 'images'))
            or not compatible(source / init.COMPOSE, record)):
        raise Blocked('the archive record, Compose file and set.json disagree')
    operator = init.projects.private_json(source / init.OPERATOR)
    if (not isinstance(operator, dict) or operator.get('id') != 'operator'
            or not isinstance(operator.get('secret'), str) or not operator['secret']):
        raise Blocked('invalid operator file in backup')
    images = record['images']
    tag = '%s:%s-%s' % (init.PREFIX, record['release'][:12], record['arch'])
    if (not re.fullmatch('[0-9a-f]{64}', record['release']) or images['server']['tag'] != tag
            or any(not re.fullmatch(db + '@sha256:[0-9a-f]{64}', images[db]) for db in ('postgres', 'mongo'))):
        raise Blocked('backup images are not pinned by this archive')
    if checksum(manifest) != digest:
        raise Blocked('set.json changed during verification')
    return record, digest, doc


def raise_walk_error(exc):
    raise exc


def empty_folder(folder):
    return all(p.name == 'lock' or p.name.startswith('.kit-') for p in folder.iterdir())


def check_folder(folder, root, source, record, files, notes):
    if not root.is_dir() or init.detect.same_folder(record['kit']) != init.detect.same_folder(root):
        raise Blocked('use --kit with the original kit folder of the set')
    config = init.projects.private_json(root / init.kit.STATE / init.archive.CONFIG)
    if config is not None and init.archive.check_endpoint(config) != 'http://127.0.0.1:%d' % record['port']:
        raise Blocked('archive.json names another port; check the kit and backup')
    if not os.path.lexists(folder):
        notes.append('Create the archive folder and copy project credentials from the set.')
        return None
    init.archive.private_dir(folder, 'archive folder')
    current = init.read_record(folder)
    if current:
        if (folder / init.RECORD).stat().st_nlink != 1:
            raise Blocked('linked archive record')
        if current['state'] not in ('HEALTHY', *init.RESTORING):
            raise Blocked('an unfinished setup already has this archive folder')
        if init.detect.same_folder(current['kit']) != init.detect.same_folder(root) or current['run'] != record['run']:
            raise Blocked('the archive record belongs to another kit or run')
    for name in ('capture', 'search', 'logs', 'buildx'):
        if os.path.lexists(folder / name):
            init.archive.private_dir(folder / name, name)
    for name in (init.OPERATOR, init.COMPOSE, init.SERVER_TAR, 'lock'):
        path = folder / name
        if not os.path.lexists(path):
            continue
        init.archive.private_file(path, name)
        if path.stat().st_nlink != 1:
            raise Blocked('linked file in the archive folder')
        if name == init.OPERATOR:
            existing = init.projects.private_json(path)
            if (not isinstance(existing, dict) or existing.get('id') != 'operator'
                    or existing.get('secret') != init.projects.private_json(source / name)['secret']):
                raise Blocked('operator.json has another secret')
        if name == init.COMPOSE and not compatible(path, record):
            raise Blocked('the existing compose.json differs from the set')
    copy_credentials = empty_folder(folder) or (current and current.get('copy_credentials'))
    if copy_credentials:
        notes.append('Create the archive folder and copy project credentials from the set.')
    for name in sorted(files):
        if name.startswith(('capture/', 'search/')):
            path = init.kit.absolute(folder / name)
            if os.path.lexists(path):
                init.archive.private_file(path, 'project credential')
            elif not copy_credentials:
                notes.append('Missing credential, left absent: ' + name)
    return current


def select_engine(home, context, current, notes, plugins):
    endpoints = init.endpoints(home)
    pending = current and current['state'] in init.RESTORING
    if pending and not context:
        previous = current['context']
        if previous in endpoints and init.detect.local_endpoint(endpoints[previous]):
            facts = init.Engine(home, previous).info()
            if facts and facts['id'] == current['engine_id']:
                context = previous
    if not context:
        answers = {}
        for name, endpoint in endpoints.items():
            if init.detect.local_endpoint(endpoint):
                info = init.Engine(home, name).info()
                if info:
                    answers.setdefault(info['id'], name)
        if len(answers) != 1:
            raise Blocked('choose one answering local Docker engine with --context NAME')
        context = next(iter(answers.values()))
    if context not in endpoints or not init.detect.local_endpoint(endpoints[context]):
        raise Blocked('choose a local Docker context')
    engine = init.Engine(home, context)
    info = engine.info()
    if not info:
        raise Blocked('start Docker in the chosen context')
    arch = init.engine_requirements(engine, info, notes, plugins)
    return engine, dict(context=context, endpoint=endpoints[context], engine_id=info['id'], arch=arch)


def restore_engine(home, context, current, record, notes):
    engine, target = select_engine(home, context, current, notes, ('Compose',))
    arch = target.pop('arch')
    if arch != record['arch']:
        raise Blocked('choose an engine of the backup architecture: ' + record['arch'])

    if current and current['engine_id'] != target['engine_id']:
        for name, endpoint in init.endpoints(home).items():
            if not init.detect.local_endpoint(endpoint):
                continue
            other = init.Engine(home, name)
            facts = other.info()
            if facts and facts['id'] == current['engine_id']:
                for kind in ('volume', 'container', 'network'):
                    if any(label == current['run'] for label, _, _ in other.listed(kind).values()):
                        raise Blocked('the recorded engine still holds %ss of this run. ' % kind + BEFORE)
                break
        notes.append('Set up the dashboard again on the new engine.')
    server = record['images']['server']
    image = engine.image(server['tag'], require_answer=True)
    if image and (image[0] != arch or image[2].get(init.SOURCE) != record['release']):
        raise Blocked('another image already uses the saved server tag')
    return engine, target


def owned_volumes(engine, record):
    """The two labels must be on the same named volume. Missing labels never prove ownership."""
    volumes = engine.listed('volume')
    ids = engine.listed('volume', init.RESTORE_LABEL)
    owned = set()
    for name in map(init.named, init.VOLUMES):
        if name not in volumes:
            continue
        run, project, _ = volumes[name]
        if (record['state'] not in init.RESTORING or run != record['run'] or project
                or ids.get(name, ('',))[0] != record['restore']):
            raise Blocked('volume %s already exists. %s' % (name, BEFORE))
        owned.add(name)
    return owned


def check_objects(engine, record):
    filling, filled = (record['state'] == state for state in init.RESTORING)
    owned = owned_volumes(engine, record)
    names = set(map(init.named, init.VOLUMES))
    for kind in ('container', 'network', 'volume'):
        for name, (run, project, ident) in engine.listed(kind).items():
            if kind == 'volume' and name in owned:
                continue
            if filling and name == init.named('seed') and kind == 'container' and run == record['run'] and not project:
                if engine.listed(kind, init.RESTORE_LABEL).get(name) == (record['restore'], '', ident):
                    continue
            if filled and owned and run == record['run'] and project == init.PREFIX:
                if kind == 'network' and name in map(init.named, tuple(init.compose_model(record)['networks'])):
                    continue
                if kind == 'container' and name in map(init.named, init.SERVICES):
                    continue
            if (kind, name) in init.objects() or project == init.PREFIX or (filled and not owned and run == record['run']):
                raise Blocked('%s %s already exists. %s' % (kind, name, BEFORE))
            if kind == 'container':
                row = inspect_container(engine, name, ident, run == record['run'])
                if row is not None and any(m.get('Name') in names for m in json.loads(row[-1]) or []):
                    raise Blocked('a container still uses an archive volume. ' + BEFORE)
    return sorted(owned)


def restore_preview(home, root, source, context):
    folder = init.folder_of(home)
    if os.path.lexists(folder / init.RECORD) and init.read_record(folder)['state'] == 'UPDATING':
        raise Blocked(init.RESUME_UPDATE)
    saved, digest, manifest = verify_set(source)
    notes = [RESTORE_WARNING, 'Clean stop: ' + manifest['clean_stop']]
    if host.inside_same(source, folder) or host.inside_same(folder, source):
        raise Blocked('keep the backup set outside the archive')
    current = check_folder(folder, root, source, saved, manifest['files'], notes)
    engine, target = restore_engine(home, context, current, saved, notes)
    pending = current and current['state'] in init.RESTORING
    if pending and current['engine_id'] == target['engine_id']:
        record = dict(current, **target)
    else:
        record = dict(saved, **target)
        if pending:
            notes.append('The engine changed. The restore will start over on %s. Nothing will be deleted.' % target['context'])
            if current.get('copy_credentials'):
                record['copy_credentials'] = True
    if pending and current.get('set_sha256') == digest and (
            current.get('imported_from') != manifest.get('imported_from')
            or current.get('server_flags') != saved.get('server_flags')):
        raise Blocked(init.RESUME_RESTORE)
    if 'imported_from' in manifest:
        import archive_import
        origin = manifest['imported_from']
        if origin['engine_id'] == target['engine_id']:
            archive_import.guard(engine, origin)
        else:
            notes.append('Another engine: cannot check the original containers or mounts.')
    owned = check_objects(engine, record)
    if record['state'] == 'FILLED':
        if not owned:
            notes.append('All archive objects are gone. Restore from the beginning.')
            record = dict(saved, **target)
        elif (len(owned) != len(init.VOLUMES) or current.get('set_sha256') != digest
              or any(saved[k] != current[k] for k in ('port', 'arch', 'images', 'release'))):
            raise Blocked(init.RESUME_RESTORE)
    elif record['state'] == 'FILLING' and record.get('set_sha256') != digest:
        notes.append('Use another set of this run and restart the unfinished copy.')
        record = dict(saved, **target, state='FILLING', restore=current['restore'], set_sha256=digest)
        if current.get('copy_credentials'):
            record['copy_credentials'] = True
    if 'imported_from' in manifest:
        record['imported_from'] = manifest['imported_from']
    else:
        record.pop('imported_from', None)
    filled = record['state'] == 'FILLED'
    if not filled or init.named('factory') not in engine.listed('container'):
        problem = init.port_problem(saved['port'])
        if problem:
            raise Blocked(problem)
    if filled:
        notes.append('All volumes are filled. Only start and check health.')
    elif owned:
        notes.append('Discard and refill only these unfinished volumes: ' + ', '.join(owned))
    approval = host.preview_id(['restore', str(home), str(root), str(source), saved['run'], digest, current, target, owned, notes])
    result = dict(status='PREVIEW', preview_id=approval, target=target, notes=notes)
    return result, engine, record, digest, owned


def add_missing(source, folder, absent):
    for name in ('capture', 'search', 'logs', 'buildx'):
        (folder / name).mkdir(mode=0o700, exist_ok=True)
        init.archive.private_dir(folder / name, name)
    for path in sources(source):
        name = path.relative_to(source)
        if name.parts[0] in ('capture', 'search') and not absent:
            continue
        target = init.kit.absolute(folder / name)
        if os.path.lexists(target):
            continue
        if path.is_dir():
            target.mkdir(mode=0o700)
        elif name != Path(init.RECORD):
            # Publish only complete files. A kill during copying leaves a private staging file.
            stage = folder / ('.kit-' + secrets.token_hex(16))
            copy_file(path.open('rb'), stage)
            init.kit.rename_exclusive(stage, target)
            sync(target.parent)


def prepare_images(engine, source, record):
    server = record['images']['server']
    if not engine.image(server['tag'], require_answer=True):
        with (source / init.SERVER_TAR).open('rb') as stream:
            engine.stream('load', reader=stream)
    for db in ('postgres', 'mongo'):
        init.database_image(engine, record['images'][db], record['arch'])
    check_images(engine, record)


def fill(engine, source, record, owned):
    if record['state'] != 'FILLING':
        raise Blocked('only an unfinished copy can be repeated')
    if owned != check_objects(engine, record):
        raise Blocked('Docker objects changed since the preview')
    init.remove_seed(engine, record)
    for name in owned:
        if name not in owned_volumes(engine, record):
            raise Blocked('an unfinished volume changed; repeat the preview')
        engine.do('volume', 'rm', name, quote=False)
    for volume in init.VOLUMES:
        name = init.named(volume)
        if name in engine.listed('volume'):
            raise Blocked('volume %s appeared; repeat the preview' % name)
        engine.do('volume', 'create', '--label', init.LABEL + '=' + record['run'],
                  '--label', init.RESTORE_LABEL + '=' + record['restore'], name)
        if name not in owned_volumes(engine, record):
            raise Blocked('new volume lacks the restore labels')
        with init.seed(engine, record, volume, '/data') as seed:
            with (source / 'volumes' / (volume + '.tar')).open('rb') as stream:
                engine.stream('cp', '-a', '-', seed + ':/data', reader=stream)
    init.check_volumes(engine, record)
    if len(owned_volumes(engine, record)) != len(init.VOLUMES):
        raise Blocked('a volume changed during the restore')
    record['state'] = 'FILLED'
    init.write_json(engine.folder / init.RECORD, record)


def restore(a):
    home, root, source = map(init.kit.absolute, (a.home, a.kit, a.source))
    if not a.apply:
        return restore_preview(home, root, source, a.context)[0]
    if not a.preview_id or not a.exclusive_window:
        raise Blocked('--apply requires --preview-id and --exclusive-window')
    if not os.path.lexists(init.folder_of(home)):
        # A stale approval must not even create the absent archive folder.
        if restore_preview(home, root, source, a.context)[0]['preview_id'] != a.preview_id:
            raise Blocked('something changed since the preview; run a new preview')
    with init.locked(home) as folder:
        init.sweep(folder)
        result, engine, record, digest, owned = restore_preview(home, root, source, a.context)
        if a.preview_id != result['preview_id']:
            raise Blocked('something changed since the preview; run a new preview')
        pending = record['state'] in init.RESTORING
        try:
            if record['state'] != 'FILLED':
                absent = record.get('copy_credentials') or empty_folder(folder)
                prepare_images(engine, source, record)
                if record['state'] != 'FILLING':
                    record.update(state='FILLING', restore=secrets.token_hex(16), set_sha256=digest)
                    if absent:
                        record['copy_credentials'] = True
                init.write_json(folder / init.RECORD, record)
                pending = True
                add_missing(source, folder, absent)
                fill(engine, source, record, owned)
            init.start_locked(home, folder, record)
            record.pop('copy_credentials', None)
            del record['restore'], record['set_sha256']
            server = record['images']['server']
            server['id'] = init.server_image(engine, server['tag'], record['release'], record['arch'])
            if not server['id']:
                raise Blocked('cannot confirm the restored server image')
            init.sweep(folder)
            if 'imported_from' in record:
                import archive_import
                origin = record.pop('imported_from')
                if origin['engine_id'] == record['engine_id']:
                    archive_import.guard(engine, origin)
                result['notes'].append(archive_import.rollback(folder, record, origin))
            init.healthy(folder, record)
        except (KeyboardInterrupt, ValueError, OSError) as exc:
            if not pending:
                raise
            reason = 'Restore interrupted' if isinstance(exc, KeyboardInterrupt) else host.why(exc)
            reason = reason.split('. Switch back to the recorded engine')[0].removesuffix(', then run setup again')
            raise Blocked(reason + '. The restore is not finished. Preview the same restore command again, '
                          'then apply it with the new preview ID to continue.') from None
        result.update(status='APPLIED')
        return result
