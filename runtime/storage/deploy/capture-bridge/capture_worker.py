#!/usr/bin/env python3
"""The one supervised capture worker of a kit: sends queued turns when no new turn comes.

`capture_worker.py --kit <kit>` runs until SIGTERM. Every 30 seconds it reads the generated mappings again and attempts at
most one due item per row, through the existing bridge and catcher with the bridge's worker time limits:
- the Claude Code mapping, only while archive.json records worker kind `none` (with `launchd` each project has its own worker);
- the Codex mapping (codex-capture.json).
A mapping that is missing, half-written or invalid stops only its own rows until it can be read again, and one row's failure
never stops the others. Output: the bounded status lines of the bridge and the catcher on stderr, no text and no secret.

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
import signal
import sys
import time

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
LIMITS = (bridge.WORKER_SOCKET_TIMEOUT, bridge.WORKER_POST_DEADLINE)
# For one row: the POST, and before and after it a queue that another process holds. An item is claimed right before its
# POST and finished right after it, so this limit must leave room for both, or the item would stay leased without a reason.
ROW_DEADLINE = bridge.WORKER_POST_DEADLINE + 25


class Worker:
    def __init__(self, kit):
        self.state = Path(kit) / STATE
        self.stopping = False
        self.said = {}  # part -> its last problem: said once, not every 30 seconds

    def stop(self, *_):
        """SIGTERM: the item under way is finished first."""
        self.stopping = True

    def say(self, part, problem):
        if self.said.get(part) != problem and problem is not None:
            bridge.emit_status({'delivered': False, 'part': part, 'error': problem}, '', prefix='af-capture-worker ')
        self.said[part] = problem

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
        return dispatcher.load_mapping(registration['spec']['mapping_path'])

    def codex_rows(self):
        mapping = self.private('codex-capture.json')
        if mapping is None or mapping['projects'] == []:  # off, or only its hooks could not be removed yet
            return []
        import codex_capture_catcher
        return codex_capture_catcher.mapping_rows(mapping)

    def send_claude(self, row, endpoint):
        os.environ.update(AF_CAPTURE_ENDPOINT=endpoint, AF_CAPTURE_PROJECT=row['project'], AF_CAPTURE_SOURCE=row['source_instance'],
                          AF_CAPTURE_AGENT_CREDENTIAL_FILE=row['credential_file'], AF_CAPTURE_QUEUE_DIR=row['queue_dir'])
        bridge.run('flush', quiet_idle=True)

    def send_codex(self, row, endpoint):
        import codex_capture_catcher as catcher
        status = catcher.deliver(row, {'AF_CODEX_ENDPOINT': endpoint}, mode='flush', limits=LIMITS)
        if status.get('attempted') or status.get('error') or status.get('queue', {}).get('blocked'):
            catcher.emit_status({'source': row['source_instance'], **status}, '')  # never the status file that proves the hooks

    def cycle(self):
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
            try:
                with deadline(ROW_DEADLINE):
                    send(row, endpoint)
            except (Exception, DeadlineExpired) as exc:
                bridge.emit_status({'delivered': False, 'source': row['source_instance'], 'error': 'row failed: ' + type(exc).__name__},
                                   '', prefix='af-capture-worker ')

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
