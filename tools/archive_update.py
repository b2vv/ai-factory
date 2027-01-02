"""Replace only the archive server. The archive record is the recovery journal."""
import datetime
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time

import archive_backup as backup
import archive_init as init
import bootstrap_host as host
import export_release

Blocked = init.Blocked
# Storage 0.12.0 to 0.13.0. Keep old pairs so interrupted updates can still return.
PAIRS = {('240272844e4aeb01fb3c7acadd3818f4f49900881052b03d430fa16360e8e5f2',
          'df277eac58321acf04656024a5649f9df5df5f8ba4247d293ab026d81e920db9')}
DATABASES = ('postgres', 'mongo')
FACTORY = init.named('factory')
WINDOW = ('Close agents, pause workers and connect no project until the command ends. A new project can prevent the old '
          'server from starting. The server will be offline briefly. Each project queue refuses new turns at 1,000 items '
          'or 32 MiB. Restoring the set loses turns saved after the backup.')


def used(source):
    with tarfile.open(source / 'volumes/state.tar', 'r:') as tar:
        for member in tar:
            if member.name.removeprefix('./') == 'control.meta' and member.isfile() and member.size <= 1024 * 1024:
                try:
                    water = json.load(tar.extractfile(member))['high_water']
                except (ValueError, TypeError, KeyError):
                    break
                return type(water) is int and water > 0
    return False


def check_set(path, record):
    if not path:
        raise Blocked('a server update requires --backup SET')
    source = init.kit.absolute(path)
    saved, digest, manifest = backup.verify_set(source)
    if saved['run'] != record['run'] or saved['release'] != record['release']:
        raise Blocked('the set belongs to another archive or release')
    if manifest['clean_stop'] != 'observed':
        raise Blocked('the backup did not observe a clean stop')
    stamp = datetime.datetime.strptime(manifest['time'], '%Y-%m-%dT%H:%M:%SZ')
    age = datetime.datetime.now(datetime.timezone.utc) - stamp.replace(tzinfo=datetime.timezone.utc)
    if not 0 <= age.total_seconds() <= 86400:
        raise Blocked('the backup must be 0 to 24 hours old')
    if not used(source):
        raise Blocked('the set must show a used archive with high_water above zero')
    return digest, int(age.total_seconds())


def inspect(engine, record):
    states, _ = backup.containers(engine, record, recovering=record['state'] == 'UPDATING')
    databases = {}
    for db in DATABASES:
        name = init.named(db)
        if name in states and states[name][1] in ('created', 'exited'):
            command = shlex.join(['docker', '--context', engine.context, 'start', name])
            raise Blocked(name + ' must be running. Run ' + command)
        if name not in states or states[name][1] != 'running':
            raise Blocked(name + ' must be running')
        ident, _, started = states[name]
        databases[db] = [ident, started]
    return databases, states.get(FACTORY)


def check_server(engine, record, factory):
    if not factory or factory[1] != 'running':
        raise Blocked('the server is not running')
    service = init.compose_model(record)['services']['factory']
    info = json.loads(engine.do('container', 'inspect', '--format', '{{json .}}', factory[0], quote=False))
    if info['Image'] != record['images']['server']['id']:
        raise Blocked('server image id differs from the record')
    # Some engines include the declared tmpfs in Mounts.
    volumes = [m for m in info['Mounts'] if not (m['Type'] == 'tmpfs' and m['Destination'] in service['tmpfs'])]
    mounts = {m['Destination']: (m.get('Name'), m['RW']) for m in volumes}
    expected = {}
    for spec in service['volumes']:
        name, target, *mode = spec.split(':')
        expected[target] = (init.named(name), mode != ['ro'])
    if (info['Id'] != factory[0] or info['Args'] != service['command'] or len(volumes) != len(expected)
            or mounts != expected):
        raise Blocked('server identity, command or mounts differ from Compose')


def preview(a, home, root):
    folder = init.folder_of(home)
    init.archive.private_dir(folder, 'archive folder')
    record = init.read_record(folder)
    if not record or record['state'] not in ('HEALTHY', 'UPDATING'):
        raise Blocked('update requires a finished archive')
    if record['state'] == 'UPDATING' and (record['previous']['release'], record['release']) not in PAIRS:
        raise Blocked('this checkout does not support the recorded return')
    if not root.is_dir() or init.detect.same_folder(record['kit']) != init.detect.same_folder(root):
        raise Blocked('use the original kit folder')
    engine = init.open_engine(home, record)
    init.check_volumes(engine, record)
    databases, factory = inspect(engine, record)
    notes = [WINDOW]
    digest = None
    if record['state'] == 'UPDATING':
        wait_compose(folder)
        factory = factory[0] if factory else None  # A restart changes state and start time but preserves the id.
        notes.append(init.UPDATE_WARNING)
        action = 'return'
        target = record['previous']['release']
        notes.append('Only the return to the old server is available.')
    else:
        action = 'update'
        if not backup.compatible(folder / init.COMPOSE, record):
            raise Blocked('compose.json disagrees with the archive record')
        check_server(engine, record, factory)
        problem = init.answer(folder, record['port'])
        if problem:
            raise Blocked(problem[1])
        manifest = init.storage_manifest()
        target = backup.checksum(manifest)
        if target == record['release']:
            return dict(status='NOOP', notes=['The archive already runs ' + target]), engine, record, databases
        if (record['release'], target) not in PAIRS:
            raise Blocked('this pair of storage releases has no approved update and return')
        pins = json.loads((manifest.parent / init.IMAGES).read_bytes())['runtime_images']
        for db in DATABASES:
            if record['images'][db] != db + '@' + pins[db]['linux_%s_digest' % record['arch']]:
                raise Blocked('the new release changes the image of ' + db)
        digest, age = check_set(a.backup, record)
        notes.append('Backup age: %d seconds.' % age)
        backup.check_images(engine, record)
        init.archive.private_file(folder / init.SERVER_TAR, 'saved images')
        if shutil.disk_usage(folder).free < 2 * (folder / init.SERVER_TAR).stat().st_size + backup.RESERVE:
            raise Blocked('insufficient free space for both server images')
    approval = host.preview_id([action, str(home), str(root), record, target, databases, factory, digest])
    notes.insert(0, '%s: %s -> %s' % (action, record['release'], target))
    return dict(status='PREVIEW', preview_id=approval, notes=notes), engine, record, databases


def prepare(engine, record, databases):
    with tempfile.TemporaryDirectory(dir=engine.folder, prefix='.kit-') as tmp:
        package = Path(tmp) / 'package'
        export_release.export(init.detect.CLONE, package, 'storage')
        release = backup.checksum(package / 'release-manifest.json')
        if (record['release'], release) not in PAIRS or release != backup.checksum(init.storage_manifest()):
            raise Blocked('storage changed since preview')
        images, release = init.images(engine, package, record['arch'])
        old = record['images']
        if init.server_image(engine, old['server']['tag'], record['release'], record['arch']) != old['server']['id']:
            raise Blocked('the old image id changed during build')
        if any(old[db] != images[db] for db in DATABASES):
            raise Blocked('database images changed during build')
        with (Path(tmp) / init.SERVER_TAR).open('xb') as stream:
            engine.stream('save', old['server']['tag'], images['server']['tag'], writer=stream)
            os.fchmod(stream.fileno(), 0o600)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, engine.folder / init.SERVER_TAR)
        backup.sync(engine.folder)
    return dict(record, state='UPDATING', images=images, release=release,
                previous=dict(databases, images=old, release=record['release']))


def wait_compose(folder):
    # The Docker CLI can die before its Compose plugin. Its arguments name our private file.
    path = b' ' + os.fsencode(folder / init.COMPOSE) + b' '
    deadline = time.monotonic() + init.QUICK
    while True:
        result = subprocess.run(['/bin/ps', '-axww', '-o', 'command='], capture_output=True, timeout=5,
                                env={'LC_ALL': 'en_US.UTF-8'})
        if result.returncode:
            raise Blocked('cannot check for a surviving Compose process')
        if not any(path in b' ' + line + b' ' and b'up' in line.split() for line in result.stdout.splitlines()):
            return
        if time.monotonic() >= deadline:
            raise Blocked('Compose is still working on the archive')
        time.sleep(init.POLL)


def stop_server(engine, factory):
    if factory:
        ident, state, _ = factory
        if state == 'paused':
            engine.do('unpause', ident)
        if state not in ('created', 'exited', 'dead'):
            engine.do('stop', '--time', '180', ident, limit=init.UP + init.QUICK)


def replace(engine, record, returning, check, notes):
    folder = engine.folder
    previous = record['previous']
    if returning:
        wait_compose(folder)
        record = dict(record, images=previous['images'], release=previous['release'])
    init.check_volumes(engine, record)
    databases, factory = inspect(engine, record)
    for db, identity in databases.items():
        if identity[0] != previous[db][0]:
            raise Blocked(db + ' was replaced')
        if identity != previous[db]:
            if not returning:
                raise Blocked(db + ' restarted during update')
            notes.append(db + ' restarted before the return.')
    if returning:
        backup.prepare_images(engine, folder, record)
        server = record['images']['server']
        if init.server_image(engine, server['tag'], record['release'], record['arch']) != server['id']:
            raise Blocked('the old image id changed')
    check()
    init.write_json(folder / init.COMPOSE, init.compose_model(record))
    check()
    stop_server(engine, factory)
    if factory:
        engine.do('rm', factory[0])
    check()
    engine.do('compose', '-p', init.PREFIX, '-f', folder / init.COMPOSE, 'up', '-d', '--no-deps', '--pull', 'never',
              'factory', limit=init.UP)
    deadline = time.monotonic() + init.WAIT
    confirming = False
    while True:
        check()
        problem = init.answer(folder, record['port'])
        try:
            current, factory = inspect(engine, record)
            if databases != current:
                raise Blocked('a database was replaced or restarted during the switch')
            if not factory or factory[1] != 'running':
                if not returning:
                    raise Blocked('server is ' + (factory[1] if factory else 'missing'))
                problem = ('silent', 'the old server is not running')
            if not problem:
                check_server(engine, record, factory)
        except init.Unavailable as exc:
            if not returning or time.monotonic() >= deadline:
                raise
            problem = ('silent', str(exc))
        if problem:
            if (confirming and not returning) or time.monotonic() >= deadline:
                raise Blocked(problem[1])
            confirming = False
            time.sleep(init.POLL)
            continue
        if confirming:
            break
        check()
        confirming = True
        time.sleep(3)
    check()
    del record['previous']
    init.healthy(folder, record)


def apply(engine, record, databases, notes):
    signals = []

    def interrupted(number, frame):
        if not signals:
            signals.append(signal.Signals(number).name)

    def check():
        if signals:
            raise Blocked('interrupted by ' + signals[0])

    handlers = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    token = init.detect.isolate_docker.set(True)
    folder = engine.folder
    failure = None
    try:
        if record['state'] == 'HEALTHY':
            pending = prepare(engine, record, databases)
            check()
            current, factory = inspect(engine, record)
            if databases != current:
                raise Blocked('a database changed during the build')
            check_server(engine, record, factory)
            check()
            try:
                init.write_json(folder / init.RECORD, pending)
                check()
                replace(engine, pending, False, check, notes)
                return dict(status='UPDATED', notes=['The archive now runs ' + pending['release']])
            except Exception as exc:
                # A directory sync can fail after rename. The record decides which side won.
                record = init.read_record(folder)
                if record['state'] == 'HEALTHY':
                    raise
                failure = host.why(exc)
        try:
            replace(engine, record, True, lambda: None, notes)
        except Exception as exc:
            if init.read_record(folder)['state'] == 'HEALTHY':
                raise
            stopped = 'Could not confirm that the server stopped.'
            try:
                wait_compose(folder)
                _, factory = inspect(engine, record)
                stop_server(engine, factory)
                _, factory = inspect(engine, record)
                if not factory or factory[1] in ('created', 'exited', 'dead'):
                    stopped = 'The server is stopped.'
            except Exception:
                pass
            raise Blocked('%sReturn failed: %s. %s' % ((failure + '. ') if failure else '', host.why(exc), stopped)) from None
        if failure or signals:
            reason = failure or 'interrupted by ' + signals[0]
            raise Blocked(' '.join([reason + '. The old server is back.', *notes]))
        return dict(status='RETURNED', notes=notes + ['The old server is back.'])
    finally:
        init.detect.isolate_docker.reset(token)
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def run(a):
    home, root = map(init.kit.absolute, (a.home, a.kit))
    folder = init.folder_of(home)
    command = shlex.join(['python3', '-B', 'tools/bootstrap_host.py', 'update-archive', '--home', str(home), '--kit', str(root)])
    try:
        if not a.apply:
            return preview(a, home, root)[0]
        if not a.preview_id or not a.exclusive_window:
            raise Blocked('--apply requires --preview-id and --exclusive-window')
        init.archive.private_dir(folder, 'archive folder')
        with init.locked(home):
            init.sweep(folder)
            result, engine, record, databases = preview(a, home, root)
            if result['status'] == 'NOOP':
                return result
            if a.preview_id != result['preview_id']:
                raise Blocked('the preview is stale')
            return apply(engine, record, databases, [])
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        reason = host.why(exc) if not isinstance(exc, KeyboardInterrupt) else 'interrupted'
        try:
            current = init.read_record(folder)
            state = current['state'] if current else 'missing'
        except (OSError, ValueError):
            state = 'unknown'
        if state == 'UPDATING':
            reason += ' ' + init.UPDATE_WARNING
            reason += (' Keep agents and workers paused. Check the server status before retrying. '
                       'If retry fails, preserve the archive folder and volumes and restore the set to an empty target (restore.md).')
        elif a.backup:
            command += ' --backup ' + shlex.quote(a.backup)
        raise Blocked('%s Archive state: %s. Preview again with %s' % (reason, state, command)) from None
