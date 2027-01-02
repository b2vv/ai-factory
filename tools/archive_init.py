"""A new, empty conversation archive on a Docker engine of this machine (T52 phase 2, S5a).

`bootstrap_host.py setup` calls: `probe` (read-only: the state of the archive and what may be done), then one of `create`,
`finish` or `start`, and `configure_arguments` for `kit.py project archive`. A refusal is `Blocked` with its text.

The record ~/.ai-factory-archive/archive-init.json is written before the first Docker object. While it says STARTED, an
unfinished archive may be deleted, but only objects with one of the fixed names and the label of that run, and only when
the archive holds nothing. Once it says HEALTHY, nothing here deletes a volume, a secret or the folder.

Secrets exist in memory, in operator.json and in the tar streams sent to `docker cp`; never in an argument, an environment
variable, a compose field or a message.

Known limits. A docker command outlives setup when setup is killed, and it does not hold the lock: the next run can then meet
its volumes, in use or not labelled yet, and refuses. The server writes its log before control.meta, so a kill inside the
very first request for a project or grant leaves `high_water` 0, and `finish` may delete that one, whose answer reached nobody.
"""
import sys

sys.dont_write_bytecode = True

from contextlib import contextmanager
import datetime
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import tarfile
import time
import urllib.parse

import bootstrap_host as host
import host_detect as detect
import kit
import projects

archive = projects.A
Blocked = archive.Blocked

PREFIX = 'ai-factory-storage'  # every Docker name starts with it; a real-engine test uses another one
FOLDER = '.ai-factory-archive'
RECORD, OPERATOR, COMPOSE, SERVER_TAR = 'archive-init.json', 'operator.json', 'compose.json', 'server-image.tar'
LABEL, SOURCE = detect.ARCHIVE_LABEL, 'ai-factory.source'
SERVICES = ('postgres', 'mongo', 'factory')
VOLUMES = ('state', 'pgdata', 'mongodata', 'postgres-setup', 'mongo-setup', 'server-config')  # state: created first, deleted last
HELPERS = ('seed', 'init')  # containers that live for one step
INITDB = '/docker-entrypoint-initdb.d'
STORAGE = Path('packages/storage')
SERVER = Path('runtime/storage')
IMAGES = SERVER / 'deploy/oci/manifest.json'
MACHINES = {'aarch64': 'arm64', 'arm64': 'arm64', 'x86_64': 'amd64', 'amd64': 'amd64'}
FLAGS = ('mongo_enabled', 'mongo_up', 'postgres_enabled', 'postgres_up', 'capture_enabled', 'registry_blocked')
KEYS = {'schema', 'run', 'state', 'kit', 'context', 'endpoint', 'engine_id', 'port', 'arch', 'images', 'release', 'started', 'healthy'}
QUICK, FETCH, UP, WAIT, POLL = 60, 1800, 180, 180, 1  # seconds

# The entrypoint of the image sources this during the first start. psql reads the password itself, and a
# failed statement is not written to the log, where it would show the password.
ROLE_SH = """PGHOST= PGHOSTADDR= psql -v ON_ERROR_STOP=1 --no-password --username postgres --dbname postgres <<'SQL'
SET log_min_error_statement = panic;
\\set password `cat %s/app.pw`
CREATE ROLE factory LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'password';
CREATE DATABASE factory OWNER factory;
SQL
""" % INITDB
USER_JS = """db.getSiblingDB('admin').createUser({
  user: 'factory',
  pwd: require('fs').readFileSync('%s/app.pw', 'utf8'),
  roles: [{role: 'readWrite', db: 'factory_archive'}],
});
""" % INITDB


def storage_manifest():
    return detect.CLONE / STORAGE / 'release-manifest.json'


def named(part):
    return PREFIX + '-' + part


def objects():
    """Every (kind, name) this module can ever create or delete."""
    return ([('container', named(s)) for s in SERVICES + HELPERS] + [('network', named(n)) for n in ('db', 'front')]
            + [('volume', named(v)) for v in VOLUMES])


# --- Docker ----------------------------------------------------------------------------------

class Unavailable(Blocked):
    """Docker did not answer a required query."""


class Engine:
    """The docker command, always with an explicit context."""

    def __init__(self, home, context=None, folder=None):
        self.folder = folder or folder_of(home)
        self.home, self.context = home, context
        self.cli = shutil.which('docker', path=detect.search_path(home))
        if not self.cli:
            raise Unavailable('no docker command found: install Docker, then run setup again')

    def run(self, *args, data=None, limit=QUICK, reader=None, writer=None):
        """The finished process, or None when it did not finish in time."""
        more = {}
        if self.folder.is_dir():  # every action; a preview may not have this folder and never builds
            more['BUILDX_CONFIG'] = str(self.folder / 'buildx')  # so that no builder of the user is the current one
        streams = {}
        if reader is not None:
            streams['reader'] = reader
        if writer is not None:
            streams['writer'] = writer
        return detect.run_docker(self.cli, self.home, args, self.context, data, limit, more, **streams)

    def stream(self, *args, reader=None, writer=None):
        """Transfer a tar directly through an open file descriptor. Never quote stream diagnostics."""
        result = self.run(*args, reader=reader, writer=writer, limit=FETCH)
        if result is None or result.returncode:
            raise Blocked('docker %s %s' % (args[0], ending(result)))

    def do(self, *args, data=None, limit=QUICK, quote=True):
        r = self.run(*args, data=data, limit=limit)
        if r is None or r.returncode:
            failure = Unavailable if r is None else Blocked
            raise failure('docker %s %s' % (' '.join(a for a in args[:2] if not a.startswith('-')), said(r) if quote else ending(r)))
        return r.stdout

    def rows(self, *args, limit=None):
        """Lines of a listing, or None when the engine did not answer."""
        return detect.fields(self.run(*args, limit=limit or detect.DOCKER_TIMEOUT))

    def listed(self, kind, label=LABEL):
        """{name: (archive label, Compose project, id)}. A list proves absence; a failed inspect does not."""
        *command, name, ident = {'container': ('ps', '-a', '--no-trunc', 'Names', 'ID'), 'network': ('network', 'ls', '--no-trunc', 'Name', 'ID'),
                                 'volume': ('volume', 'ls', 'Name', 'Name')}[kind]
        rows = self.rows(*command, '--format', '{{.%s}}\t{{.Label "%s"}}\t{{.Label "%sproject"}}\t{{.%s}}' % (
            name, label, detect.COMPOSE, ident), limit=QUICK)
        if rows is None or any(len(r) != 4 for r in rows):
            raise Unavailable('Docker context %s did not list its %ss' % (self.context, kind))
        return {r[0]: tuple(r[1:]) for r in rows}

    def image(self, ref, *, require_answer=False):
        """(architecture, id, labels) or None."""
        r = self.run('image', 'inspect', '--format', '{{.Architecture}}\t{{.Id}}\t{{json .Config.Labels}}', ref)
        if require_answer and r is None:
            raise Unavailable('Docker did not answer image inspect in time')
        if r is None or r.returncode:
            return None
        arch, ident, labels = r.stdout.decode('utf-8', 'replace').strip().split('\t')
        try:
            labels = json.loads(labels) or {}
        except ValueError:
            labels = {}
        return arch, ident, labels

    def info(self):
        rows = self.rows(*detect.DOCKER_ASKS['info'])
        if not rows or len(rows[0]) != 4 or not rows[0][2]:
            return None
        return dict(zip(('system', 'machine', 'id', 'version'), rows[0]))


def ending(r):
    return 'did not finish in time' if r is None else 'failed (exit %d)' % r.returncode


def said(r):
    """How a command ended, with its last line. Never used for a command that can print a container's log."""
    lines = [] if r is None else r.stderr.decode('utf-8', 'replace').strip().splitlines()
    for line in reversed(lines):
        line = line.strip()
        if line and not line.startswith(("Run 'docker ", "See 'docker ")):
            return ending(r) + ': ' + line[:300]
    return ending(r)


def endpoints(home):
    """{context: endpoint} as docker knows them without DOCKER_HOST."""
    rows = Engine(home).rows(*detect.DOCKER_ASKS['contexts'])
    if not rows or any(len(r) != 2 for r in rows):
        raise Unavailable('the docker command did not list its contexts')
    return dict(rows)


def open_engine(home, target, folder=None):
    """The engine of a preview or a record; refused when the context leads to another one now."""
    name = target['context']
    endpoint = endpoints(home).get(name)
    if endpoint is None:
        raise Unavailable('context %s is not known to docker' % name)
    if not detect.local_endpoint(endpoint):
        raise Blocked('Docker context %s is not on this machine' % name)
    engine = Engine(home, name, folder)
    info = engine.info()
    if info is None:
        raise Unavailable('Docker context %s does not answer: start Docker, then run setup again' % name)
    if (endpoint, info['id']) != (target['endpoint'], target['engine_id']):
        reason = 'Docker context %s leads to another engine than before; nothing is changed' % name
        if folder is not None:
            reason += '. Switch back to the recorded engine or move the dashboard folder aside and run setup again'
        raise Blocked(reason)
    return engine


# --- the folder and the record ----------------------------------------------------------------

def folder_of(home):
    return Path(os.path.realpath(home)) / FOLDER


RESUME_RESTORE = ('archive restore is unfinished; repeat bootstrap_host.py restore. While filling, use any set of this run. '
                  'Once filled, use the same set. If the engine is lost, choose a new one with --context NAME. '
                  'Restore starts over if the old engine is unreachable or holds no objects of this run. '
                  'Before removing anything, see “Before a restore” in docs/reference/managed-kit-connections/restore.md')
RESTORE_LABEL = 'ai-factory.restore'
RESTORING = ('FILLING', 'FILLED')


UPDATE_WARNING = 'Do not run compose down while the archive is UPDATING.'
RESUME_UPDATE = (UPDATE_WARNING + ' Run bootstrap_host.py update-archive --home HOME --kit KIT '
                 'to preview the return to the old server.')


def available_record(folder):
    record = read_record(folder)
    if record and record.get('state') in RESTORING:
        raise Blocked(RESUME_RESTORE)
    if record and record.get('state') == 'UPDATING':
        raise Blocked(RESUME_UPDATE)
    return record


def read_record(folder):
    """The checked record, or None when there is none. An unreadable one raises."""
    try:
        doc = projects.private_json(folder / RECORD)
    except ValueError as exc:  # also invalid JSON
        raise Blocked('%s cannot be read: %s' % (RECORD, host.why(exc))) from None
    if doc is None:
        if detect.exists(folder / RECORD):
            raise Blocked(RECORD + ' exists but holds no record')
        return None
    pending = isinstance(doc, dict) and doc.get('state') in RESTORING
    required = KEYS | {'restore'} if pending else KEYS
    if isinstance(doc, dict) and doc.get('state') == 'UPDATING':
        required = KEYS | {'previous'}
    optional = {'server_flags'}
    if pending:
        optional.update(('set_sha256', 'copy_credentials', 'imported_from'))
    if (not isinstance(doc, dict) or doc.get('schema') != 1
            or doc.get('state') not in ('STARTED', 'HEALTHY', 'UPDATING') + RESTORING
            or ('server_flags' in doc and doc['server_flags'] != ['-session-extracts'])
            or not required <= doc.keys() <= required | optional
            or ('copy_credentials' in doc and doc['copy_credentials'] is not True)
            or ('set_sha256' in doc and not re.fullmatch('[0-9a-f]{64}', str(doc['set_sha256'])))
            or ('restore' in doc and (not isinstance(doc['restore'], str) or not re.fullmatch('[0-9a-f]{32}', doc['restore'])))
            or not re.fullmatch('[0-9a-f]{32}', str(doc['run'])) or type(doc['port']) is not int
            or doc['arch'] not in ('arm64', 'amd64') or not isinstance(doc['images'], dict)
            or {k: type(v) for k, v in doc['images'].items()} != {'postgres': str, 'mongo': str, 'server': dict}
            or {k: type(v) for k, v in doc['images']['server'].items()} != {'tag': str, 'id': str}
            or not all(isinstance(doc[k], str) for k in ('kit', 'context', 'endpoint', 'engine_id', 'release'))):
        raise Blocked(RECORD + ' is not a record of this command')
    if 'previous' in doc:
        previous = doc['previous']
        if (not isinstance(previous, dict) or set(previous) != {'images', 'release', 'postgres', 'mongo'}
                or not isinstance(previous['release'], str) or not isinstance(previous['images'], dict)
                or set(previous['images']) != set(doc['images'])
                or not isinstance(previous['images']['server'], dict)
                or {k: type(v) for k, v in previous['images']['server'].items()} != {'tag': str, 'id': str}
                or any(previous['images'][db] != doc['images'][db] or not isinstance(previous[db], list)
                       or len(previous[db]) != 2 or not all(isinstance(x, str) and x for x in previous[db])
                       for db in ('postgres', 'mongo'))):
            raise Blocked('invalid previous archive in ' + RECORD)
    if 'imported_from' in doc:
        import archive_import
        archive_import.validate(doc['imported_from'])
    return doc


def write_json(path, doc):
    kit.atomic(path, (json.dumps(doc, indent=1) + '\n').encode())


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


@contextmanager
def locked(home):
    """The folder, for one action at a time. An error of the disk inside becomes a refusal with its reason."""
    try:
        with lock(folder_of(home)) as folder:
            yield folder
    except OSError as exc:
        name = ' (%s)' % os.path.basename(str(exc.filename)) if exc.filename else ''
        raise Blocked('a file operation failed%s: %s; run setup again' % (name, host.why(exc))) from exc


@contextmanager
def lock(folder, subject="archive"):
    if sys.platform.startswith('linux'):
        problems = host.on_drive([('the %s folder' % subject, folder)])
        if problems:
            raise Blocked('; '.join(problems))
    if not os.path.lexists(folder):
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:  # another setup made it just now; the lock decides
            pass
    archive.private_dir(folder, '~/' + folder.name)
    fd = os.open(folder / 'lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Blocked('another setup is working on the ' + subject) from None
        yield folder
    finally:
        os.close(fd)


def approval(record, port=None):
    """What the approval of `finish` or `start` covers: this run in this place, and the port that will be used."""
    return {**{k: record[k] for k in ('run', 'context', 'engine_id')}, 'recorded_port': record['port'], 'port': port or record['port']}


def expect(folder, root, state, target=None):
    record = available_record(folder)
    if record is None or record['state'] != state or (target is not None and approval(record, target.get('port')) != target):
        raise Blocked('the archive changed since the preview: run setup again')
    if detect.same_folder(record['kit']) != detect.same_folder(root):
        raise Blocked('the archive record belongs to another kit folder')
    return record


# --- health ------------------------------------------------------------------------------------

def answer(folder, port):
    """None when 127.0.0.1:port is this archive and it works; else (kind, reason).

    A plain 200 proves nothing: without its config file the server answers as file-only. `ingestion` is given only to the
    operator of the server, so it proves that the port of this machine leads to the archive with our secret."""
    server = archive.Server({'endpoint': 'http://127.0.0.1:%d' % port, 'operator_secret_file': str(folder / OPERATOR)},
                            timeout=detect.HTTP_TIMEOUT)
    try:
        code, report = server.request('GET', '/health')
    except Blocked:
        return 'silent', 'port %d does not answer' % port
    except Exception:
        code, report = 200, None
    if code != 200 or not isinstance(report, dict) or any(type(report.get(f)) is not bool for f in FLAGS):
        return 'foreign', 'port %d answers, but not with an archive health report' % port
    if report.get('mode') != 'both' or not report['capture_enabled'] or report['registry_blocked']:
        return 'wrong', 'the archive on port %d reports mode %s, capture %s, registry %s' % (
            port, str(report.get('mode'))[:20], 'on' if report['capture_enabled'] else 'off',
            'blocked' if report['registry_blocked'] else 'not blocked')
    down = [db for db in ('mongo', 'postgres') if not report[db + '_up']]
    if down:
        return 'down', 'the archive on port %d answers, but %s is down' % (port, ' and '.join(down))
    try:
        code, report = server.request('GET', '/health', headers={'X-Operator-Secret': server._operator()})
    except Blocked as exc:
        return 'foreign', str(exc)
    except Exception:
        report = None
    if code != 200 or not isinstance(report, dict) or not isinstance(report.get('ingestion'), dict):
        return 'foreign', 'the archive on port %d does not accept the operator secret of this archive' % port
    return ('wrong', 'the ingestion of the archive is blocked') if report['ingestion'].get('blocked') else None


def factory_running(engine, record):
    factory = engine.listed('container').get(named('factory'))
    return (factory and factory[0] == record['run']
            and engine.rows('container', 'inspect', '--format', '{{.State.Status}}', factory[2]) == [['running']])


KEEP_HEALTHY_CONTAINERS = True


def bring_up(engine, folder, record):
    """Compose up, then wait until the archive answers from this process."""
    only_ours(engine, record['run'])
    preserve = record['state'] != 'HEALTHY' or KEEP_HEALTHY_CONTAINERS
    options = ['--no-recreate'] if preserve else []
    up = engine.run('compose', '-p', PREFIX, '-f', folder / COMPOSE, 'up', '-d', '--pull', 'never', *options, limit=UP)
    success = up is not None and not up.returncode
    try:
        containers = only_ours(engine, record['run'])
    except Unavailable:
        if success or record['state'] != 'HEALTHY':
            raise
        raise Unavailable('docker compose up ' + said(up) + ', and Docker did not list the containers; check Docker, then run setup again')
    recovery = ''
    if not success and record['state'] == 'HEALTHY':
        stop = shlex.join(['docker', '--context', engine.context, 'compose', '-p', PREFIX, '-f', str(folder / COMPOSE), 'down'])
        recovery = ('; read the container logs first, `down` deletes them; then stop the archive with %s '
                    '(the data stays in the volumes) and run setup again') % stop
    if success:
        for service in SERVICES:
            name = named(service)
            if name not in containers:
                rows = engine.rows(*detect.DOCKER_ASKS['containers'], limit=QUICK) or []
                others = [row[0] for row in rows if len(row) == 6 and row[3:5] == [PREFIX, service]]
                detail = '; found ' + ', '.join(others) + ' for service ' + service if others else ''
                raise Blocked('docker compose up did not provide container ' + name + detail)
            if containers[name][:2] != (record['run'], PREFIX):
                raise foreign(engine, 'container', name, containers[name][1])
    deadline = time.monotonic() + WAIT
    while not recovery:
        problem = answer(folder, record['port'])
        if problem is None:
            if not success:
                raise Blocked('docker compose up %s; another server may be answering on port %d' % (said(up), record['port']))
            if factory_running(engine, record):
                return
            problem = ('silent', 'cannot confirm this factory')
        if not success or time.monotonic() > deadline:
            break
        time.sleep(POLL)
    states = engine.rows('ps', '-a', '--format', '{{.Names}}\t{{.State}}\t{{.Status}}', limit=QUICK) or []
    states = {r[0]: r[1:] for r in states if len(r) == 3}
    failure = '' if success else 'docker compose up ' + said(up)
    for service in SERVICES:
        state, status = states.get(named(service), ('absent', ''))
        if state != 'running' or 'unhealthy' in status or 'starting' in status:
            code = re.search(r'\((\d+)\)', status)
            reason = 'the archive did not become healthy in %d minutes: ' % (WAIT // 60) if success else failure + '; '
            raise Blocked(reason + '%s is %s%s; its log: docker --context %s logs %s%s' % (
                service, state if state != 'running' else 'running, but not healthy',
                ' (exit %s)' % code.group(1) if code else '', engine.context, named(service), recovery))
    if recovery:
        raise Blocked(failure + recovery)
    failed = '' if success else '; ' + failure
    if problem[0] in ('silent', 'foreign'):
        raise Blocked('the archive started but 127.0.0.1:%d does not reach it from here%s' % (record['port'], failed))
    raise Blocked(problem[1] + failed)


# --- images --------------------------------------------------------------------------------------

def database_image(engine, ref, arch):
    if (engine.image(ref) or ('',))[0] != arch:
        engine.do('pull', '--platform', 'linux/' + arch, ref, limit=FETCH)
    found = engine.image(ref)
    if found is None or found[0] != arch:  # an index digest can name an image of another architecture
        raise Blocked('the image %s is for %s, not for this engine' % (ref, found[0] if found else 'an unknown architecture'))


def server_image(engine, tag, release, arch):
    """The id of the local server image when it is the wanted one, or None."""
    found = engine.image(tag)
    return found[1] if found and found[0] == arch and found[2].get(SOURCE) == release else None


def images(engine, package, arch):
    """Pull and build what is not there yet. Reused by the next run after a stop."""
    pinned = json.loads((package / IMAGES).read_bytes())['runtime_images']
    out = {db: '%s@%s' % (db, pinned[db]['linux_%s_digest' % arch]) for db in ('postgres', 'mongo')}
    for ref in out.values():
        database_image(engine, ref, arch)
    release = hashlib.sha256((package / 'release-manifest.json').read_bytes()).hexdigest()
    tag, source = '%s:%s-%s' % (PREFIX, release[:12], arch), package / SERVER
    if not server_image(engine, tag, release, arch):
        if not os.path.lexists(engine.folder / 'buildx'):
            os.mkdir(engine.folder / 'buildx', 0o700)
        engine.do('buildx', 'build', '--load', '--platform', 'linux/' + arch, '-f', source / 'deploy/oci/Dockerfile',
                  '--label', '%s=%s' % (SOURCE, release), '-t', tag, source, limit=FETCH)
    ident = server_image(engine, tag, release, arch)
    if not ident:
        raise Blocked('the image %s is for %s, not for this engine' % (tag, (engine.image(tag) or ['an unknown architecture'])[0]))
    out['server'] = {'tag': tag, 'id': ident}
    return out, release


# --- what is created ------------------------------------------------------------------------------

def compose_model(record):
    """The Compose file. Volumes are external: `down -v` cannot delete them, and a lost one is never replaced by an empty one."""
    label = {LABEL: record['run']}

    def service(name, image, volumes, **more):
        return {'image': image, 'container_name': named(name), 'platform': 'linux/' + record['arch'], 'labels': label,
                'restart': 'unless-stopped', 'volumes': ['%s:%s' % v for v in volumes], 'networks': ['db'], **more}

    def check(*command):  # by service name: during the first start both images run a server on loopback or a socket only
        return {'test': ['CMD', *command], 'interval': '30s', 'timeout': '10s', 'retries': 3, 'start_period': '150s', 'start_interval': '3s'}
    return {
        'name': PREFIX,
        'services': {
            'postgres': service(
                'postgres', record['images']['postgres'], [('pgdata', '/var/lib/postgresql/data'), ('postgres-setup', INITDB + ':ro')],
                environment={'POSTGRES_USER': 'postgres', 'POSTGRES_PASSWORD_FILE': INITDB + '/superuser.pw'},
                healthcheck=check('pg_isready', '-h', 'postgres', '-U', 'factory', '-d', 'factory')),
            'mongo': service(
                'mongo', record['images']['mongo'], [('mongodata', '/data/db'), ('mongo-setup', INITDB + ':ro')],
                environment={'MONGO_INITDB_ROOT_USERNAME': 'root', 'MONGO_INITDB_ROOT_PASSWORD_FILE': INITDB + '/root.pw'},
                # Without the first an unnamed volume appears at every recreate. The second holds the logs that mongosh writes during
                # the first start, into its home, which is the data volume in this image.
                tmpfs=['/data/configdb', '/data/db/.mongodb:size=64m,mode=1777'],
                # Not mongosh: it writes a log per call, so any place for them is full one day and the check then fails.
                healthcheck=check('bash', '-c', 'exec 3<>/dev/tcp/mongo/27017')),
            'factory': {**service(
                'factory', record['images']['server']['tag'], [('state', '/state'), ('server-config', '/config:ro')],
                pull_policy='never', read_only=True, tmpfs=['/tmp'], cap_drop=['ALL'], security_opt=['no-new-privileges:true'],
                depends_on={db: {'condition': 'service_healthy'} for db in ('postgres', 'mongo')},
                ports=['127.0.0.1:%d:8777' % record['port']],
                command=['-state', '/state', '-config', '/config/config.json', '-operator-token', '/config/operator.json',
                         '-listen', '0.0.0.0:8777', '-dev-allow-nonloopback', *record.get('server_flags', [])]), 'networks': ['db', 'front']},
        },
        'volumes': {v: {'external': True, 'name': named(v)} for v in VOLUMES},
        'networks': {'db': {'name': named('db'), 'internal': True, 'labels': label}, 'front': {'name': named('front'), 'labels': label}},
    }


def setup_files(secret):
    """{volume: (mount, [(name, content, owner, mode)])}. The server is uid 0 without capabilities, both databases are uid 999."""
    # Host names, user names and passwords are permanent: the server's ledger keys its data by a hash of the whole URI and DSN.
    config = {'mongo_enabled': True, 'postgres_enabled': True, 'capture_enabled': True,
              'mongo_uri': 'mongodb://factory:%s@mongo:27017/?authSource=admin' % secret['mongo'],
              'mongo_db': 'factory_archive', 'mongo_collection': 'archive',
              'postgres_dsn': 'postgres://factory:%s@postgres:5432/factory?sslmode=disable' % secret['postgres']}
    return {
        'server-config': ('/config', [('config.json', json.dumps(config), 0, 0o400),
                                      ('operator.json', json.dumps({'id': 'operator', 'secret': secret['operator']}), 0, 0o400)]),
        'postgres-setup': (INITDB, [('superuser.pw', secret['postgres root'], 999, 0o400), ('app.pw', secret['postgres'], 999, 0o400),
                                    ('10-role.sh', ROLE_SH, 999, 0o444)]),
        'mongo-setup': (INITDB, [('root.pw', secret['mongo root'], 999, 0o400), ('app.pw', secret['mongo'], 999, 0o400),
                                 ('10-user.js', USER_JS, 999, 0o444)]),
    }


def tarball(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w') as tar:
        for name, content, owner, mode in files:
            entry = tarfile.TarInfo(name)
            entry.size, entry.uid, entry.gid, entry.mode, entry.mtime = len(content), owner, owner, mode, int(time.time())
            tar.addfile(entry, io.BytesIO(content.encode()))
    return out.getvalue()


@contextmanager
def helper(engine, record, volume, mount):
    """The name of a container that is created with one volume, never started, and removed."""
    drop(engine, record, 'container', named('seed'))
    engine.do('create', '--name', named('seed'), '--label', '%s=%s' % (LABEL, record['run']), '--network', 'none', '--pull', 'never',
              '-v', '%s:%s' % (named(volume), mount), record['images']['server']['tag'])
    try:
        yield named('seed')
    finally:
        drop(engine, record, 'container', named('seed'))


def backup_seed(engine, record, found):
    name = named('seed')
    if (found[0] != record['run'] or found[1] or engine.listed('container', RESTORE_LABEL).get(name) != ('', '', found[2])):
        raise foreign(engine, 'container', name, found[1])
    rows = engine.rows('container', 'inspect', '--format', '{{.State.Status}}', found[2])
    if not rows or len(rows) != 1 or rows[0][0] != 'created':
        raise Blocked('seed container was started or cannot be checked')


def remove_seed(engine, record, expected=None):
    name = named('seed')
    found = engine.listed('container').get(name)
    if found:
        if found[0] != record['run'] or found[1] or (expected and expected != found[2]):
            raise foreign(engine, 'container', name, found[1])
        if 'restore' in record:
            pending = engine.listed('container', RESTORE_LABEL).get(name)
            if record['state'] != 'FILLING' or pending != (record['restore'], '', found[2]):
                raise Blocked('seed belongs to another action; repeat the restore preview')
        else:
            backup_seed(engine, record, found)
        engine.do('rm', found[2])


@contextmanager
def seed(engine, record, volume, mount):
    """One unstarted container for docker cp during backup or restore."""
    labels = ['--label', '%s=%s' % (LABEL, record['run'])]
    if 'restore' in record:
        labels.extend(['--label', '%s=%s' % (RESTORE_LABEL, record['restore'])])
    engine.do('create', '--name', named('seed'), *labels, '--network', 'none', '--pull', 'never',
              '-v', '%s:%s' % (named(volume), mount), record['images']['server']['tag'])
    try:
        yield named('seed')
    finally:
        remove_seed(engine, record)


def foreign(engine, kind, name, project=''):
    """`project` is its Compose project: with ours, another name does not help (see only_ours)."""
    return Blocked('%s %s exists in context %s and was not created by this run; it is left as it is. Setup goes on only without it: when '
                   'it holds nothing you need, remove %s, then run setup again' % (
                       kind, name, engine.context, 'or rename it' if kind == 'container' and project != PREFIX else 'it'))


def only_ours(engine, run):
    """Refuse a container or network of our Compose project that is not of this run. Compose finds its containers by project and
    service label, whatever their name is, and would replace a foreign one."""
    containers = engine.listed('container')
    for kind, objects_here in (('container', containers), ('network', engine.listed('network'))):
        for name, (label, project, _) in objects_here.items():
            if project == PREFIX and label != run:
                raise foreign(engine, kind, name, project)
    return containers


def nothing_here(engine):
    """Refuse when the engine holds anything that a new archive would use."""
    for kind in ('container', 'network', 'volume'):
        here = engine.listed(kind)
        for name in (n for k, n in objects() if k == kind and n in here):
            raise foreign(engine, kind, name, here[name][1])
    only_ours(engine, None)


def drop(engine, record, kind, name):
    """Delete one object of an unfinished run. The only place that deletes a Docker object."""
    if record['state'] != 'STARTED' or (kind, name) not in objects():
        raise Blocked('%s %s is not part of an unfinished archive; it is not deleted' % (kind, name))
    label, project, ident = engine.listed(kind).get(name, (None, None, None))
    if label is None:
        return
    if label != record['run']:
        raise foreign(engine, kind, name, project)
    engine.do(*{'container': ('rm', '-f'), 'network': ('network', 'rm'), 'volume': ('volume', 'rm')}[kind], ident)  # a volume has no id


# --- the actions ------------------------------------------------------------------------------------

def create(home, root, package, target):
    """A new archive on the engine of the preview: `target` is `probe(...)['target']`, `package` the exported release."""
    with locked(home) as folder:
        return create_locked(home, folder, root, package, target)


def create_locked(home, folder, root, package, target):
    problem = without_record(folder)
    if problem or available_record(folder) is not None:
        raise Blocked(problem or 'the archive changed since the preview: run setup again')
    return build(home, folder, root, Path(package), target)


def build(home, folder, root, package, target):
    engine = open_engine(home, target)
    problem = port_problem(target['port'])
    if problem:
        raise Blocked(problem)
    nothing_here(engine)
    sweep(folder)
    pulled, release = images(engine, package, target['arch'])
    kit.atomic(folder / SERVER_TAR, engine.do('save', pulled['server']['tag'], limit=FETCH))
    for name in ('capture', 'search', 'logs'):
        if not os.path.lexists(folder / name):
            os.mkdir(folder / name, 0o700)
    secret = {name: secrets.token_urlsafe(32) for name in ('operator', 'postgres root', 'postgres', 'mongo root', 'mongo')}
    record = {'schema': 1, 'run': secrets.token_hex(16), 'state': 'STARTED', 'kit': str(root), 'context': target['context'],
              'endpoint': target['endpoint'], 'engine_id': target['engine_id'], 'port': target['port'], 'arch': target['arch'],
              'images': pulled, 'release': release, 'started': now(), 'healthy': None}
    # The record comes first: a secret file without a record then always means a lost record, never an unfinished run.
    write_json(folder / RECORD, record)
    write_json(folder / OPERATOR, {'id': 'operator', 'secret': secret['operator']})
    write_json(folder / COMPOSE, compose_model(record))
    for volume in map(named, VOLUMES):
        engine.do('volume', 'create', '--label', '%s=%s' % (LABEL, record['run']), volume)
        if engine.listed('volume').get(volume, ('',))[0] != record['run']:  # `volume create` succeeds for a volume that exists
            raise foreign(engine, 'volume', volume)
    for volume, (mount, files) in setup_files(secret).items():
        with helper(engine, record, volume, mount) as container:
            engine.do('cp', '-', container + ':' + mount, data=tarball(files))
    engine.do('run', '--rm', '--name', named('init'), '--label', '%s=%s' % (LABEL, record['run']), '--network', 'none', '--pull', 'never',
              '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '-v', named('state') + ':/state',
              '-v', named('server-config') + ':/config:ro', pulled['server']['tag'],
              '-state', '/state', '-config', '/config/config.json', '-init', quote=False)
    bring_up(engine, folder, record)
    return healthy(folder, record)


def sweep(folder):
    """Remove the temporary files of an interrupted write. Called under the archive lock."""
    for stray in folder.glob('.kit-*'):
        if stray.is_symlink() or not stray.is_dir():
            stray.unlink()
        else:
            shutil.rmtree(stray)


def healthy(folder, record):
    record.update(state='HEALTHY', healthy=now())
    write_json(folder / RECORD, record)
    return {'status': 'HEALTHY', 'notes': [
        'stop the archive: docker --context %s compose -p %s -f %s down' % (record['context'], PREFIX, folder / COMPOSE),
        'its data stays in the Docker volumes %s' % ', '.join(map(named, VOLUMES)),
        'its operator secret and record are in ' + str(folder),
        'run bootstrap_host.py backup to save the archive; no automatic backup is scheduled']}


def finish(home, root, package, target):
    """Record an archive that works already; else delete the unfinished one, which holds nothing, and create it again."""
    with locked(home) as folder:
        return finish_locked(home, folder, root, package, target)


def finish_locked(home, folder, root, package, target):
    record = expect(folder, root, 'STARTED', target)
    used_nowhere(root)
    sweep(folder)
    engine = open_engine(home, record)
    if answer(folder, record['port']) is None:
        return healthy(folder, record)
    problem = port_problem(target['port'])
    if problem and (target['port'] != record['port'] or not factory_running(engine, record)):
        raise Blocked(problem)
    discard(engine, folder, record, Path(package))
    return build(home, folder, root, Path(package), {**record, 'port': target['port']})


def used_nowhere(root):
    """Refuse when the kit already uses an archive."""
    try:
        doc = projects.load(root)
    except Exception as exc:
        raise Blocked('the project list cannot be read, so the unfinished archive is not deleted: ' + host.why(exc)) from None
    if detect.exists(Path(root) / kit.STATE / archive.CONFIG) or any('archive' in e for e in (doc or projects.empty())['projects']):
        raise Blocked('the unfinished archive is already connected to this kit; it is not deleted')


def discard(engine, folder, record, package):
    for kind in ('container', 'network', 'volume'):  # every check comes before the first deletion
        here = engine.listed(kind)
        for name in (n for k, n in objects() if k == kind and n in here and here[n][0] != record['run']):
            raise foreign(engine, kind, name, here[name][1])
    only_ours(engine, record['run'])
    volumes = [n for k, n in reversed(objects()) if k == 'volume' and n in here]  # `here` lists the volumes last
    if volumes:
        record = {**record, 'images': images(engine, package, record['arch'])[0]}  # the helper container needs the server image
        must_be_empty(engine, record)
    for kind, name in objects():
        if kind != 'volume':
            drop(engine, record, kind, name)
    if volumes:
        must_be_empty(engine, record)  # again, now that no server can write
    for name in volumes:
        drop(engine, record, 'volume', name)
    for name in (OPERATOR, COMPOSE, RECORD):  # the record last: a stop here is continued
        if os.path.lexists(folder / name):
            os.unlink(folder / name)


def must_be_empty(engine, record):
    """Refuse unless the control registry of the state volume was never used: its high water counts every project and grant."""
    if named('state') not in engine.listed('volume'):  # it is created first and deleted last, so it was lost
        raise Blocked('the volume %s is missing, so whether the unfinished archive holds anything is unknown; it is not deleted' % named('state'))
    with helper(engine, record, 'state', '/state:ro') as container:
        r = engine.run('cp', container + ':/state/control.meta', '-')
    if r is not None and r.returncode and b'Could not find the file' in r.stderr:  # any other failure refuses
        return
    try:
        with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tar:
            used = json.loads(tar.extractfile(tar.getmembers()[0]).read())['high_water']
        if type(used) is not int:
            raise ValueError
    except Exception:
        raise Blocked('whether the unfinished archive holds anything cannot be read (control.meta); it is not deleted') from None
    if used != 0:
        raise Blocked('the unfinished archive already holds projects or grants; it is not deleted. '
                      'Record it with kit.py project archive')


def start(home, root, target):
    """Start a finished archive again. Creates no volume, writes no secret and never initialises."""
    with locked(home) as folder:
        record = expect(folder, root, 'HEALTHY', target)
        return start_locked(home, folder, record)


class VolumeProblem(Blocked):
    pass


def check_volumes(engine, record):
    here = engine.listed('volume')
    restore = 'run bootstrap_host.py restore. See “Before a restore” in docs/reference/managed-kit-connections/restore.md'
    for volume in map(named, VOLUMES):
        if volume not in here:
            raise VolumeProblem('data volume %s of the archive is missing; it is never created empty. %s' % (volume, restore))
        if here[volume][0] != record['run']:
            raise VolumeProblem('volume %s does not carry the label of this archive; the archive is not started with it. %s' % (volume, restore))


def start_locked(home, folder, record):
    if record['state'] not in ('HEALTHY', 'FILLED'):
        raise Blocked('finish bootstrap_host.py restore before starting the archive')
    archive.private_file(folder / OPERATOR, 'the operator secret file of the archive')
    archive.private_file(folder / COMPOSE, 'the Compose file of the archive')
    engine = open_engine(home, record)
    check_volumes(engine, record)
    tag = record['images']['server']['tag']
    if not server_image(engine, tag, record['release'], record['arch']):
        archive.private_file(folder / SERVER_TAR, 'the saved server image of the archive')
        with (folder / SERVER_TAR).open('rb') as image:
            engine.stream('load', reader=image)
        if not server_image(engine, tag, record['release'], record['arch']):
            raise Blocked('the saved server image does not hold ' + tag)
    for db in ('postgres', 'mongo'):
        database_image(engine, record['images'][db], record['arch'])
    bring_up(engine, folder, record)
    return {'status': 'HEALTHY', 'notes': []}


def configure_arguments(home, root, python):
    """Arguments of kit.py that connect this kit to the archive. macOS: ~/Library/LaunchAgents must exist before."""
    folder = folder_of(home)
    record = expect(folder, root, 'HEALTHY')
    out = ['project', 'archive', '--root', str(root), '--endpoint', 'http://127.0.0.1:%d' % record['port'],
           '--operator-secret-file', str(folder / OPERATOR), '--capture-dir', str(folder / 'capture'), '--search-dir', str(folder / 'search'),
           '--search-routes', str(Path(root) / archive.SEARCH_CLIENT.replace('archive_search.py', 'search-routes.json')), '--apply']
    if sys.platform != 'darwin':
        return out + ['--worker', 'none']  # no worker per project: `kit.py project worker` installs the one of the kit
    return out + ['--worker', 'launchd', '--agents-dir', str(folder.parent / 'Library/LaunchAgents'), '--log-dir', str(folder / 'logs'),
                  '--python', str(python)]


# --- detection (read-only) -------------------------------------------------------------------------

def port_problem(port):
    problem = detect.port_problem(port)
    return problem and ('port %d is in use' % port if 'is in use' in problem else problem) + ': free it or choose another with --archive-port'


def without_record(folder):
    """Why a folder without a record cannot get a new archive, or None."""
    left = [n for n in (OPERATOR, COMPOSE) if detect.exists(folder / n)] if not detect.exists(folder / RECORD) else []
    return '~/%s holds %s but no record; it may belong to an archive: look, nothing is changed' % (FOLDER, ' and '.join(left)) if left else None


def row(state, reason, do=None, target=None, notes=()):
    return {'state': state, 'reason': reason, 'do': do, 'target': target, 'notes': list(notes), 'refused': None}


def probe(home, root, evidence=(), context=None, new=False, port=None, docker=None):
    """{'state', 'reason', 'do': create|finish|start|None, 'target', 'notes', 'refused': why setup may do nothing at all}. Writes nothing.

    `evidence` is `Survey.archive_evidence()`; `new` is --new-archive; `docker` is `detect.docker_facts()`. None: archive.json
    exists without a record of this command, so the archive is not ours to judge."""
    folder = folder_of(home)
    try:
        record = read_record(folder)
        if record and record['state'] in RESTORING:
            return dict(row('CONFLICT', RESUME_RESTORE), refused=RESUME_RESTORE)
        if record and record['state'] == 'UPDATING':
            return dict(row('CONFLICT', RESUME_UPDATE), refused=RESUME_UPDATE)
        config = projects.private_json(Path(root) / kit.STATE / archive.CONFIG)
        if record is None:
            return None if config is not None else fresh(home, folder, list(evidence), context, new, port or urllib.parse.urlsplit(
                archive.ENDPOINT).port, docker or detect.docker_facts(home, context))
        out = recorded(home, folder, root, record, config, port)
        if context not in (None, record['context']) and out['state'] != 'CONFLICT':
            out.update(do=None, target=None, refused=elsewhere(record, context))
        return out
    except (ValueError, OSError) as exc:
        return row('CONFLICT', 'the archive record or archive.json cannot be used: ' + host.why(exc))


def elsewhere(record, context):
    here = record['context']
    return 'the %s of this kit is in Docker context %s, not in %s, and nothing is moved or deleted: %s. How to remove it by hand: %s' % (
        'unfinished archive' if record['state'] == 'STARTED' else 'archive', here, context,
        ('finish it there' if record['state'] == 'STARTED' else 'use it there') + ' (--context %s, or no --context)' % here,
        'docs/reference/managed-kit-connections/archive.md, "The archive that `setup` creates"')


def recorded(home, folder, root, record, config, port):
    if detect.same_folder(record['kit']) != detect.same_folder(root):
        return row('CONFLICT', 'the archive record belongs to another kit folder')
    if record['state'] == 'STARTED':
        if config is not None:
            return row('CONFLICT', 'the archive was not finished, but archive.json exists; nothing is deleted')
        out = row('PARTIAL', 'the creation of the archive was interrupted', 'finish', approval(record, port))
    else:
        if config is not None and archive.check_endpoint(config) != 'http://127.0.0.1:%d' % record['port']:
            return row('CONFLICT', 'archive.json names another endpoint than the archive record (port %d)' % record['port'])
        problem = answer(folder, record['port'])
        if problem is None:
            return row('PRESENT', 'created by this kit, answers on port %d' % record['port'])
        if problem[0] not in ('silent', 'down'):
            return row('CONFLICT', problem[1])
        out = row('STOPPED', problem[1], 'start', approval(record))
    try:
        engine = open_engine(home, record)
        if out.get('do') == 'start':
            check_volumes(engine, record)
    except Blocked as exc:
        out.update(reason='%s; %s' % (out['reason'], exc), do=None, target=None)
        if isinstance(exc, VolumeProblem):
            out['action'] = 'run bootstrap_host.py restore'
        elif out['state'] == 'STOPPED':
            out['action'] = 'check the recorded Docker engine'
    return out


def way_to_search(names, known):
    """What the owner can do about contexts that were not searched."""
    remote = [n for n in names if n != detect.HOST_ENGINE and not detect.local_endpoint(known[n])]
    silent, steps = [n for n in names if n != detect.HOST_ENGINE and n not in remote], []
    if remote:
        steps.append('remote contexts %s were not asked. Check them separately' % ', '.join(remote))
    if silent:
        steps.append('make %s answer' % ', '.join(silent))
    if detect.HOST_ENGINE in names:  # a context for an engine on another machine would not be asked either
        steps.append('no context leads to the engine of DOCKER_HOST: ' + (
            'make one with `docker context create`, or ' if detect.local_endpoint(os.environ.get('DOCKER_HOST', '')) else '')
            + 'unset DOCKER_HOST when that engine holds no archive of yours')
    return '; '.join(steps)


def fresh(home, folder, evidence, context, new, port, docker):
    """No record: may a new archive be created, and on which engine?"""
    if evidence:
        return row('CONFLICT', ('--new-archive does not apply: this kit already has traces of an archive: ' if new else
                                'archive.json is absent, but these exist: ') + ', '.join(evidence))
    problem = without_record(folder)
    if problem:
        return row('CONFLICT', problem)
    if not 1024 <= port <= 65535:
        return row('CONFLICT', '--archive-port must be between 1024 and 65535')
    known = {c['name']: c['endpoint'] for c in docker['contexts']}
    if not known:
        return row('CONFLICT' if docker['cli'] else 'WAITING_OWNER', docker['problem'] + ': install or start Docker, then run setup again; or '
                   'connect an existing archive with `kit.py project archive`')
    if context and context not in known:
        return row('WAITING_OWNER', 'context %s is not known to docker' % context)
    if context and not detect.local_endpoint(known[context]):
        return row('WAITING_OWNER', 'Docker context %s is not on this machine; an archive is created only on an engine of this machine' % context)
    found, unsearched = {}, []
    for c in docker['contexts']:
        info = Engine(home, c['name']).info() if c['answered'] else None
        if info is None:
            unsearched.append(c['name'])
        else:
            found[c['name']] = {**c, **info}
    if context and context not in found:
        return row('WAITING_OWNER', 'Docker context %s does not answer: start Docker, then run setup again' % context)
    if not found:
        asked = [n for n in known if n != detect.HOST_ENGINE and detect.local_endpoint(known[n])]
        reason = 'no Docker engine answers: start Docker, then run setup again'
        if asked:
            reason += ' (asked: %s)' % ', '.join(asked)
        remaining = [n for n in known if n not in asked]
        return row('WAITING_OWNER', reason + ('; ' + way_to_search(remaining, known) if remaining else ''))
    firsts = {}
    for name, facts in found.items():
        firsts.setdefault(facts['id'], name)
    if not context and len(firsts) > 1:
        return row('WAITING_OWNER', 'more than one Docker engine answers (%s): choose one with --context' % ', '.join(firsts.values()))
    name = context or next(iter(found))
    chosen, notes = found[name], []
    others = [x for c in found.values() for x in c['candidates']]
    others = '; not recognised as an archive, check them: ' + detect.names(others) if others else ''
    for other in firsts.values():
        if found[other]['matches']:
            text = 'context %s holds archive-like objects: %s' % (other, detect.names(found[other]['matches']))
            if found[other]['id'] == chosen['id'] or not new:
                return row('CONFLICT', text + '; connect that archive with `kit.py project archive`' + (
                    '' if found[other]['id'] == chosen['id'] else ', or create another one with --new-archive') + others)
            notes.append(text)
    if unsearched:
        text = 'Docker contexts that were not searched for an archive: ' + ', '.join(unsearched)
        if not new:
            return row('CONFLICT', text + '; %s; or create a new archive anyway with --new-archive' % way_to_search(unsearched, known))
        notes.append(text)
    engine = Engine(home, name)
    try:
        arch = engine_requirements(engine, chosen, notes, ('Compose', 'buildx'))
    except Blocked as exc:
        return row('WAITING_OWNER', str(exc))
    problem = port_problem(port)
    if problem:
        return row('CONFLICT', problem)
    try:
        nothing_here(engine)
    except Blocked as exc:
        return row('CONFLICT', str(exc))
    return row('MISSING', 'no archive was found; a new, empty one can be created in Docker context %s on port %d' % (name, port) + others, 'create',
               {'context': name, 'endpoint': chosen['endpoint'], 'engine_id': chosen['id'], 'arch': arch, 'port': port}, notes)


def engine_requirements(engine, chosen, notes, plugins):
    name = engine.context
    for label in plugins:
        if not engine.rows(*detect.DOCKER_ASKS[label]):
            raise Blocked('Docker context %s has no %s: install it, then run setup again' % (name, label))
    arch = MACHINES.get(chosen['machine'])
    if arch is None:
        raise Blocked('Docker context %s runs on %s; an archive needs arm64 or amd64' % (name, chosen['machine']))
    major = int((re.match(r'\d+', chosen['version']) or ['0'])[0])
    if major < 25:  # the short health checks of the start period need it
        raise Blocked('Docker Engine %s is older than 25: update it, then run setup again' % chosen['version'])
    if major < 28:
        text = ('Docker Engine %s runs directly on Linux and is older than 28: a port published on 127.0.0.1 can be reached from the '
                'local network; update it' % chosen['version'])
        if sys.platform.startswith('linux') and 'Docker Desktop' not in chosen['system']:
            raise Blocked(text)
        notes.append('Docker Engine %s is older than 28; it runs in a virtual machine here, so the archive can be created' % chosen['version'])
    return arch
