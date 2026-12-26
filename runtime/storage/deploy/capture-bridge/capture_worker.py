#!/usr/bin/env python3
"""The one supervised capture worker of a kit: sends queued turns when no new turn comes.

`capture_worker.py --kit <kit>` runs until SIGTERM. Every 30 seconds it reads the generated mappings again and attempts at
most one due item per row, through the existing bridge and catcher with the bridge's worker time limits:
- the Claude Code mapping, only while archive.json records worker kind `none` (with `launchd` each project has its own worker);
- the Codex mapping (codex-capture.json).
A mapping that is missing, half-written or invalid stops only its own rows until it can be read again. One row's failure, or
a row whose project folder or credential file is gone or became a symbolic link, never stops the others. Output: the bounded
status lines of the bridge and the catcher on stderr, no text and no secret; what stays the same is said once.

Sign of life: at the start of each cycle and before each row it touches the empty file `capture.worker` in the kit's state
folder. The setup table reads its time.

It exits with 0 when one of its own source files changed (a kit update): the supervisor starts the new code. Nothing here
registers it; `kit.py project worker` does.

No lock: two workers (for example one that the owner supervises by hand) are safe. `Queue.claim` leases an item for 60
seconds, longer than the 45 seconds a POST may take, and the archive accepts the same item twice without a second record.
The supervisor itself runs one process per unit name or label.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import signal
import sys
import time
from types import SimpleNamespace
import uuid

HERE = Path(__file__).resolve().parent
SOURCES = tuple(HERE / name for name in ('capture_worker.py', 'capture_bridge.py', 'capture_queue.py', 'claude_capture_dispatcher.py')) + (
    HERE.parent / 'codex-capture' / 'codex_capture_catcher.py',)


def sources():
    """What is on disk now; None for a file that is absent or cannot be read."""
    found = []
    for path in SOURCES:
        try:
            found.append(hashlib.sha256(path.read_bytes()).hexdigest())
        except OSError:
            found.append(None)
    return found


STARTED_WITH = sources()  # before the imports: a file replaced in between counts as a change
sys.path[:0] = [str(HERE), str(HERE.parent / 'codex-capture')]
import capture_bridge as bridge
import claude_capture_dispatcher as dispatcher
from capture_queue import DeadlineExpired, deadline

INTERVAL = 30
STATE = '.ai-factory-state'
SIGN = 'capture'  # the bridge's heartbeat functions add `.worker`; tools/project_archive.py reads the same name
LIMITS = (bridge.WORKER_SOCKET_TIMEOUT, bridge.WORKER_POST_DEADLINE)
# For one row: the POST, and before and after it a queue that another process holds. An item is claimed right before its
# POST and finished right after it, so this limit must leave room for both, or the item would stay leased without a reason.
ROW_DEADLINE = bridge.WORKER_POST_DEADLINE + 25


def whole(rows, *unique):
    """The checks over all rows of a mapping, without touching their paths. A row that is skipped later still counts here, so
    no other row can take its place."""
    if not isinstance(rows, list):
        raise ValueError('mapping has no projects')
    for row in rows:
        if (not isinstance(row, dict) or not {'root', 'project', 'source_instance', 'credential_file'} <= set(row)
                or not all(isinstance(v, str) and v.strip() for v in row.values())):
            raise ValueError('invalid mapping row')
    if any(len({row[key] for row in rows}) != len(rows) for key in unique):
        raise ValueError('ambiguous mapping')
    return rows


def unusable(row):
    """Why the project folder or the credential file of this row cannot be used now, or None."""
    for key, kind in (('root', Path.is_dir), ('credential_file', Path.is_file)):
        try:
            good = kind(dispatcher.canonical(row[key]))
        except (OSError, ValueError, RuntimeError):  # Python 3.9 reports a loop of links as RuntimeError
            good = False
        if not good:
            return 'skipped: its %s is missing, moved, closed or behind a symbolic link' % key
    return None


class Worker:
    def __init__(self, kit):
        self.state = Path(kit) / STATE
        self.stopping = False
        self.said = {}  # part -> its last problem: said once, not every 30 seconds
        self.idle = {}  # source -> what its last status said beside an attempt

    def stop(self, *_):
        """SIGTERM: the item under way is finished first."""
        self.stopping = True

    def say(self, part, problem):
        if self.said.get(part) != problem and problem is not None:
            bridge.emit_status({'delivered': False, 'part': part, 'error': problem}, '', prefix='af-capture-worker ')
        self.said[part] = problem

    def alive(self):
        try:
            bridge.touch_heartbeat(SimpleNamespace(path=self.state / SIGN))
        except (OSError, ValueError) as exc:
            return self.say('sign of life', 'cannot be written: ' + type(exc).__name__)
        self.say('sign of life', None)

    def report(self, source, status, emit):
        """An attempt is always a line; an error without one, or blocked items, only when that differs from the last time."""
        queue, attempted = status.get('queue', {}), status.get('attempted')
        error = None if attempted else status.get('error')
        idle = (error, queue.get('blocked'), queue.get('pending')) if error or queue.get('blocked') else None
        if attempted or idle not in (None, self.idle.get(source)):
            emit(status, '')  # never the status file that proves the Codex hooks
        self.idle[source] = idle

    def read(self, part, load):
        """What `load` returns, or [] with the problem said: a mapping never ends the worker."""
        try:
            with deadline(10):
                rows = load()
        except (Exception, DeadlineExpired) as exc:
            self.say(part, 'cannot be used: ' + type(exc).__name__)  # a message may hold a path
            return []
        self.say(part, None)
        return rows

    def private(self, name):
        """A private JSON file of the kit's state folder, or None when it is absent."""
        path = self.state / name
        return dispatcher.strict_json(dispatcher.private_file(path, read=True)) if os.path.lexists(path) else None

    def claude_rows(self):
        config, registration = self.private('archive.json'), self.private('capture-registration.json')
        if config is None or registration is None or config['worker']['kind'] != 'none':
            return []
        path = dispatcher.canonical(registration['spec']['mapping_path'])
        dispatcher.private_dir(path.parent)
        doc = dispatcher.strict_json(dispatcher.private_file(path, read=True))
        rows = whole(doc['projects'], 'root', 'project', 'source_instance', 'status_file')
        dispatcher.validate_mapping({**doc, 'projects': []})
        if len(rows) > 128 or any(set(row) != dispatcher.ROW_KEYS or str(uuid.UUID(row['project'])) != row['project']
                                  or not re.fullmatch(r'[A-Za-z0-9_.-]{1,160}', row['source_instance']) for row in rows):
            raise ValueError('invalid enrollment')
        return rows

    def codex_rows(self):
        mapping = self.private('codex-capture.json')
        if mapping is None or mapping['projects'] == []:  # off, or only its hooks could not be removed yet
            return []
        return whole(mapping['projects'], 'root')

    def send_claude(self, row, endpoint):
        dispatcher.validate_mapping({'schema': 1, 'projects': [row]}, check_roots=False)
        os.environ.update(AF_CAPTURE_ENDPOINT=endpoint, AF_CAPTURE_PROJECT=row['project'], AF_CAPTURE_SOURCE=row['source_instance'],
                          AF_CAPTURE_AGENT_CREDENTIAL_FILE=row['credential_file'], AF_CAPTURE_QUEUE_DIR=row['queue_dir'])
        bridge.run('flush', report=lambda status: self.report(row['source_instance'], status, bridge.emit_status))

    def send_codex(self, row, endpoint):
        import codex_capture_catcher as catcher
        [row] = catcher.mapping_rows({'projects': [row]})
        status = catcher.deliver(row, {'AF_CODEX_ENDPOINT': endpoint}, mode='flush', limits=LIMITS)
        self.report(row['source_instance'], {'source': row['source_instance'], **status}, catcher.emit_status)

    def cycle(self):
        self.alive()
        rows = [(self.send_claude, row) for row in self.read('claude mapping', self.claude_rows)]
        rows += [(self.send_codex, row) for row in self.read('codex mapping', self.codex_rows)]
        if not rows:
            return
        try:
            endpoint = bridge.archive_endpoint()
        except bridge.ArchiveConfigError as exc:
            return self.say('archive', str(exc))
        self.say('archive', None)
        for send, row in rows:
            if self.stopping:
                return
            self.alive()  # a slow archive may take the whole limit of every row
            try:
                with deadline(ROW_DEADLINE):
                    problem = unusable(row)
                    if problem is None:
                        send(row, endpoint)
            except (Exception, DeadlineExpired) as exc:
                problem = 'row failed: ' + type(exc).__name__
            self.say('row ' + row['source_instance'], problem)

    def run(self):
        while not self.stopping:
            if sources() != STARTED_WITH:
                return 'source files changed'
            self.cycle()
            end = time.monotonic() + INTERVAL
            while not self.stopping and time.monotonic() < end:
                time.sleep(1)  # short: a signal handler does not end a sleep
        return 'stopped'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--kit', required=True, help='root of the kit that holds this file')
    args = parser.parse_args(argv)
    os.umask(0o077)
    if bridge.archive_config_path() != os.path.join(os.path.realpath(args.kit), STATE, 'archive.json'):
        parser.error('--kit is not the kit that holds this file')  # the bridge and the catcher read the endpoint of their own kit
    for name in [n for n in os.environ if n.startswith('AF_')]:  # nothing inherited decides where a turn goes
        del os.environ[name]
    bridge.POST_SOCKET_TIMEOUT, bridge.POST_DEADLINE = LIMITS
    bridge.IN_WORKER = True  # refreshes the heartbeat, so the Claude hook only enqueues
    worker = Worker(os.path.realpath(args.kit))
    signal.signal(signal.SIGTERM, worker.stop)
    bridge.emit_status({'worker': worker.run()}, '', prefix='af-capture-worker ')
    return 0


if __name__ == '__main__':
    sys.exit(main())
