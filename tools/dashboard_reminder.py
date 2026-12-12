#!/usr/bin/env python3
"""Stop hook (Claude Code and Codex): prompt for dashboard publishing and ADR codification.

Registered only by `kit.py project dashboard --apply` (tools/projects.py), never by `project install`:
    python3 -I -B <kit>/tools/dashboard_reminder.py --kit <kit> --host claude|codex
It reads the Stop event JSON on stdin and acts only for projects on this kit's dashboard. Publishing is due
when HEAD differs from the last published revision. Codification is due for each new HEAD with no second
parent. Each reason has its own reminded record per project. The hook prints one Stop response,
`{"decision": "block", "reason": ...}`, carrying all due reasons. Both hosts continue the turn with that prompt.
Errors fail open. It reads files and runs `git rev-parse` only.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
sys.dont_write_bytecode = True

STATE = '.ai-factory-state'
CONFIG = 'dashboard.json'
REMINDED = 'dashboard-reminded.json'
CODIFY_REMINDED = 'codify-reminded.json'
MAX_INPUT = 1024 * 1024
MAX_FILE = 1024 * 1024


def git_rev_parse(cwd, *args):
    env = {'PATH': '/usr/bin:/bin', 'HOME': '/', 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0', 'GIT_OPTIONAL_LOCKS': '0'}
    return subprocess.run(['/usr/bin/git', '-C', cwd, 'rev-parse', *args], env=env,
                          capture_output=True, text=True, timeout=5)


def git_root_and_head(cwd):
    r = git_rev_parse(cwd, '--show-toplevel', 'HEAD')
    lines = r.stdout.splitlines() if r.returncode == 0 else []
    if len(lines) != 2 or len(lines[1]) != 40: return None, None
    return lines[0], lines[1]


def read_json(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_FILE: return None
    return json.loads(path.read_bytes())


def write_private(path, doc):
    fd, tmp = tempfile.mkstemp(prefix='.reminded-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(doc, f, sort_keys=True); f.flush(); os.fchmod(f.fileno(), 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def record_reminder(path, ident, head):
    seen = read_json(path)
    if not isinstance(seen, dict) or not isinstance(seen.get('heads'), dict):
        seen = {'schema': 1, 'heads': {}}
    if seen['heads'].get(ident) == head:
        return False
    seen['heads'][ident] = head
    write_private(path, seen)
    return True


def publish_reason(state, feed, ident, head):
    record = read_json(feed / (ident + '.json'))
    published = record.get('revision') if isinstance(record, dict) and isinstance(record.get('revision'), str) else None
    if published == head or not record_reminder(state / REMINDED, ident, head):
        return None
    where = f'is at {published[:12]}' if published else 'was never published'
    return (f'AI Factory dashboard: project `{ident}` is at commit {head[:12]}, but its last published status {where}. '
            'If a stage of the primary task was recorded in the task record since that publish, publish the status now '
            "with the `kit.py project status` command from this project's managed block (AGENTS.local.md; see "
            "docs/dashboard-status.md in the kit). Otherwise, state in one line why no publish is needed. "
            'This reminder is shown once per commit.')


def codify_reason(state, root, ident, head):
    # Resolve the second parent against the observed HEAD, even if HEAD changes during this Stop.
    second_parent = git_rev_parse(root, '--is-shallow-repository', '--verify', '-q', f'{head}^2')
    if second_parent.returncode != 1:
        return None
    shallow = second_parent.stdout.strip()
    if shallow == 'true':
        # At a shallow boundary Git can hide both parents of a merge.
        if git_rev_parse(root, '--verify', '-q', f'{head}^1').returncode != 0:
            return None
    elif shallow != 'false':
        return None
    if not record_reminder(state / CODIFY_REMINDED, ident, head):
        return None
    return (f'AI Factory codify: did codify run for commit {head[:12]}? Answer in the task record with '
            '`ADR draft <path>` or `no ADR candidates: <reason>`. For an integration commit with no candidates, '
            'use `no ADR candidates: integration commit`.')


def decide(kit, event):
    """The Stop response for this event, or None for silence."""
    if not isinstance(event, dict) or event.get('stop_hook_active', False) is not False:
        return None  # a continued Stop (or an unknown flag value) never gets a second prompt
    cwd = event.get('cwd')
    if not isinstance(cwd, str) or not os.path.isabs(cwd) or not os.path.isdir(cwd): return None
    state = Path(kit) / STATE
    cfg = read_json(state / CONFIG)
    if not isinstance(cfg, dict) or not isinstance(cfg.get('projects'), str) or not isinstance(cfg.get('feed'), str):
        return None  # no dashboard on this host
    rows = read_json(cfg['projects'])
    if not isinstance(rows, list): return None
    # Observe HEAD and update both records under the same lock so a delayed Stop cannot restore an older revision.
    reasons = []
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        root, head = git_root_and_head(cwd)
        if root is None: return None
        ident = next((r['id'] for r in rows if isinstance(r, dict) and r.get('root') == root and isinstance(r.get('id'), str)), None)
        if ident is None or '/' in ident or ident.startswith('.'): return None  # not a dashboard project
        for channel, source in ((publish_reason, Path(cfg['feed'])), (codify_reason, root)):
            try:
                prompt = channel(state, source, ident, head)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                continue  # a failure in one channel leaves the other eligible
            if prompt:
                reasons.append(prompt)
    finally:
        os.close(fd)
    if reasons:
        return {'decision': 'block', 'reason': '\n\n'.join(reasons)}
    return None


def main(argv=None):
    try:
        ap = argparse.ArgumentParser(description=__doc__)
        ap.add_argument('--kit', required=True); ap.add_argument('--host', choices=('claude', 'codex'), default='claude')
        a = ap.parse_args(argv)
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT: return 0
        out = decide(a.kit, json.loads(raw))
        if out is not None: sys.stdout.write(json.dumps(out, ensure_ascii=False) + '\n')
    except BaseException:  # fail-open: never break the session, never echo input or paths
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
