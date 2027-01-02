"""A fake `docker` command for tests: engines, images, containers, networks and volumes live in <folder>/state.json.

It knows only the calls of tools/archive_init.py; any other call exits 97 and is written to <folder>/unknown. Every call is
recorded with its arguments, environment and standard input. `compose up` starts a real local HTTP server that answers
/health from what the volumes hold; when the state names a factory binary, a real server without databases answers every
other request. Nothing here contacts Docker.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import socket
import sys
import time
# Slow imports are made where they are needed: a test run starts this file thousands of times.

LABEL, PROJECT, SERVICE = 'ai-factory.archive', 'com.docker.compose.project', 'com.docker.compose.service'


def load(folder):
    return json.loads((folder / 'state.json').read_text())


def save(folder, state):
    fresh = folder / ('state.%d' % os.getpid())
    fresh.write_text(json.dumps(state)); os.replace(fresh, folder / 'state.json')


def listening(port):
    with socket.socket() as s:
        return s.connect_ex(('127.0.0.1', port)) == 0


def wait(port, wanted):
    for _ in range(3000):
        if listening(port) == wanted:
            return
        time.sleep(.01)
    raise SystemExit('fake docker: port %d did not change' % port)


def kill(container):
    if container.get('pid'):
        os.killpg(container.pop('pid'), signal.SIGKILL)
        wait(container['port'], False)


# --- the archive server ---

def real_server(folder, engine, binary):
    """Start the factory server with the operator secret of the volume; returns its address."""
    import subprocess
    prefix, state, token = os.environ['FAKE_PREFIX'], folder / 'server-state', folder / 'server-token'
    if not token.exists():
        token.touch(0o600)
        token.write_text(load(folder)['engines'][engine]['volumes'][prefix + '-server-config']['files']['operator.json']['text'])
        subprocess.run([binary, '-init', '-state', str(state), '-operator-token', str(token)], check=True)
    p = subprocess.Popen([binary, '-state', str(state), '-listen', '127.0.0.1:0', '-operator-token', str(token)], stdout=subprocess.PIPE, text=True)
    return next(line.split()[1] for line in p.stdout if line.startswith('LISTEN '))


def serve(folder, engine, port):
    import http.client
    import http.server
    binary = load(folder).get('server')
    address = real_server(folder, engine, binary) if binary else None

    class Health(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.forward()

        def forward(self):
            c = http.client.HTTPConnection(address, timeout=30)
            c.request(self.command, self.path, self.rfile.read(int(self.headers.get('Content-Length') or 0)), dict(self.headers))
            r = c.getresponse(); raw = r.read()
            self.send_response(r.status); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

        def do_GET(self):
            if self.path != '/health' and address:
                return self.forward()
            volumes = load(folder)['engines'][engine]['volumes']
            files = {n: volumes.get('%s-%s' % (prefix, n), {'files': {}})['files'] for n in ('server-config', 'state')}
            config = json.loads(files['server-config'].get('config.json', {'text': '{}'})['text'])
            on = {k: bool(config.get(k + '_enabled')) for k in ('mongo', 'postgres', 'capture')}
            body = {'mode': 'both' if on['mongo'] and on['postgres'] else 'file-only', 'mongo_enabled': on['mongo'], 'mongo_up': on['mongo'],
                    'postgres_enabled': on['postgres'], 'postgres_up': on['postgres'], 'capture_enabled': on['capture'],
                    'registry_blocked': 'control.meta' not in files['state']}
            operator = json.loads(files['server-config'].get('operator.json', {'text': '{}'})['text']).get('secret')
            if on['mongo'] and operator and self.headers.get('X-Operator-Secret') == operator:
                body['ingestion'] = {'blocked': False}
            if (folder / 'health.json').exists():
                body.update(json.loads((folder / 'health.json').read_text()))
            raw = json.dumps({k: v for k, v in body.items() if v is not None}).encode()
            self.send_response(200); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)

        def log_message(self, *args):
            pass
    prefix = os.environ['FAKE_PREFIX']
    http.server.HTTPServer(('127.0.0.1', port), Health).serve_forever()


# --- the command ---

class Unknown(Exception):
    pass


class Failed(Exception):
    pass


def options(args, flags, values):
    """(options, rest) of a command that knows only these."""
    found, args = {}, list(args)
    while args and args[0].startswith('-') and args[0] != '-':
        name = args.pop(0)
        if name in flags:
            found[name] = True
        elif name in values:
            found.setdefault(name, []).append(args.pop(0))
        else:
            raise Unknown(name)
    return found, args


def ident(name):
    return hashlib.sha256(name.encode() + os.urandom(8)).hexdigest()


def named(things, value):
    """The name of a container or network given by its name or id."""
    return next(n for n, t in things.items() if value in (n, t.get('id')))


def labels_of(found):
    return dict(x.split('=', 1) for x in found.get('--label', []))


def mount(e, spec):
    name, _, path = spec.partition(':')
    e['volumes'].setdefault(name, {'labels': {}, 'files': {}})  # `-v NAME:` creates a volume that does not exist
    return [name, path[:-3] if path.endswith(':ro') else path]


def ask(folder, state, e, args, line):
    """Read-only questions; None when it is not one."""
    if args[0] == 'exec':
        c = e['containers'][named(e['containers'], args[1])]
        if args[2] == 'du':
            if c.get('path') == '/factory' or c['labels'].get(SERVICE) == 'factory':
                raise Failed('du is missing')
            return '32 ' + args[-1]
        return c['version']
    if args[:1] == ['info']:
        return '\t'.join(e['info'])
    if args[:1] == ['version']:
        return e['info'][3]
    if args == ['compose', 'version'] or args == ['buildx', 'version']:
        if args[0] in state['no_plugin']:
            raise Failed('docker: %s is not a docker command' % args[0])
        return args[0] + ' v2'
    if args[:3] == ['ps', '-a', '--format']:
        full = lambda n, c: [n, c['image'], c['state'], c['labels'].get(PROJECT, ''), c['labels'].get(SERVICE, ''), c['labels'].get(LABEL, '')]
        row = (lambda n, c: [n, c['state'], c['status']]) if args[3] == '{{.Names}}\t{{.State}}\t{{.Status}}' else (
            full if args[3].startswith('{{.Names}}\t{{.Image}}') else None)
        if row:
            return '\n'.join('\t'.join(row(n, c)) for n, c in e['containers'].items())
    listed = {('ps', '-a', '--no-trunc', '--format'): ('containers', 'Names', 'ID'), ('volume', 'ls', '--format'): ('volumes', 'Name', 'Name'),
              ('network', 'ls', '--no-trunc', '--format'): ('networks', 'Name', 'ID')}.get(tuple(args[:-1]))
    if listed:
        for label in (LABEL, 'ai-factory.restore'):
            if args[-1] == '{{.%s}}\t{{.Label "%s"}}\t{{.Label "%s"}}\t{{.%s}}' % (listed[1], label, PROJECT, listed[2]):
                return '\n'.join('\t'.join([n, x['labels'].get(label, ''), x['labels'].get(PROJECT, ''),
                                           n if listed[2] == 'Name' else x['id']]) for n, x in e[listed[0]].items())
    if args[:3] == ['volume', 'ls', '--format']:
        things = e['volumes']
        if args[3].startswith('{{.Name}}\t{{.Label "com.docker.compose.project"}}'):
            return '\n'.join('%s\t\t%s' % (n, v['labels'].get(LABEL, '')) for n, v in things.items())
    if args[:3] == ['image', 'inspect', '--format']:
        image = e['images'].get(args[4])
        if not image:
            raise Failed('Error: No such image: ' + args[4])
        return '%s\t%s\t%s' % (image['arch'], image['id'], json.dumps(image['labels'] or None))
    if args == ['system', 'df', '-v']:
        return state.get('df', '\n'.join('%s 1 1.2MB' % n for n in e['volumes']))
    if args[:3] == ['container', 'inspect', '--format']:
        name = named(e['containers'], args[4])
        if state.get('vanish') == name:
            del e['containers'][name]
            save(folder, state)
            raise Failed('container removed')
        c = e['containers'][name]
        if args[3] in ('{{json .}}', '[{{json .Id}},{{json .State}},{{json .Mounts}}]'):
            mounts = [dict(Type='bind' if v.startswith('/') else 'volume', Source=v, Destination=d, RW=d not in c.get('ro', []),
                           Name='' if v.startswith('/') else v) for v, d in c['mounts']]
            if name.endswith('-factory') and args[3] == '{{json .}}':
                mounts.append(dict(Type='tmpfs', Destination='/tmp', RW=True))
            details = dict(Status=c['state'], StartedAt=c.get('started', 'old'),
                           FinishedAt=c.get('finished', 'never'), Health=c.get('health'))
            if args[3] != '{{json .}}':
                return json.dumps([c['id'], details, mounts])
            return json.dumps(dict(Id=c['id'], Image=c.get('image_id'), Path=c.get('path'), Args=c.get('args', []), Mounts=mounts,
                                   Config=dict(Env=c.get('env', [])), NetworkSettings=dict(Ports=c.get('ports', {})),
                                   HostConfig=dict(RestartPolicy=dict(Name=c.get('restart_policy', 'no'))),
                                   State=details))
        if args[3] == '{{.State.Status}}':
            return 'exited' if state.get('false_answer') and name.endswith('-factory') else c['state']
        status = c['state']
        if '.State.Health' in args[3] and '(unhealthy)' in c.get('status', ''):
            status += ':unhealthy'
        return '%s\t%s\t%s\t%s\t%s' % (status, c.get('started', 'old'), c.get('exit', 0),
                                         json.dumps(c.get('oom', False)), json.dumps([{'Name': v} for v, _ in c['mounts']]))
    return None


def act(folder, state, name, args, data):
    """One changing command. Returns bytes for standard output."""
    if args[:2] == ['cp', '-a']:
        args = ['cp', *args[2:]]
    if args[0] == 'cp':
        import tarfile
    e = state['engines'][name]
    verb = args[0]
    if verb == 'pull':
        found, (ref,) = options(args[1:], (), ('--platform',))
        e['images'][ref] = {'arch': state['pull_arch'] or found['--platform'][0].split('/')[1], 'id': 'sha256:' + ref[-64:], 'labels': {}}
    elif args[:2] == ['buildx', 'build']:
        found, (context,) = options(args[2:], ('--load',), ('--platform', '-f', '--label', '-t'))
        own = os.environ.get('BUILDX_CONFIG')
        if not own or not Path(own).is_dir():
            raise Failed('ERROR: the current builder of the user is used')
        assert found['--load'] and Path(found['-f'][0]).is_file() and Path(context).is_dir()
        tag = found['-t'][0]
        e['images'][tag] = {'arch': found['--platform'][0].split('/')[1], 'labels': labels_of(found),
                            'id': 'sha256:' + hashlib.sha256(tag.encode()).hexdigest()}
    elif verb == 'save':
        if len(args) > 2:
            return b'IMAGES' + json.dumps({tag: e['images'][tag] for tag in args[1:]}).encode()
        return b'IMAGE' + json.dumps([args[1], e['images'][args[1]]]).encode()
    elif verb == 'load' and data.startswith(b'IMAGES'):
        e['images'].update(json.loads(data[6:]))
    elif verb == 'load' and len(args) == 1:
        tag, image = json.loads(data[len(b'IMAGE'):])
        e['images'][tag] = image
    elif args[:2] == ['volume', 'create']:
        found, (volume,) = options(args[2:], (), ('--label',))
        e['volumes'].setdefault(volume, {'labels': labels_of(found), 'files': {}})  # succeeds for one that exists
        return volume.encode()
    elif args[:2] in (['volume', 'rm'], ['network', 'rm']):
        name = named(e[args[0] + 's'], args[2])
        users = [n for n, c in e['containers'].items() if name in [m[0] for m in c['mounts']] + c['networks']]
        if users:
            raise Failed('Error response from daemon: %s is in use' % args[2])
        del e[args[0] + 's'][name]
    elif verb == 'stop':
        assert args[1:3] == ['--time', '180']
        key = named(e['containers'], args[3])
        c = e['containers'][key]
        kill(c)
        c['finished'] = '2026-01-01T00:00:00.%09dZ' % (time.time_ns() % 1000000000)
        code = 1 if key.endswith('-factory') else state.get('db_exit', 0)
        c.update(state='exited', status='Exited', exit=state.get('exit', code), oom=state.get('oom', False))
    elif verb == 'start':
        for ident_value in args[1:]:
            c = e['containers'][named(e['containers'], ident_value)]
            c.update(state='running', started=ident('t'))
            if state.get('starting'):
                c['health'] = {'Status': 'starting'}
            if c.get('port') and not state['deaf']:
                import subprocess
                proc = subprocess.Popen([sys.executable, '-ISB', __file__, '--serve', str(folder), name, str(c['port'])],
                                        start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, env={'FAKE_PREFIX': c['labels'][PROJECT]})
                c['pid'] = proc.pid
                save(folder, state)
                wait(c['port'], True)
    elif verb == 'rm' and len(args) == 2:
        key = named(e['containers'], args[1])
        assert e['containers'][key]['state'] in ('created', 'exited', 'dead')
        del e['containers'][key]
    elif args[:2] == ['rm', '-f']:
        kill(e['containers'].pop(named(e['containers'], args[2])))
    elif verb == 'create':
        found, (image,) = options(args[1:], (), ('--name', '--label', '--network', '--pull', '-v'))
        if found['--name'][0] in e['containers'] or image not in e['images']:
            raise Failed('Error response from daemon: conflict or no such image')
        e['containers'][found['--name'][0]] = {'id': ident('c'), 'image': image, 'state': 'created', 'status': 'Created', 'labels': labels_of(found),
                                               'networks': [], 'mounts': [mount(e, v) for v in found['-v']]}
    elif verb == 'cp' and args[1] == '-':
        container, _, path = args[2].partition(':')
        volume = {p: v for v, p in e['containers'][container]['mounts']}[path]
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for m in tar.getmembers():
                item = {'owner': [m.uid, m.gid], 'mode': m.mode}
                if m.isdir():
                    e['volumes'][volume]['root'] = item
                    continue
                raw = tar.extractfile(m).read()
                try:
                    item['text'] = raw.decode()
                except UnicodeDecodeError:
                    item['hex'] = raw.hex()
                e['volumes'][volume]['files'][m.name] = item
    elif verb == 'cp' and args[2] == '-':
        container, _, path = args[1].partition(':')
        place, _, file = path.rpartition('/')
        c = e['containers'][named(e['containers'], container)]
        mounts = {p: v for v, p in c['mounts']}
        if path in mounts:
            volume, file = mounts[path], Path(path).name
        else:
            base = max((m for m in mounts if place == m or place.startswith(m + '/')), key=len)
            volume = mounts[base]
            file = path[len(base):].lstrip('/')
        if file == '.':
            out = io.BytesIO()
            with tarfile.open(fileobj=out, mode='w') as tar:
                root = tarfile.TarInfo('.')
                root.type = tarfile.DIRTYPE
                root.uid, root.gid, root.mode = 999, 999, 0o700
                tar.addfile(root)
                for key, item in e['volumes'][volume]['files'].items():
                    if key == state.get('omit_marker'):
                        continue
                    raw = bytes.fromhex(item['hex']) if 'hex' in item else item['text'].encode()
                    raw *= item.get('copies', 1)
                    entry = tarfile.TarInfo(key)
                    entry.size, entry.mode = len(raw), item.get('mode', 0o600)
                    entry.uid, entry.gid = item.get('owner', [0, 0])
                    tar.addfile(entry, io.BytesIO(raw))
                if state.get('cut_tar'):
                    return out.getvalue()  # All entries, before close writes the end blocks.
            return out.getvalue()
        if file not in e['volumes'][volume]['files']:
            raise Failed('Error response from daemon: Could not find the file %s in container %s' % (path, container))
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode='w') as tar:
            raw = e['volumes'][volume]['files'][file]['text'].encode()
            entry = tarfile.TarInfo(file); entry.size = len(raw)
            tar.addfile(entry, io.BytesIO(raw))
        return out.getvalue()
    elif verb == 'run':
        found, rest = options(args[1:], ('--rm', '--read-only'), ('--name', '--label', '--network', '--pull', '--cap-drop', '--security-opt', '-v'))
        assert rest[1:] == ['-state', '/state', '-config', '/config/config.json', '-init'], rest
        volumes = {p: v for v, p in (mount(e, v) for v in found['-v'])}
        files = e['volumes'][volumes['/state']]['files']
        if 'control.meta' in files or 'config.json' not in e['volumes'][volumes['/config']]['files']:
            raise Failed('factory: control: already initialized')
        files['control.meta'] = {'text': '{"initialized":true,"high_water":0}'}
        files['budget.bin'] = {'text': ''}
    elif verb == 'compose':
        found, rest = options(args[1:], (), ('-p', '-f'))
        if rest == ['up', '-d', '--no-deps', '--pull', 'never', 'factory']:
            model = json.loads(Path(found['-f'][0]).read_text())
            model['services'] = {'factory': model['services']['factory']}
            up(folder, state, name, found['-p'][0], model, False)
            return b''
        if rest not in (['up', '-d', '--pull', 'never'], ['up', '-d', '--pull', 'never', '--no-recreate']):
            raise Unknown(rest)
        up(folder, state, name, found['-p'][0], json.loads(Path(found['-f'][0]).read_text()), '--no-recreate' in rest)
    else:
        raise Unknown(args)
    return b''


def up(folder, state, name, project, model, preserve):
    import subprocess
    e = state['engines'][name]
    e['containers'].update(state.pop('at_up', {}))
    for v in model['volumes'].values():
        if v['name'] not in e['volumes']:
            if v.get('external'):
                raise Failed('external volume "%s" not found' % v['name'])
            e['volumes'][v['name']] = {'labels': {}, 'files': {}}
    for n in model['networks'].values():
        e['networks'].setdefault(n['name'], {'id': ident('n'), 'labels': {**n['labels'], PROJECT: project}})
    sick = False
    for service, s in sorted(model['services'].items(), key=lambda item: item[0] == 'factory'):
        if s['image'] not in e['images']:
            raise Failed('No such image: ' + s['image'])
        # Compose finds a container by project and service, whatever its name is, and replaces one that differs.
        old = next((n for n, c in e['containers'].items() if (c['labels'].get(PROJECT), c['labels'].get(SERVICE)) == (project, service)), None)
        if old and preserve:
            c = e['containers'][old]
            if c['state'] == 'running':
                if service in state['sick']:
                    c['state'], c['status'] = state['sick'][service]
                    sick = True
                elif service != 'factory' and 'unhealthy' in c['status']:
                    sick = True
                continue
            c.update(state='running', status='Up 1 second')
        elif old == s['container_name'] and e['containers'][old]['labels'].get(LABEL) == s['labels'][LABEL] \
                and e['containers'][old]['state'] == 'running' and service not in state['sick']:
            continue
        else:
            if old:
                kill(e['containers'].pop(old))
            if s['container_name'] in e['containers']:
                raise Failed('Conflict. The container name "/%s" is already in use' % s['container_name'])
            c = e['containers'][s['container_name']] = {
                'id': ident('c'), 'image': s['image'], 'labels': {**s['labels'], PROJECT: project, SERVICE: service},
                'networks': [model['networks'][n]['name'] for n in s['networks']],
                'mounts': [mount(e, model['volumes'][v.split(':')[0]]['name'] + ':' + v.split(':', 1)[1]) for v in s['volumes']],
                'state': 'running', 'status': 'Up 1 second (healthy)' if service != 'factory' else 'Up 1 second'}
        if service == 'factory':
            c.update(image_id=e['images'][s['image']]['id'], args=s['command'],
                     ro=[v.split(':')[1] for v in s['volumes'] if v.endswith(':ro')])
        if service in ('postgres', 'mongo'):
            marker = 'PG_VERSION' if service == 'postgres' else 'WiredTiger'
            e['volumes'][c['mounts'][0][0]]['files'].setdefault(marker, {'text': 'version'})
        if service in state['sick']:
            c['state'], c['status'] = state['sick'][service]
            sick = True
        elif service == 'factory' and sick:
            c['state'], c['status'] = 'created', 'Created'
        elif service == 'factory' and not state['deaf']:
            port = int(s['ports'][0].split(':')[1])
            if listening(port):
                c['state'], c['status'] = 'created', 'Created'
                save(folder, state)
                raise Failed('Bind for 127.0.0.1:%d failed: port is already allocated' % port)
            save(folder, state)
            p = subprocess.Popen([sys.executable, '-ISB', __file__, '--serve', str(folder), name, str(port)], start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={'FAKE_PREFIX': project})
            c.update(pid=p.pid, port=port)
            save(folder, state)
            wait(port, True)
    save(folder, state)
    if sick:
        raise Failed('dependency failed to start: container is unhealthy')


def main(folder, args):
    data = sys.stdin.buffer.read()
    with open(folder / 'calls', 'a') as f:
        f.write(json.dumps({'argv': args, 'env': dict(os.environ), 'stdin': len(data)}) + '\n')
    line, state = ' '.join(args), load(folder)
    context = 'default'
    if args[0] == '--context':
        context, args = args[1], args[2:]
    try:
        if args[:2] == ['context', 'ls']:
            print('\n'.join('%s\t%s' % (n, c[0]) for n, c in state['contexts'].items()))
            return 0
        engine = state['contexts'][context][1]
        if engine is None:
            raise Failed('Cannot connect to the Docker daemon')
        if state.get('ran') and state['ran'][0] in line:
            state['engines'][engine]['containers'][state['ran'][1]]['started'] = 'during-copy'
            save(folder, state)
        if state.get('interrupt') and state['interrupt'][0] in line:
            os.kill(os.getppid(), state['interrupt'][1])
        if state.get('interrupt_group') and args[0] == 'stop':
            os.killpg(os.getppid(), signal.SIGINT)
        fail = next((f for f in state['fail'] if f in line), None)
        out = ask(folder, state, state['engines'][engine], args, line)
        if fail:
            raise Failed('made to fail')
        if out is None:
            out = act(folder, state, engine, args, data)
            if state.get('interrupt_group') and args[0] == 'stop':
                state['stop_finished'] = True
            save(folder, state)
            if state.get('kill_after') and state['kill_after'] in line:
                os.kill(os.getppid(), signal.SIGKILL)
        else:
            out = out.encode() + b'\n' if out else b''
    except Failed as exc:
        print(exc, file=sys.stderr)
        return 1
    except Exception as exc:
        with open(folder / 'unknown', 'a') as f:
            f.write('%s: %r\n' % (line, exc))
        print('unknown call', file=sys.stderr)
        return 97
    sys.stdout.buffer.write(out)
    return 0


if __name__ == '__main__':
    if sys.argv[1] == '--serve':
        serve(Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]))
    else:
        sys.exit(main(Path(sys.argv[1]), sys.argv[2:]))
