"""Offline backup of the local archive created by bootstrap_host.py setup."""
from concurrent.futures import ThreadPoolExecutor
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat

import archive_init as init
import bootstrap_host as host

Blocked = init.Blocked
RESERVE = 256 * 1024 * 1024
WARNING = ('The archive is off during backup. New turns wait in local queues that refuse new turns above 1,000 items or '
           '32 MiB per project. The set contains secrets and every conversation unencrypted.')
INSPECT = '{{.State.Status}}\t{{.State.StartedAt}}\t{{.State.ExitCode}}\t{{.State.OOMKilled}}\t{{json .Mounts}}'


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


def sources(folder):
    for name in (init.RECORD, init.OPERATOR, init.COMPOSE, init.SERVER_TAR):
        init.archive.private_file(folder / name, name)
        yield folder / name
    for name in ('capture', 'search'):
        directory = folder / name
        init.archive.private_dir(directory, name)
        for path in sorted(directory.rglob('*')):
            if any(p.startswith('.kit-') for p in path.relative_to(directory).parts):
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


def containers(engine, record):
    """Map each service to its id, state and last start, including exited containers."""
    init.only_ours(engine, record['run'])
    here = engine.listed('container')
    ours = set(map(init.named, init.SERVICES))
    volumes = set(map(init.named, init.VOLUMES))
    states = {}
    for name, (label, project, ident) in here.items():
        if name in ours | {init.named('seed')} and label != record['run']:
            raise init.foreign(engine, 'container', name, project)
        rows = engine.rows('container', 'inspect', '--format', INSPECT, ident)
        if not rows or len(rows) != 1 or len(rows[0]) != 5:
            raise Blocked('cannot check containers using the archive; repeat the preview')
        state, started, code, oom, mounts = rows[0]
        if name in ours:
            if state not in ('running', 'exited', 'created'):
                raise Blocked('wait for a stable state of ' + name)
            states[name] = (ident, state, started)
        elif state not in ('exited', 'created') and any(m.get('Name') in volumes for m in json.loads(mounts) or []):
            raise Blocked('stop the other container using an archive volume before backup')
        elif label == record['run'] and name != init.named('seed'):
            raise Blocked('unexpected archive container; check its name before backup')
    return states


def check_images(engine, record):
    images, arch = record['images'], record['arch']
    for db in ('postgres', 'mongo'):
        if (engine.image(images[db]) or ('',))[0] != arch:
            raise Blocked('missing or wrong architecture: docker pull --platform linux/%s %s' % (arch, images[db]))
    tag = images['server']['tag']
    if init.server_image(engine, tag, record['release'], arch) != images['server']['id']:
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
    engine = init.open_engine(home, record)
    init.check_volumes(engine, record)
    check_images(engine, record)
    states = containers(engine, record)
    volumes, unknown = sizes(engine)
    folder_bytes = sum(p.stat().st_size for p in files if p.is_file())
    need = RESERVE if unknown else sum(volumes.values()) + folder_bytes + RESERVE
    free = shutil.disk_usage(dest).free
    if free < need:
        raise Blocked('free at least %d bytes in the destination; only %d available' % (need, free))
    notes = [WARNING]
    if unknown:
        notes.append('Volume size unknown: %s. Only the reserve is required.' % unknown)
    if any(dest.glob('ai-factory-archive-*.partial')):
        notes.append('An older .partial directory exists; check it separately.')
    if not any(s[1] == 'running' for s in states.values()):
        notes.append('The archive is stopped and will stay stopped.')
    approval = host.preview_id(['backup', str(home), str(root), record, str(dest), init.detect.same_folder(dest), states])
    report = dict(status='PREVIEW', preview_id=approval, target=str(dest), volumes=volumes, folder_bytes=folder_bytes,
                  reserve=RESERVE, required=need, free=free, notes=notes)
    return report, engine, record, states


def stop(engine, states, check):
    # Stop the server before its databases, even when a database is already down.
    for name in map(init.named, reversed(init.SERVICES)):
        if name not in states or states[name][1] != 'running':
            continue
        check()
        ident = states[name][0]
        engine.do('stop', '--time', '180', ident, limit=240, quote=False)
        rows = engine.rows('container', 'inspect', '--format', INSPECT, ident)
        if (not rows or len(rows) != 1 or len(rows[0]) != 5 or rows[0][0] != 'exited'
                or rows[0][2] == '137' or rows[0][3] != 'false'):
            raise Blocked('could not confirm a graceful stop of ' + name)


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


def copy_volume(engine, record, volume, path):
    with init.seed(engine, record, volume, '/data:ro') as name:
        read, write = os.pipe()
        with ThreadPoolExecutor(1) as pool:
            with os.fdopen(write, 'wb') as writer:
                task = pool.submit(copy_file, os.fdopen(read, 'rb'), path)
                try:
                    engine.stream('cp', name + ':/data/.', '-', writer=writer)
                finally:
                    writer.close()
                    metadata = task.result()
            return metadata


def save(engine, record, states, dest, check):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    final = dest / ('ai-factory-archive-%s-%s' % (stamp, record['run'][:8]))
    partial = final.with_suffix('.partial')
    if os.path.lexists(final):
        raise Blocked('backup set already exists; repeat the backup')
    partial.mkdir(mode=0o700)
    try:
        stop(engine, states, check)
        check()
        stopped = containers(engine, record)
        expected = {name: (ident, 'exited' if state == 'running' else state, started)
                    for name, (ident, state, started) in states.items()}
        if stopped != expected:
            raise Blocked('the archive is running again; repeat backup in an exclusive window')
        files = {}
        (partial / 'volumes').mkdir(mode=0o700)
        for volume in init.VOLUMES:
            check()
            name = 'volumes/' + volume + '.tar'
            files[name] = copy_volume(engine, record, volume, partial / name)
        init.check_volumes(engine, record)
        if containers(engine, record) != stopped:
            raise Blocked('the archive ran or changed during backup; repeat in an exclusive window')
        for directory in ('capture', 'search'):
            (partial / directory).mkdir(mode=0o700)
        for source in sources(engine.folder):
            check()
            name = str(source.relative_to(engine.folder))
            if source.is_dir():
                (partial / name).mkdir(mode=0o700)
            else:
                files[name] = copy_file(source.open('rb'), partial / name)
        manifest = {k: record[k] for k in ('run', 'arch', 'release', 'images')}
        clean = len(states) == len(init.SERVICES) and all(s[1] == 'running' for s in states.values())
        init.write_json(partial / 'set.json', dict(manifest, schema=1, time=init.now(), files=files,
                                                   clean_stop='observed' if clean else 'not observed'))
        for directory, _, _ in os.walk(partial, topdown=False):
            sync(directory)
        check()
        if os.path.lexists(final):
            raise Blocked('backup set already exists; repeat the backup')
        partial.rename(final)
        sync(dest)
        return str(final)
    finally:
        if partial.exists():
            shutil.rmtree(partial)


def apply(home, root, target, result, engine, record, states):
    """Defer interruptions through cleanup. A stop can take effect even if the CLI fails."""
    signals = []

    def interrupted(number, frame):
        signals.append(number)

    def check():
        if signals:
            raise Blocked('backup interrupted by ' + signal.Signals(signals[0]).name)

    running = [ident for ident, state, _ in states.values() if state == 'running']
    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    result.update(status='BLOCKED', backup='failed', restart='not needed')
    try:
        try:
            path = save(engine, record, states, target, check)
            result.update(status='APPLIED', backup='complete', path=path)
        except (ValueError, OSError) as exc:
            result['reason'] = host.why(exc)
        finally:
            if running:
                try:
                    if len(running) == len(init.SERVICES):
                        init.start_locked(home, engine.folder, record)
                    else:
                        engine.do('start', *running, quote=False)
                    result['restart'] = 'started'
                except (ValueError, OSError) as exc:
                    result.update(status='BLOCKED', restart='failed', restart_reason=host.why(exc) + '; run bootstrap_host.py setup')
    finally:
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
        result, engine, record, states = preview(home, root, a.to)
        if a.preview_id != result['preview_id']:
            raise Blocked('something changed since the preview; run a new preview')
        return apply(home, root, Path(a.to), result, engine, record, states)


def run(a):
    try:
        result = backup(a)
    except (ValueError, OSError) as exc:
        result = dict(status='BLOCKED', reason=host.why(exc))
    code = int(result['status'] == 'BLOCKED')
    if a.json:
        return host.emit(result, code)
    print(result['status'])
    for line in result.get('notes', []):
        print(line)
    for key in ('target', 'volumes', 'folder_bytes', 'reserve', 'required', 'free', 'preview_id', 'backup', 'path', 'reason',
                'restart', 'restart_reason'):
        if key in result:
            print('%s: %s' % (key, result[key]))
    return code
