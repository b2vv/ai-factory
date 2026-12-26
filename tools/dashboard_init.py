"""Local dashboard for setup. Preview the planned entries, then ensure them under the dashboard lock."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import time

import archive_init as archive
import host_detect as detect
import kit
import projects

private = projects.A
DB = projects.DB
Blocked = archive.Blocked
FOLDER, RECORD = '.ai-factory-dashboard', 'dashboard-init.json'
NAME, LABEL = 'factory-dashboard', 'ai-factory.dashboard'
SOURCE, INPUTS = LABEL + '.source', LABEL + '.inputs'
PORT = detect.DASHBOARD_PORT
WAIT = 30
ENGINE = ('context', 'endpoint', 'engine_id')
FILES = 'runtime/dashboard/'


def configuration(folder, root):
    return dict(schema=2, binary=str(folder / 'bin/factory-dashboard'),
                projects=str(projects.dashboard_path(root)), feed=str(folder / 'feed'))


def record_at(folder, root):
    if os.path.lexists(folder):
        private.private_dir(folder, FOLDER)
    path = folder / RECORD
    if not os.path.lexists(path):
        return None
    doc = projects.private_json(path)
    keys = {'schema', 'kit', 'run', 'state', 'source', 'binary', 'image', *ENGINE}
    if (not isinstance(doc, dict) or set(doc) != keys or type(doc['schema']) is not int or doc['schema'] != 1 or doc['kit'] != str(root)
            or doc['state'] not in ('STARTED', 'HEALTHY') or not all(isinstance(doc[k], str) and doc[k] for k in ENGINE)
            or not all(isinstance(doc[k], str) for k in ('run', 'source', 'binary', 'image'))
            or not re.fullmatch('[0-9a-f]{32}', doc['run'])
            or not all(re.fullmatch('[0-9a-f]{64}|', doc[k]) for k in ('source', 'binary'))
            or not re.fullmatch('sha256:[0-9a-f]{64}|', doc['image'])
            or (doc['state'] == 'HEALTHY' and not all(doc[k] for k in ('image', 'source', 'binary')))):
        raise Blocked(RECORD + ' is invalid or belongs to another kit')
    return doc


def choose(home, context, docker):
    facts = docker if docker is not None else detect.docker_facts(home, context)
    answers = {}
    for c in facts['contexts']:
        if c['answered'] and (not context or context == c['name']) and detect.local_endpoint(c['endpoint']):
            info = archive.Engine(home, c['name'], home / FOLDER).info()
            if info:
                answers.setdefault(info['id'], dict(context=c['name'], endpoint=c['endpoint'], engine_id=info['id']))
    if len(answers) != 1:
        if answers:
            raise archive.Unavailable('choose one answering local Docker engine with --context')
        raise archive.Unavailable('start a local Docker engine and run setup again')
    return next(iter(answers.values()))


def requirements(engine):
    info = engine.info()
    if not info:
        raise archive.Unavailable('start Docker and run setup again')
    if sys.platform.startswith('linux') and 'Docker Desktop' not in info['system'] and int((re.match(r'\d+', info['version']) or ['0'])[0]) < 28:
        raise archive.Unavailable('update Docker Engine to 28 or later for loopback isolation on Linux')
    try:
        security = json.loads(engine.do('info', '--format', '{{json .SecurityOptions}}'))
    except (Blocked, ValueError) as exc:
        raise archive.Unavailable('cannot read Docker security options: ' + str(exc)) from exc
    if not isinstance(security, list) or not all(isinstance(item, str) for item in security):
        raise archive.Unavailable('cannot read Docker security options')
    security = ' '.join(security).lower()
    if 'rootless' in security or 'userns' in security:
        raise archive.Unavailable('the dashboard needs host file ownership; rootless and user-remapped engines are unsupported')
    if os.getuid() == 0:
        raise archive.Unavailable('run setup as a non-root user')
    host = archive.MACHINES.get(os.uname().machine)
    arch = archive.MACHINES.get(info['machine'])
    if not host or not arch or sys.platform not in ('linux', 'darwin'):
        raise archive.Unavailable('the dashboard needs macOS or Linux and amd64 or arm64')
    return dict(server='linux/' + arch, publisher=sys.platform + '/' + host)


def owned(engine, kind, run):
    obj = engine.listed(kind, LABEL).get(NAME)
    if not obj:
        return None
    label, compose, ident = obj
    if not run or label != run or compose or not re.fullmatch('[0-9a-f]{64}', ident):
        repair = ('docker --context %s network rm %s' % (shlex.quote(engine.context), NAME) if kind == 'network'
                  else 'rename or remove the container')
        raise Blocked('foreign %s %s: %s before setup' % (kind, NAME, repair))
    return ident


def healthy(ids):
    connection = http.client.HTTPConnection('127.0.0.1', PORT, timeout=2)
    try:
        connection.request('GET', '/api/status')
        response = connection.getresponse()
        return response.status == 200 and sorted(p['id'] for p in json.loads(response.read(8 * 2**20))['projects']) == sorted(ids)
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError):
        return False
    finally:
        connection.close()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sources(package):
    files = kit.read_json(package / 'release-manifest.json')['files']
    return {f['path'][len(FILES):]: f['sha256'] for f in files if f['path'].startswith(FILES)}


def mount(path, dest):
    if any(c in str(path) for c in ',"\r\n'):
        raise Blocked('unsupported bind mount path')
    return ['--mount', 'type=bind,src=%s,dst=/inputs/%s,readonly' % (path, dest)]


def options(cfg, entries, platform):
    args = ['--detach', '--platform', platform, '--label', 'app=ai-factory-dashboard', '--network', NAME,
            '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--user',
            '%d:%d' % (os.getuid(), os.getgid()), '--pids-limit', '32', '--memory', '128m',
            '--name', NAME, '--restart', 'unless-stopped', '--publish', '127.0.0.1:%d:%d' % (PORT, PORT)]
    args += mount(cfg['projects'], 'projects.json') + mount(cfg['feed'], 'feed')
    for root, cap in entries:
        git = Path(root) / '.git'
        if git.is_dir() and not git.is_symlink():
            args += mount(git, 'projects/%s/.git' % cap['id'])
    return args


def inspect_container(engine, ident, run):
    fmt = '{{.State.Running}}\t{{.Image}}\t{{index .Config.Labels "%s"}}\t{{index .Config.Labels "%s"}}' % (LABEL, INPUTS)
    result = engine.run('container', 'inspect', '--format', fmt, ident)
    rows = detect.fields(result)
    if not rows:
        raise archive.Unavailable('cannot inspect the dashboard container: ' + archive.said(result))
    if len(rows) != 1 or len(rows[0]) != 4 or rows[0][2] != run:
        raise Blocked('cannot verify dashboard container ownership')
    return rows[0]


def current(details, target, record):
    running, image, _, inputs = details
    if running != 'true':
        return 'STOPPED'
    if inputs != target['inputs'] or image != record['image']:
        return 'OUTDATED'
    return 'PRESENT' if healthy(target['ids']) else 'STOPPED'


def built(engine, folder, record, source):
    binary = folder / 'bin/factory-dashboard'
    if (not record['image'] or record['source'] != source or not os.access(binary, os.X_OK)
            or binary.is_symlink() or not binary.is_file()):
        return False
    image = engine.image(record['image'], require_answer=True)
    return (digest(binary.read_bytes()) == record['binary'] and image and image[1] == record['image']
            and image[2].get(SOURCE) == source and image[2].get(LABEL) == record['run'])


def probe(home, root, package, entries, context=None, docker=None, engine_target=None):
    """entries = projects.dashboard_entries(planned_doc). engine_target is the optional archive approval.
    None delegates unmanaged configuration to the existing survey. Pass its traces through that survey too.
    """
    folder = home / FOLDER
    try:
        record = record_at(folder, root)
        config_path = root / kit.STATE / DB.CONFIG
        wanted = configuration(folder, root)
        try:
            cfg = projects.private_json(config_path)
        except (OSError, ValueError):
            if not record:
                return None
            raise
        if not record and os.path.lexists(config_path):
            if cfg != wanted:
                return None
            raise Blocked('dashboard.json matches setup but the record is missing. Restore ' + RECORD +
                          ' from backup or run kit.py project dashboard --remove --apply, move ~/' + FOLDER +
                          ' aside and run setup again')
        if cfg is None and os.path.lexists(config_path):
            raise Blocked('invalid dashboard.json')
        if cfg is not None and cfg != wanted:
            raise Blocked('dashboard.json belongs to another dashboard')
        for path in (folder / 'feed', folder / 'bin', folder / 'buildx'):
            if os.path.lexists(path):
                if not record and path.name != 'feed':
                    raise Blocked(FOLDER + ' holds files without a record. Restore ' + RECORD +
                                  ' from backup or move ~/' + FOLDER + ' aside and run setup again')
                private.private_dir(path, path.name)
        if not entries and not record:
            return archive.row('MISSING', 'waiting for the first project')
        choice = record or engine_target or choose(home, context, docker)
        if context and context != choice['context']:
            raise Blocked('the approved engine uses another context')
        if 'endpoint' not in choice:
            choice = dict(choice, endpoint=archive.endpoints(home).get(choice['context']))
        target = {k: choice[k] for k in ENGINE}
        engine = archive.open_engine(home, target, folder)
        run = record and record['run']
        target.update(run=run, kit=str(root), ids=[cap['id'] for _, cap in entries])
        container = owned(engine, 'container', run)
        network = owned(engine, 'network', run)
        if not entries:
            return archive.row('STOPPED', 'waiting for the first project', 'remove' if container else None, target)
        details = inspect_container(engine, container, run) if container else None
        if not details or details[0] != 'true':
            problem = detect.port_problem(PORT)
            if problem:
                raise Blocked(problem)
        target.update(requirements(engine))
        data = DB.generated_bytes(entries)
        args = options(wanted, entries, target['server'])
        source = digest(kit.encode(sources(package)))
        target.update(source=source, inputs=digest(kit.encode([source, digest(data), args])))
        ready = record and built(engine, folder, record, source)
        if not ready and not engine.rows(*detect.DOCKER_ASKS['buildx']):
            raise archive.Unavailable('install Docker buildx and run setup again')
        notes = [] if ready else ['Missing dashboard and publisher dependencies require network access.']
        if not record:
            return archive.row('MISSING', 'dashboard not created yet in ' + target['context'], 'ensure', target, notes)
        if record['state'] == 'STARTED':
            state = 'PARTIAL'
        elif not container:
            state = 'STOPPED'
        elif (not ready or not network or cfg != wanted or not Path(wanted['feed']).is_dir()
              or kit.regular(Path(wanted['projects'])) != data):
            state = 'OUTDATED'
        else:
            state = current(details, target, record)
        if state == 'PRESENT':
            return archive.row(state, 'dashboard answers on 127.0.0.1:%d' % PORT)
        reason = {'PARTIAL': 'dashboard setup was interrupted', 'STOPPED': 'dashboard is not serving the expected cards',
                  'OUTDATED': 'dashboard inputs have changed'}[state]
        return archive.row(state, reason + ' in ' + target['context'], 'ensure', target, notes)
    except archive.Unavailable as exc:
        return archive.row('WAITING_OWNER', str(exc))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return archive.row('CONFLICT', str(exc))


def sweep(folder):
    """Remove interrupted build contexts and atomic writes under the setup lock."""
    if folder.is_symlink():
        return
    for path in folder.glob('tmp*'):
        if (re.fullmatch('tmp[a-z0-9_]{8}', path.name) and not path.is_symlink() and path.is_dir()
                and {item.name for item in path.iterdir()} <= {'src', 'out', 'id'}):
            shutil.rmtree(path)
    for parent in (folder, folder / 'bin'):
        if parent.is_symlink():
            continue
        for path in parent.glob('.kit-*'):
            if re.fullmatch(r'\.kit-[a-z0-9_]{8}', path.name) and not path.is_symlink() and path.is_file():
                path.unlink()


def discard_image(engine, old, record):
    if not old or old == record['image']:
        return
    try:
        image = engine.image(old)
        if image and image[1] == old and isinstance(image[2], dict) and image[2].get(LABEL) == record['run']:
            engine.do('image', 'rm', old)
    except (OSError, ValueError):
        pass  # A failed cleanup cannot invalidate the healthy replacement.


def build(engine, package, folder, record, target):
    """Send only released dashboard files. Tag the server by setup run."""
    source = target['source']
    files = sources(package)
    if digest(kit.encode(files)) != source:
        raise Blocked('the dashboard release changed')
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        work = Path(tmp)
        context = work / 'src'
        for name, expected in files.items():
            if Path(name).is_absolute() or '..' in Path(name).parts:
                raise Blocked('invalid dashboard source path')
            data = kit.regular(package / FILES / name)
            if data is None or digest(data) != expected:
                raise Blocked('changed dashboard source: ' + name)
            path = context / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        args = ['buildx', 'build', '-f', context / 'Dockerfile.setup']
        engine.do(*args, '--target', 'publisher', '--platform', target['publisher'], '--output',
                  'type=local,dest=' + str(work / 'out'), context, limit=archive.FETCH)
        binary = work / 'out/factory-dashboard'
        if not binary.is_file() or binary.is_symlink() or not os.access(binary, os.X_OK):
            raise Blocked('build did not export the publisher')
        tag = 'factory-dashboard:setup-' + record['run']
        engine.do(*args, '--target', 'server', '--platform', target['server'], '--load', '--tag', tag,
                  '--label', LABEL + '=' + record['run'], '--label', SOURCE + '=' + source, context, limit=archive.FETCH)
        inspected = engine.image(tag, require_answer=True)
        if not inspected or not re.fullmatch('sha256:[a-f0-9]{64}', inspected[1]):
            raise Blocked('invalid dashboard image id')
        data = binary.read_bytes()
        kit.atomic(folder / 'bin/factory-dashboard', data, 0o700)
        record.update(image=inspected[1], source=source, binary=digest(data))
        if not built(engine, folder, record, source):
            raise Blocked('cannot verify the built dashboard image')
        archive.write_json(folder / RECORD, record)


def ensure(home, root, package, entries, target, configure=None):
    """Use probe's target. configure(argv) must apply ids and kit configuration or raise.
    Empty entries remove only the owned container. Pointers follow a successful return.
    """
    folder = home / FOLDER
    try:
        with archive.lock(folder, 'dashboard'):
            preview = probe(home, root, package, entries, engine_target=target)
            if not preview or not preview['do'] or preview['target'] != target:
                raise Blocked((preview['reason'] if preview else 'unmanaged dashboard') + '; dashboard preview changed, run setup again')
            engine = archive.open_engine(home, target, folder)
            record = record_at(folder, root)
            sweep(folder)
            if not entries:
                ident = owned(engine, 'container', record['run'])
                if ident:
                    engine.do('rm', '-f', ident)
                return
            if not record:
                record = dict(schema=1, kit=str(root), run=os.urandom(16).hex(), source='', binary='', image='',
                              **{k: target[k] for k in ENGINE})
            record['state'] = 'STARTED'
            archive.write_json(folder / RECORD, record)
            for name in ('feed', 'bin', 'buildx'):
                (folder / name).mkdir(mode=0o700, exist_ok=True)
                private.private_dir(folder / name, name)
            old = record['image']
            if not built(engine, folder, record, target['source']):
                build(engine, package, folder, record, target)
            cfg = configuration(folder, root)
            if configure:
                configure(['--binary', cfg['binary'], '--projects', cfg['projects'], '--feed', cfg['feed']])
            if (projects.private_json(root / kit.STATE / DB.CONFIG) != cfg
                    or kit.regular(Path(cfg['projects'])) != DB.generated_bytes(entries)):
                raise Blocked('dashboard configuration or generated projects changed')
            engine = archive.open_engine(home, record, folder)
            args = options(cfg, entries, target['server'])
            checked = probe(home, root, package, entries, engine_target=target)
            if (not checked or checked['target'] != dict(target, run=record['run']) or record_at(folder, root) != record
                    or not built(engine, folder, record, target['source'])):
                raise Blocked('dashboard inputs changed during setup')
            run = record['run']
            if not owned(engine, 'network', run):
                engine.do('network', 'create', '--driver', 'bridge', '--label', LABEL + '=' + run, NAME)
            network = owned(engine, 'network', run)
            if not network:
                raise Blocked('cannot verify dashboard network')
            args[args.index('--network') + 1] = network
            ident = owned(engine, 'container', run)
            if ident:
                engine.do('rm', '-f', ident)
            engine.do('run', '--label', LABEL + '=' + run, '--label', INPUTS + '=' + target['inputs'], *args, record['image'])
            deadline = time.monotonic() + WAIT
            while True:
                ident = owned(engine, 'container', run)
                if ident and current(inspect_container(engine, ident, run), target, record) == 'PRESENT':
                    break
                if time.monotonic() >= deadline:
                    raise Blocked('dashboard did not answer with the expected project ids')
                time.sleep(0.5)
            record['state'] = 'HEALTHY'
            archive.write_json(folder / RECORD, record)
            discard_image(engine, old, record)
    except (OSError, ValueError) as exc:
        raise Blocked(str(exc)) from exc
