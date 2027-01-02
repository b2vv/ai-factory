#!/usr/bin/env python3
"""Run the tests of the changed modules, or of named modules. There is no run of everything.

    run_tests.py --changed main      modules changed since the merge base with main, including uncommitted,
                                     untracked, deleted and renamed files
    run_tests.py --module NAME ...   the named modules
    run_tests.py --list              module names and what they cover

tests/modules.json maps paths and suites to modules. The package checks and the few suites that read the whole tree
run every time. Python suites run on a package view of a checkout (manifest-listed files only), those of packages/NAME
on the view of that package, in parallel parts;
timing-sensitive suites run alone at the end. No model sessions or product repositories.
After the result, the runner lists the checks you still need to run separately before landing.

Exit: 0 passed, 1 failed, 3 blocked (a tool or its offline modules are missing; not a pass), 2 nothing was tested.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import itertools
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

SOURCE = Path(__file__).resolve().parent.parent
MAP, MANIFEST, CHECKSUMS = 'tests/modules.json', 'release-manifest.json', 'checksums.sha256'
PART = 12  # tests per part; the parts of one file take every n-th test
# Per-binary hang guard, not a speed budget. The storage api package is fsync-bound
# (durable WAL/ledger writes): ~100s alone on macOS, where Go's Sync is F_FULLFSYNC,
# and longer under a parallel ./... run, so 120s killed passing tests.
GO_TIMEOUT = {'storage': '600s'}
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'


class Refused(Exception):
    """Nothing can be tested as asked."""


# --- selection ---

def covers(pattern, path):
    return path.startswith(pattern) if pattern.endswith('/') else path == pattern


def owner(modules, path):
    """The module of a path: its most specific folder or file entry."""
    found = [(len(p), name) for name, module in modules.items() for p in module['paths'] if covers(p, path)]
    return max(found)[1] if found else None


def git(root, *args):
    r = subprocess.run(['git', '-C', str(root), *args], capture_output=True, stdin=subprocess.DEVNULL,
                       env={k: v for k, v in os.environ.items() if not k.startswith('GIT_')})
    if r.returncode:
        raise Refused(f'git {args[0]} failed: {os.fsdecode(r.stderr).strip()}')
    return r.stdout


def names(data):
    return {os.fsdecode(n) for n in data.split(b'\0') if n}


def changed_paths(root, base):
    """(merge base, changed paths). --no-renames lists both names of a renamed file."""
    start = os.fsdecode(git(root, 'merge-base', base, 'HEAD')).strip()
    diff = ('diff', '--no-renames', '--name-only', '-z')
    return start, names(git(root, *diff, start, 'HEAD')) | names(git(root, *diff, '--cached', start)) \
        | names(git(root, *diff, start)) | names(git(root, 'ls-files', '--others', '--exclude-standard', '-z'))


def manifest_changes(before, after):
    """(paths whose rows differ, whether anything besides the rows differs)."""
    rows = [{json.dumps(r, sort_keys=True) for r in m.get('files', [])} for m in (before, after)]
    rest = [{k: v for k, v in m.items() if k != 'files'} for m in (before, after)]
    return {json.loads(r)['path'] for r in rows[0] ^ rows[1]}, rest[0] != rest[1]


def select(root, base):
    """(module names, changed paths) since the merge base with `base`."""
    start, changed = changed_paths(root, base)
    modules = load_map(root)['modules']

    def old(name):
        try:
            return json.loads(git(root, 'show', f'{start}:{name}'))
        except (Refused, ValueError):
            return {}
    paths, picked = changed - {MANIFEST, CHECKSUMS}, set()
    if MANIFEST in changed:
        try:
            now = json.loads((root / MANIFEST).read_text())
        except (OSError, ValueError) as error:
            raise Refused(f'{MANIFEST} cannot be read: {error}')
        rows, rest = manifest_changes(old(MANIFEST), now)
        paths |= rows
        if rest:
            picked.add(owner(modules, MANIFEST))
    lost, before = [], None
    for path in sorted(paths):
        name = owner(modules, path)
        if name is None and not os.path.lexists(root / path):  # removed together with its entry
            before = old(MAP).get('modules', {}) if before is None else before
            name = owner(before, path)
            name = name if name in modules else owner(modules, MAP) if name else None
        if name is None:
            lost.append(path)
        else:
            picked.add(name)
    if lost:
        raise Refused(f'no module owns: {", ".join(lost)}\nAdd each path to its module in {MAP}, or remove the file.')
    return sorted(picked), changed


def load_map(root):
    try:
        return json.loads((root / MAP).read_text())
    except (OSError, ValueError) as error:
        raise Refused(f'{MAP} cannot be read: {error}')


def split_suite(suite):
    """(kind, path, selector) of a suite entry."""
    kind, _, path = suite.rpartition(':') if re.match(r'(script|go|node):', suite) else ('py', '', suite)
    path, _, selector = path.partition('::')
    return kind, path, selector


def make_views(source, holder):
    """{folder in the checkout: tree its Python suites run on}: '' is the core, packages/NAME/ a package. A tree without
    Git is a release package already."""
    if not (source / '.git').exists():
        return {'': source}
    import export_release
    from package_view import package_view
    views = {'': package_view(source, holder / 'core')}
    for name in export_release.package_names(source):
        views[f'{export_release.PACKAGES}/{name}/'] = package_view(source, holder / name, name)
    return views


def locate(views, path):
    """(tree, path inside it) of a checkout path."""
    folder = max((f for f in views if path.startswith(f)), key=len)
    return views[folder], path[len(folder):]


def chosen_files(views, suites):
    """{(kind, path): None for the whole file, or its selectors}."""
    files = {}
    for suite in suites:
        kind, path, selector = split_suite(suite)
        found = [path]
        if path.endswith('/'):
            tree, inner = locate(views, path)
            found = sorted(path + p.name for p in (tree / inner).glob('test_*.py'))
        if not found or not Path(*locate(views, found[0])).exists():
            raise Refused(f'{MAP} names a suite that does not exist: {suite}')
        for name in found:
            if selector and files.get((kind, name), ()) is not None:
                files.setdefault((kind, name), []).append(selector)
            elif not selector:
                files[(kind, name)] = None
    return files


# --- child process: collects or runs one part and records the test ids itself ---

class Record(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started = []

    def startTest(self, test):
        self.started.append(test.id())
        super().startTest(test)


def flatten(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from flatten(test)
        else:
            yield test


def python_child(job):
    sys.path[0] = os.getcwd()  # as `python -m unittest` has it
    path = Path(job['path'])
    sys.argv = [str(path)]
    tests = list(flatten(unittest.TestLoader().discover(str(path.parent), pattern=path.name)))
    if job['ids'] is None:
        return {'collected': [t.id() for t in tests]}
    wanted = set(job['ids'])
    result = unittest.TextTestRunner(verbosity=2, resultclass=Record).run(
        unittest.TestSuite(t for t in tests if t.id() in wanted))
    bad = [t.id() for t, _ in result.failures + result.errors] + [t.id() for t in result.unexpectedSuccesses]
    return {'collected': job['ids'], 'started': result.started, 'failed': bad, 'ok': result.wasSuccessful(),
            'skipped': [[t.id(), reason] for t, reason in result.skipped]}


def version(text):
    m = re.match(r'(?:go)?(\d+)(?:\.(\d+))?(?:\.(\d+))?', text.strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


def go_child(job):
    """The hermetic Go unit suite of a module, offline. The Go binary is AI_FACTORY_GO if set, else `go` on PATH.
    See the module's separate entries in tests/modules.json for checks that need real databases."""
    module, notes = Path(job['path']), []
    go = shutil.which(os.environ.get('AI_FACTORY_GO') or 'go')
    if not go:
        return {'blocked': 'no Go toolchain; set AI_FACTORY_GO or PATH'}
    env = dict(os.environ, GOPROXY='off', GOSUMDB='off', GOTOOLCHAIN='local', GOFLAGS='-mod=readonly')
    need = next((version(line[3:]) for line in (module / 'go.mod').read_text().splitlines() if line.startswith('go ')), None)
    probe = subprocess.run([go, 'env', 'GOVERSION'], env=env, cwd=module, capture_output=True, text=True)
    have = version(probe.stdout) if probe.returncode == 0 else None
    if have is None:
        return {'blocked': f'cannot read the toolchain version from {go}'}
    if need and have < need:
        return {'blocked': f'Go {probe.stdout.strip()} is older than go.mod {".".join(map(str, need))}; set AI_FACTORY_GO'}
    probe = subprocess.run([go, 'list', '-deps', '-test', './...'], env=env, cwd=module, capture_output=True, text=True)
    if probe.returncode and 'GOPROXY=off' in probe.stderr:
        print(probe.stderr, flush=True)
        return {'blocked': 'Go modules are not in the local cache (offline run); set GOMODCACHE or run `go mod download`'}
    tags = []
    if (module / 'ui').is_dir() and not (module / 'ui/dist/app.js').is_file():
        # The test-only build has the real HTML/CSS and a stub app.js.
        tags = ['-tags', 'nobundle']
        notes.append('bundle content check not run: ui/dist/app.js absent (npm ci && npm run build)')
    timeout = GO_TIMEOUT.get(module.name, '120s')

    def events(*args):
        r = subprocess.Popen([go, 'test', '-json', '-count=1', f'-timeout={timeout}', *tags, *args, './...'], env=env,
                             cwd=module, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
        for line in r.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                event = {'Output': line}
            print(event.get('Output', ''), end='', flush=True)
            yield event
        r.wait()
        yield {'exit': r.returncode}
    collected, started, failed, skipped, code = [], [], [], [], 1
    for e in events('-list', '.'):
        if re.fullmatch(r'(Test|Example|Fuzz)\w*\n', e.get('Output', '')):
            collected.append(f'{e.get("Package")}.{e["Output"].strip()}')
    for e in events():
        code = e.get('exit', code)
        test, action = f'{e.get("Package")}.{e.get("Test")}', e.get('Action')
        if e.get('Test') and '/' not in e['Test']:
            {'run': started, 'fail': failed}.get(action, []).append(test)
            if action == 'skip':
                skipped.append([test, 'skipped by the Go test, see the log'])
        elif action == 'fail' and not e.get('Test'):
            failed.append(f'package {e.get("Package")}')
    return {'collected': collected, 'started': started, 'failed': failed, 'skipped': skipped, 'ok': code == 0, 'notes': notes}


def node_child(job):
    module, node = Path(job['path']), shutil.which('node')
    if not node:
        return {'blocked': 'no node on PATH'}
    if not (module / 'node_modules/react').is_dir():
        return {'blocked': f'{job["name"]}/node_modules absent; run npm ci'}
    files = sorted(p.relative_to(module).as_posix() for p in (module / 'ui').glob('*.test.js'))
    r = subprocess.run([node, '--test', *files], cwd=module)
    return {'collected': files, 'started': files, 'ok': r.returncode == 0 and bool(files)}


def script_child(job):
    r = subprocess.run([sys.executable, '-B', job['path']])
    return {'collected': [job['name']], 'started': [job['name']], 'ok': r.returncode == 0}


def child(job_file):
    job = json.loads(Path(job_file).read_text())
    report = {'py': python_child, 'go': go_child, 'node': node_child, 'script': script_child}[job['kind']](job)
    Path(job['report']).write_text(json.dumps(report))


# --- parent ---

def find_tool(name, env):
    if name == 'chrome':
        return env.get('CHROME_BIN') or next(filter(None, map(shutil.which, ('chromium', 'google-chrome', 'chrome'))),
                                             CHROME if os.access(CHROME, os.X_OK) else None)
    return shutil.which(name, path=env.get('PATH'))


def judge(report, code):
    """(status, reasons) of a finished part."""
    if report is None:
        return 'FAIL', [f'ended without a report (exit {code})']
    # A child that wrote its report exits 0, also when tests failed. Anything else happened after the report.
    reasons = [f'ended with exit code {code} after its report'] if code else []
    if report.get('blocked'):  # such a report holds no test ids
        return ('FAIL' if reasons else 'BLOCKED'), reasons + [report['blocked']]
    reasons += [f'failed: {t}' for t in report.get('failed', [])]
    # A class or module skipped in its setup never starts its tests; unittest names the holder instead.
    groups = [m[1] + '.' for t, _ in report.get('skipped', []) for m in [re.match(r'setUp(?:Class|Module) \((.+)\)$', t)] if m]
    lost = Counter(report['collected'])
    lost.subtract(report['started'])
    missing = [t for t, n in sorted(lost.items()) if n > 0 and not t.startswith(tuple(groups))]
    reasons += [f'collected but not run: {t}' for t in missing]
    reasons += [f'run but not collected: {t}' for t, n in sorted(lost.items()) if n < 0]
    if not report['collected']:
        reasons.append('no tests found (an executable check without test cases is listed as script:)')
    if not report['ok'] and not reasons:
        reasons.append('ended with an error, see the log')
    return ('FAIL' if reasons else 'OK'), reasons


class Runner:
    def __init__(self, source, views, logs, jobs, plan, env):
        self.source, self.views, self.logs, self.jobs, self.plan, self.env = source, views, logs, jobs, plan, env
        self.numbers, self.results = itertools.count(1), []

    def start(self, kind, name, label, ids=None):
        """Run one child in its own home and temporary folder; its report, exit code and seconds."""
        work = self.temp / f'p{next(self.numbers)}'
        for d in ('h', 't', 'g'):
            (work / d).mkdir(parents=True)
        # Go and node suites do not treat their tree as a package: they run on the checkout itself. A Python part gets
        # its own copy of the package, because some tests leave __pycache__ where others read the whole tree.
        base, inner = self.source, name
        if kind in ('py', 'script'):
            base, inner = locate(self.views, name)
            if kind == 'script' or ids is not None:
                base = Path(shutil.copytree(base, work / 'v', symlinks=True))
        job = {'kind': kind, 'name': name, 'path': str(base / inner), 'ids': ids, 'report': str(work / 'report.json')}
        (work / 'job.json').write_text(json.dumps(job))
        env = dict(self.env, HOME=str(work / 'h'), TMPDIR=str(work / 't'), GIT_TEMPLATE_DIR=str(work / 'g'),
                   PYTHONPATH=f'{base / "tools"}{os.pathsep}{base / "runtime/onboarding"}')
        began = time.monotonic()
        with open(self.logs / (re.sub(r'[^\w.#-]', '_', label) + '.log'), 'wb') as log:
            code = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--child', str(work / 'job.json')],
                                  cwd=base, env=env, stdin=subprocess.DEVNULL,
                                  stdout=log, stderr=subprocess.STDOUT).returncode
        try:
            report = json.loads((work / 'report.json').read_text())
        except (OSError, ValueError):
            report = None
        shutil.rmtree(work, ignore_errors=True)
        return report, code, time.monotonic() - began

    def parts(self, pool, files):
        """[(kind, path, label, ids)]; Python files are collected first and large ones are split."""
        python = [f for f in files if f[0] == 'py']
        collected = dict(zip(python, pool.map(lambda f: self.start('py', f[1], 'collect ' + f[1])[0], python)))
        parts = []
        for (kind, path), selectors in files.items():
            if kind != 'py':
                parts.append((kind, path, f'{kind}:{path}' if kind != 'script' else path, None))
                continue
            ids = (collected[kind, path] or {}).get('collected', [])
            if selectors is not None:
                picked = {s: [t for t in ids if f'.{s}.' in t + '.'] for s in selectors}
                empty = [s for s, found in picked.items() if not found]
                if empty:
                    self.finish(path, 'FAIL', [f'{MAP} selects a test that does not exist: {s}' for s in empty], 0, 0)
                ids = [t for t in ids if any(t in found for found in picked.values())]
                if not ids:
                    continue
            n = 1 if self.alone(path) else -(-len(ids) // PART) or 1
            parts += [(kind, path, path + (f'#{i + 1}' if n > 1 else ''), ids[i::n]) for i in range(n)]
        return parts

    def alone(self, path):
        return any(covers(p, path) for p in self.plan['alone'])

    def run_part(self, part):
        kind, path, label, ids = part
        report, code, seconds = self.start(kind, path, label, ids)
        status, reasons = judge(report, code)
        report = report or {}
        needs = [tool for tool, users in self.plan['needs'].items() if any(covers(p, path) for p in users)]
        blocked = [f'not installed: {tool}' for tool in needs if not find_tool(tool, self.env)]
        # The suite may look for the tool in another way: its own skip that names the tool is not a pass either.
        blocked += sorted({f'skipped itself: {reason}' for _, reason in report.get('skipped', []) for tool in needs
                           if re.search(rf'\b{re.escape(tool)}\b', reason, re.I)})
        if blocked and status == 'OK':
            status, reasons = 'BLOCKED', blocked
        self.finish(label, status, reasons, len(report.get('started', [])), seconds, report.get('skipped', []), report.get('notes', []))

    def finish(self, label, status, reasons, tests, seconds, skipped=(), notes=()):
        self.results.append((status, label, reasons, tests, seconds, skipped, notes))
        print(f'{status:<7} {seconds:6.1f}s {tests:4} tests  {label}' + ''.join(f'\n          {r}' for r in reasons), flush=True)

    def run(self, files):
        with tempfile.TemporaryDirectory(prefix='af-tests-') as temp, ThreadPoolExecutor(self.jobs) as pool:
            self.temp = Path(temp)
            parts = self.parts(pool, files)
            # Split files are the long ones: start them first.
            pooled = sorted((p for p in parts if not self.alone(p[1])), key=lambda p: '#' not in p[2] and p[0] != 'go')
            list(pool.map(self.run_part, pooled))
            for part in parts:
                if self.alone(part[1]):
                    self.run_part(part)


def package_problems(source, views):
    """What keeps the tree and its packages from being valid release packages."""
    import package_view
    import verify_release
    problems = []
    if views[''] != source:
        problems += [f'manifest row is not current: {n}' for n in package_view.stale_manifest(source)]
        refused = package_view.export_check(source)
        if refused:
            problems.append(f'the exporter refuses the tracked files: {refused} (declare every tracked file in {MANIFEST})')
    for folder, view in views.items():
        label = f'release check of {folder}' if folder else 'release check'
        try:
            problems += [f'{label}: {json.dumps(i)}' for i in verify_release.verify(view)['issues']]
        except (ValueError, OSError, KeyError, TypeError) as error:
            problems.append(f'{label}: {error}')
    return problems


def unlisted(source, views):
    """Untracked files no manifest lists: the views and so the tests do not see them."""
    if views[''] == source:
        return []
    listed = {folder + name for folder in views for name in (MANIFEST, CHECKSUMS, *(
        row['path'] for row in json.loads((source / folder / MANIFEST).read_text())['files']))}
    return sorted(names(git(source, 'ls-files', '--others', '--exclude-standard', '-z')) - listed)


def environment(source, previous):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(AI_FACTORY_SOURCE=str(source), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', PYTHONDONTWRITEBYTECODE='1')
    if previous:
        env['AI_FACTORY_PREVIOUS_RELEASE'] = str(previous.resolve())
    named = env.get('AI_FACTORY_GO') and shutil.which(env['AI_FACTORY_GO'])
    if named:  # suites that look for `go` on PATH must find the same toolchain
        env['AI_FACTORY_GO'] = named = os.path.abspath(named)
        env['PATH'] = os.path.dirname(named) + os.pathsep + env.get('PATH', os.defpath)
    go = named or find_tool('go', env)
    for name in ('GOMODCACHE', 'GOCACHE') if go else ():  # each part gets its own HOME, so resolve these now
        value = subprocess.run([go, 'env', name], env=env, capture_output=True, text=True).stdout.strip()
        if value:
            env[name] = value
    account = Path(pwd.getpwuid(os.getuid()).pw_dir) / 'go/pkg/mod'
    if go and not os.path.isdir(env.get('GOMODCACHE', '')) and account.is_dir():
        # HOME is a fresh folder: read the modules of the account's default cache, and never download into it.
        env.update(GOMODCACHE=str(account), GOPROXY='off')
    return env


def main(argv=None, source=SOURCE):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--changed', metavar='BASE', help='run the modules changed since the merge base with BASE')
    ap.add_argument('--module', metavar='NAME', action='append', default=[], help='run this module (repeatable)')
    ap.add_argument('--list', action='store_true', help='show the modules')
    ap.add_argument('--jobs', type=int, default=max(1, min(4, (os.cpu_count() or 1) // 3)),
                    help='parallel parts (default: a third of the processors, at most 4)')
    ap.add_argument('--logs', type=Path, help='folder for the logs (default: a new temporary folder)')
    ap.add_argument('--previous-release', type=Path, help='trusted older release for the layout upgrade tests')
    args = ap.parse_args(argv)
    # Resolve TMPDIR once: macOS puts it under the /var -> /private/var symlink, which path guards refuse (C3).
    os.environ['TMPDIR'] = os.path.realpath(tempfile.gettempdir())
    tempfile.tempdir = None
    try:
        plan = load_map(source)
        modules = plan['modules']
        if args.list:
            for name, module in modules.items():
                print(f'{name:<16} {module["about"]}')
                for suite in module['suites']:
                    print(f'{"":<18}{suite}')
                for entry in module.get('separate', []):
                    print(f'{"":<18}Separate: {entry["command"]} ({entry["about"]})')
            return 0
        if bool(args.changed) == bool(args.module) or args.jobs < 1:
            raise Refused('choose --changed BASE, --module NAME (repeatable) or --list; there is no run of everything')
        unknown = sorted(set(args.module) - modules.keys())
        if unknown:
            raise Refused(f'unknown module: {", ".join(unknown)}. Modules: {", ".join(modules)}')
        picked, changed = select(source, args.changed) if args.changed else (args.module, None)
        if args.changed and not changed:
            raise Refused(f'no changes against {args.changed}. This is not a pass for any code.')
        print(('Changed modules: ' if args.changed else 'Modules: ') + (', '.join(picked) or 'none, only the package inventory'), flush=True)
        with tempfile.TemporaryDirectory(prefix='af-view-') as holder:
            views = make_views(source, Path(holder))
            problems = package_problems(source, views)
            for name in unlisted(source, views):
                if args.changed:
                    problems.append(f'not listed in {MANIFEST}, so not tested: {name}')
                else:
                    print(f'WARNING: not listed in {MANIFEST}, so not tested: {name}')
            suites = plan['always'] + [s for name in picked for s in modules[name]['suites']]
            files = chosen_files(views, suites)
            logs = args.logs or Path(tempfile.mkdtemp(prefix='af-test-logs-'))
            logs.mkdir(parents=True, exist_ok=True)
            runner = Runner(source, views, logs, args.jobs, plan, environment(source, args.previous_release))
            began = time.monotonic()
            runner.finish('package checks', 'FAIL' if problems else 'OK', problems, 0, 0)
            runner.run(files)
        code = summary(runner.results, time.monotonic() - began, logs)
        for name in dict.fromkeys(picked):
            for entry in modules[name].get('separate', []):
                if changed is None or any(covers(pattern, path) for pattern in entry['paths'] for path in changed):
                    print(f'STILL TO RUN before landing, not part of this result: {entry["command"]} ({entry["about"]})')
        return code
    except Refused as error:
        print(f'NOT RUN: {error}')
        return 2


def summary(results, wall, logs):
    by = {s: [r for r in results if r[0] == s] for s in ('OK', 'FAIL', 'BLOCKED')}
    print('\nSlowest: ' + ', '.join(f'{r[1]} {r[4]:.0f}s' for r in sorted(results, key=lambda r: -r[4])[:5]))
    for reason, n in sorted(Counter(reason for r in results for _, reason in r[5]).items()):
        print(f'Skipped {n}: {reason}')
    for note in sorted({n for r in results for n in r[6]}):
        print(f'Note: {note}')
    for status in ('FAIL', 'BLOCKED'):
        for r in by[status]:
            print(f'{status}: {r[1]}: ' + '; '.join(r[2][:5]) + (f'; and {len(r[2]) - 5} more' if len(r[2]) > 5 else ''))
    result = 'FAIL' if by['FAIL'] else 'BLOCKED (not a pass)' if by['BLOCKED'] else 'PASS'
    print(f'{result}: {len(results)} parts, {sum(r[3] for r in results)} tests, {len(by["FAIL"])} failed, '
          f'{len(by["BLOCKED"])} blocked, {wall:.0f}s (parts together {sum(r[4] for r in results):.0f}s). Logs: {logs}')
    return 1 if by['FAIL'] else 3 if by['BLOCKED'] else 0


if __name__ == '__main__':
    sys.dont_write_bytecode = True  # the runner's own imports must not leave __pycache__ in a package tree
    if sys.argv[1:2] == ['--child']:
        child(sys.argv[2])
    else:
        signal.signal(signal.SIGTERM, signal.default_int_handler)  # clean up as on Ctrl-C
        sys.exit(main())
