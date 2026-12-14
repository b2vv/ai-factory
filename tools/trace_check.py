"""Check an acceptance table against files and optional author-supplied JUnit.

The input tree must stay stable during a run. Retry outcomes omitted by a reporter
cannot be seen. Digests identify the supplied bytes without establishing freshness.
"""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys
from xml.parsers import expat


def load_doc_checks():
    spec = importlib.util.spec_from_file_location(
        '_trace_doc_checks', Path(__file__).with_name('doc_checks.py'))
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


guards = load_doc_checks()
REQUIRED = ('#', 'scenario', 'precondition', 'user action',
            'expected observable result', 'verification method')
METHOD = REQUIRED[-1]
MAX_REPORT = 8 * 1024 * 1024
EVIDENCE_LABEL = 'author-supplied, freshness not proven'
FINAL = {'failure', 'error'}
RETRY = {'flakyFailure', 'flakyError', 'rerunFailure', 'rerunError'}
IGNORED = {'system-out', 'system-err', 'properties'}
OUTCOME_ATTRIBUTES = {'status', 'result', 'outcome', 'skipped', 'failed', 'error', 'failure'}
CONTAINERS = {'testsuites', 'testsuite'}


class InvalidInput(ValueError):
    pass


def raw_parts(value):
    parts = value.split('/')
    if ('\\' in value or '\x00' in value or re.match(r'^[A-Za-z]:/', value)
            or any(part in ('', '.', '..') for part in parts)):
        raise guards.UnsafePath('unsafe path spelling')
    return parts


def child_path(root, value):
    return guards.checked_path(root, raw_parts(value))


def read_input(root, name, limit, kind):
    try:
        path = child_path(root, name)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise InvalidInput(f'{kind} must be a regular file')
            if info.st_size > limit:
                raise InvalidInput(f'{kind} exceeds {limit} bytes')
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise InvalidInput(f'{kind} exceeds {limit} bytes')
    except (OSError, guards.UnsafePath) as error:
        raise InvalidInput(f'{kind} path is unsafe or unavailable') from error
    return data


def regular_file(root, name):
    try:
        if stat.S_ISREG(child_path(root, name).stat().st_mode):
            return 'exists'
    except FileNotFoundError:
        return 'missing'
    except (OSError, guards.UnsafePath):
        pass
    return 'unsafe'


def table_cells(line):
    # Split on pipes preceded by an even number of backslashes.
    line = line.strip()
    chunks = line.split('|')
    if len(chunks) == 1:
        return []
    cells = []
    pieces = []
    for chunk in chunks[:-1]:
        if (len(chunk) - len(chunk.rstrip('\\'))) % 2:
            pieces.extend((chunk[:-1], '|'))
        else:
            pieces.append(chunk)
            cells.append(''.join(pieces))
            pieces.clear()
    pieces.append(chunks[-1])
    cells.append(''.join(pieces))
    if len(cells) == 1:
        return []
    if line.startswith('|'):
        cells.pop(0)
    if len(cells) > 1 and not cells[-1]:
        cells.pop()
    return [cell.strip() for cell in cells]


def acceptance_table(text):
    # The fence and table scanners both use splitlines(). Reject separators
    # outside Markdown's CR/LF line endings before either scanner can split a cell.
    if re.search(r'[\v\f\x1c-\x1e\x85\u2028\u2029]', text):
        raise InvalidInput('plan contains an unsupported line separator')
    lines = guards.parser.without_fences(text, list_fences=True).splitlines()
    cells_by_line = [table_cells(line) for line in lines]
    delimiters = [bool(cells) and all(re.fullmatch(r':?-+:?', cell) for cell in cells)
                  for cells in cells_by_line] + [False]
    tables = []
    findings = []
    index = 0
    while index < len(lines):
        cells = cells_by_line[index]
        header = [cell.casefold() for cell in cells]
        has_delimiter = delimiters[index + 1]
        start = index
        index += 1
        if has_delimiter:
            index += 1
            while index < len(lines) and cells_by_line[index]:
                if METHOD in header:
                    body_cells = {cell.casefold() for cell in cells_by_line[index]}
                    if body_cells.issuperset(REQUIRED):
                        break
                elif delimiters[index + 1]:
                    break
                index += 1
        if METHOD in header:
            if (not has_delimiter or len(cells_by_line[start + 1]) != len(header)
                    or any(header.count(name) != 1 for name in REQUIRED)):
                findings.append(f'line {start + 1}: malformed table')
            else:
                tables.append((start, header, index))
    if len(tables) > 1:
        findings.append('ambiguous table')
    if len(tables) != 1:
        return [], findings, not findings

    start, header, end = tables[0]
    rows = []
    seen = set()
    for offset in range(start + 2, end):
        cells = cells_by_line[offset]
        if delimiters[offset]:
            findings.append(f'line {offset + 1}: malformed table stray delimiter')
            continue
        if len(cells) != len(header):
            findings.append(f'line {offset + 1}: malformed table row width')
            continue
        row_id = cells[header.index('#')]
        if not row_id or row_id in seen:
            findings.append(f'line {offset + 1}: empty or duplicate #')
            continue
        seen.add(row_id)
        rows.append((row_id, cells[header.index(METHOD)]))
    if not rows:
        findings.append(f'line {start + 1}: malformed table empty body')
    return sorted(rows), findings, False


def method_parts(cell):
    # A code span closes on a backtick run of the same length.
    ticks = list(re.finditer(r'`+', cell))
    paths = []
    prose = []
    end = 0
    index = 0
    while index < len(ticks):
        opening = ticks[index]
        index += 1
        start = opening.start()
        prefix = cell[end:start]
        # Outside a span a backslash escapes only the first tick of the run.
        start += (len(prefix) - len(prefix.rstrip('\\'))) % 2
        width = opening.end() - start
        if not width:
            continue
        prose.append(cell[end:start])
        while index < len(ticks) and ticks[index].end() - ticks[index].start() != width:
            index += 1
        if index == len(ticks):
            raise ValueError('malformed method')
        closing = ticks[index]
        paths.append(cell[opening.end():closing.start()])
        end = closing.end()
        index += 1
    prose.append(cell[end:])
    return ''.join(prose).strip().casefold(), sorted(set(paths))


def checked_identity(base, value):
    try:
        raw_parts(value)
    except guards.UnsafePath:
        return None
    return value if base == '.' else f'{base}/{value}'


def existing_label(root, base, value):
    if value != 'vitest unhandled errors':
        path = checked_identity(base, value)
        if path and regular_file(root, path) == 'exists':
            return path
    return None


@dataclass
class Suite:
    label: str
    declared: dict
    counts: Counter = field(default_factory=Counter)


@dataclass
class Case:
    identities: set
    markers: set = field(default_factory=set)


class JUnitEvidence:
    """Fold one report into file statuses and findings without building a tree."""

    def __init__(self, root, base, mode):
        self.base = base
        self.mode = mode
        self.label_identity = lru_cache(maxsize=1024)(
            lambda value: existing_label(root, base, value))
        self.stack = []
        self.containers = []
        self.files = defaultdict(set)
        self.conflicts = set()
        self.findings = set()

    def identities(self, attributes):
        paths = {checked_identity(self.base, attributes.get('file', ''))}
        if self.mode == 'labels':
            paths.add(self.label_identity(attributes.get('classname', '')))
            paths.add(self.label_identity(self.containers[-1].label))
        paths.discard(None)
        return paths

    def start(self, name, attributes):
        parent = self.stack[-1] if self.stack else None
        if not self.stack and name not in CONTAINERS:
            raise InvalidInput('JUnit root must be testsuites or testsuite')
        _, namespace_separator, local_name = name.rpartition('}')
        if namespace_separator:
            self.findings.add('unsupported outcome')

        suite_label = attributes.get('name', '') if local_name == 'testsuite' else None
        if suite_label is not None and self.mode == 'labels':
            path = self.label_identity(suite_label)
            if path:
                self.files.setdefault(path, set())

        entry = None
        if name in CONTAINERS:
            if self.stack and not isinstance(parent, Suite):
                self.findings.add('unsupported outcome')
            label = suite_label if suite_label is not None else (
                self.containers[-1].label if self.containers else '')
            declared = {}
            if name == 'testsuite' or not self.stack:
                declared = {key: attributes[key] for key in ('tests', 'failures', 'errors', 'skipped')
                            if key in attributes}
            entry = Suite(label, declared)
            self.containers.append(entry)
        elif local_name == 'testcase':
            identities = self.identities(attributes)
            if namespace_separator:
                # Register the names without interpreting this case's outcomes.
                for path in identities:
                    self.files.setdefault(path, set())
            else:
                entry = Case(identities)
                if not isinstance(parent, Suite) or OUTCOME_ATTRIBUTES.intersection(attributes):
                    self.findings.add('unsupported outcome')
        elif isinstance(parent, Case):
            if name in FINAL | RETRY | {'skipped'}:
                parent.markers.add(name)
            elif name not in IGNORED:
                self.findings.add('unsupported outcome')
        elif isinstance(parent, Suite) and name not in IGNORED:
            self.findings.add('unsupported outcome')

        self.stack.append(entry)

    def end(self, _name):
        entry = self.stack.pop()
        if isinstance(entry, Case):
            counts = self.containers[-1].counts
            counts.update(tests=1, failures=int('failure' in entry.markers),
                          errors=int('error' in entry.markers), skipped=int('skipped' in entry.markers))
            self.case_outcome(entry)
        elif isinstance(entry, Suite):
            for counter, value in entry.declared.items():
                if not re.fullmatch(r'[0-9]+', value):
                    self.findings.add('unsupported outcome')
                elif (value.lstrip('0') or '0') != str(entry.counts[counter]):
                    self.findings.add('inconsistent counts')
            self.containers.pop()
            if self.containers:
                self.containers[-1].counts.update(entry.counts)

    def case_outcome(self, case):
        failed = bool(case.markers & (FINAL | RETRY))
        for path in case.identities:
            self.files.setdefault(path, set())  # Keep conflicting identities for batch-wide blocking.
        if len(case.identities) > 1:
            self.findings.add('conflicting identity')
            self.conflicts.update(case.identities)
        elif case.identities:
            path, = case.identities
            status = 'reported failed' if failed else (
                'reported skipped' if 'skipped' in case.markers else 'reported passed')
            self.files[path].add(status)
        if failed and len(case.identities) != 1:
            self.findings.add('unattributed failure')

    def parse(self, data):
        def reject_doctype(*_args):
            raise InvalidInput('JUnit DTD is forbidden')

        def declaration(_version, encoding, _standalone):
            if encoding is not None and encoding.casefold() != 'utf-8':
                raise InvalidInput('JUnit encoding must be UTF-8')

        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError as error:
            raise InvalidInput('JUnit encoding must be UTF-8') from error
        if '\x00' in text:
            raise InvalidInput('JUnit contains NUL')
        parser = expat.ParserCreate(namespace_separator='}')
        parser.XmlDeclHandler = declaration
        parser.StartDoctypeDeclHandler = reject_doctype
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        try:
            parser.Parse(text, True)
        except expat.ExpatError as error:
            raise InvalidInput(f'invalid JUnit XML at line {error.lineno}, column {error.offset}') from error

    @property
    def usable(self):
        return not (self.findings - {'conflicting identity'})


def read_reports(root, specs, output):
    statuses = defaultdict(set)
    blocked = defaultdict(set)
    declarations = {}
    for name, base, mode in specs:
        if name in declarations and declarations[name] != (base, mode):
            raise InvalidInput(f'{name!r}: conflicting JUnit declaration (base or mode)')
        try:
            if base != '.' and not child_path(root, base).is_dir():
                raise NotADirectoryError
        except (OSError, guards.UnsafePath) as error:
            raise InvalidInput(f'{name!r}: JUnit base is unsafe or unavailable') from error
        data = read_input(root, name, MAX_REPORT, 'JUnit report')
        declarations[name] = (base, mode)
        evidence = JUnitEvidence(root, base, mode)
        try:
            evidence.parse(data)
        except InvalidInput as error:
            raise InvalidInput(f'{name!r}: {error}') from error
        output.append(dict(path=name, base=base, mode=mode, sha256=hashlib.sha256(data).hexdigest(),
                           usable=evidence.usable, findings=sorted(evidence.findings)))
        for path, facts in evidence.files.items():
            statuses[path].update(facts)
            if path in evidence.conflicts:
                blocked[path].add('conflicting identity')
            if not evidence.usable:
                blocked[path].add('named by an unusable report')
        del data, evidence
    return statuses, blocked


def path_result(root, name, statuses, blocked, has_reports):
    presence = regular_file(root, name)
    facts = statuses.get(name, ())
    reasons = sorted(blocked.get(name, ()))
    if 'reported failed' in facts:
        status = 'reported failed'
    elif reasons or not facts:
        status = 'not checked'
        if not reasons:
            reasons = ['no file identity' if has_reports else 'no evidence']
    elif 'reported passed' in facts:
        status = 'reported passed'
    else:
        status = 'reported skipped'
    return presence, dict(path=name, exists=presence == 'exists', status=status, reasons=reasons)


def check_row(root, row_id, method, stage, has_reports, statuses, blocked, outstanding):
    row = dict(id=row_id, level='invalid', evidence='invalid', paths=[], row_findings=[])
    findings = row['row_findings']
    try:
        level, names = method_parts(method)
    except ValueError as error:
        findings.append(str(error))
        return row
    if names and re.search(r'\bmanual\b', level):
        findings.append('mixed method')
    elif not names and level == 'manual':
        row.update(level='manual', evidence='manual')
    elif not names:
        if stage == 'plan':
            outstanding.append(f'row {row_id}: test path to fill')
        else:
            findings.append('automated row without a test path')
    else:
        row['level'] = 'automated'
        missing = False
        unsafe = False
        for name in names:
            presence, path = path_result(root, name, statuses, blocked, has_reports)
            row['paths'].append(path)
            if presence == 'unsafe':
                unsafe = True
                findings.append(f'unsafe test path {name!r}')
            elif presence == 'missing':
                missing = True
                if stage == 'plan':
                    outstanding.append(f'row {row_id}: write test file {name!r}')
                else:
                    findings.append(f'missing test file {name!r}')
            elif has_reports and path['status'] != 'reported passed':
                findings.append(f'{name!r}: {path["status"]}')
        if unsafe:
            row['evidence'] = 'invalid'
        elif missing:
            row['evidence'] = 'missing'
        elif not has_reports:
            row['evidence'] = 'existence only'
        else:
            row['evidence'] = 'deficient' if findings else 'passed'
    row['row_findings'].sort()
    return row


def run(args):
    plan = dict(path=args.plan, sha256=None)
    result = dict(stage=args.stage, plan=plan, reports=[], evidence_label=EVIDENCE_LABEL,
                  rows=[], findings=[], exit=0)
    outstanding = []
    if args.stage == 'plan':
        result['outstanding'] = outstanding
    specs = sorted((path, base, mode) for mode, reports in
                   [('file', args.junit), ('labels', args.junit_labels)] for base, path in reports)

    try:
        if args.stage == 'plan' and specs:
            raise InvalidInput('JUnit reports require --stage ship')
        if len(specs) > 16:
            raise InvalidInput('at most 16 JUnit reports are allowed')
        absolute = Path(args.root).absolute()
        try:
            root = guards.checked_path(Path(absolute.anchor), absolute.parts[1:])
            if not root.is_dir():
                raise NotADirectoryError
        except (OSError, guards.UnsafePath) as error:
            raise InvalidInput('root directory is unsafe or unavailable') from error

        data = read_input(root, args.plan, guards.parser.MAX_MARKDOWN, 'plan')
        plan['sha256'] = hashlib.sha256(data).hexdigest()
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError as error:
            raise InvalidInput('plan encoding must be UTF-8') from error
        statuses, blocked = read_reports(root, specs, result['reports'])
        rows, findings, no_table = acceptance_table(text)
        for report in result['reports']:
            findings.extend(f'{report["path"]!r}: {item}' for item in report['findings'])
        for row_id, method in rows:
            row = check_row(root, row_id, method, args.stage, bool(specs),
                            statuses, blocked, outstanding)
            result['rows'].append(row)
            findings.extend(f'row {row_id}: {item}' for item in row['row_findings'])
        result['findings'] = sorted(set(findings))
        result['exit'] = 3 if no_table else 1 if findings else 0
    except InvalidInput as error:
        result['findings'] = [str(error)]
        result['exit'] = 2

    rows = result['rows']
    result['counts'] = dict(rows=len(rows), manual=sum(r['level'] == 'manual' for r in rows),
                            automated=sum(r['level'] == 'automated' for r in rows),
                            evidence_passed=sum(r['evidence'] == 'passed' for r in rows),
                            existence_only=sum(r['evidence'] == 'existence only' for r in rows))
    outstanding.sort()
    return result


def show_text(result):
    print(f'Trace check ({result["stage"]})')
    print(f'Plan: {result["plan"]["path"]!r} sha256={result["plan"]["sha256"]}')
    print(result['evidence_label'])
    for report in result['reports']:
        print(f'Report: {report["path"]!r} sha256={report["sha256"]} '
              f'mode={report["mode"]} base={report["base"]!r} usable={report["usable"]}')
        for finding in report['findings']:
            print(f'  {finding}')
    for row in result['rows']:
        evidence = row['evidence']
        if evidence == 'existence only':
            evidence = 'exists, not checked'
        print(f'Row {row["id"]!r} ({row["level"]}): {evidence}')
        for path in row['paths']:
            reasons = f' ({", ".join(path["reasons"])})' if path['reasons'] else ''
            print(f'  {path["path"]!r}: exists={path["exists"]}, {path["status"]}{reasons}')
        for finding in row['row_findings']:
            print(f'  {finding}')
    for task in result.get('outstanding', ()):
        print(f'Outstanding test task: {task}')
    for finding in result['findings']:
        print(f'Finding: {finding}')
    if result['exit'] == 3:
        print('No acceptance table')
    elif result['counts']['existence_only']:
        print('Evidence summary: existence only')
    print(', '.join(f'{key}={value}' for key, value in sorted(result['counts'].items())))
    print(f'Exit: {result["exit"]}')


class StdoutParser(argparse.ArgumentParser):
    def error(self, message):
        if '--json' in sys.argv[1:]:
            print(json.dumps({'error': message, 'exit': 2}, sort_keys=True))
        else:
            self.print_usage(sys.stdout)
            print(f'Error: {message}')
        self.exit(2)


def main():
    cli = StdoutParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--root', required=True)
    cli.add_argument('--plan', required=True)
    cli.add_argument('--junit', action='append', nargs=2, default=[], metavar=('BASE', 'REPORT'))
    cli.add_argument('--junit-labels', action='append', nargs=2, default=[], metavar=('BASE', 'REPORT'))
    cli.add_argument('--stage', choices=('plan', 'ship'), default='ship')
    cli.add_argument('--json', action='store_true')
    args = cli.parse_args()
    if not args.root:
        cli.error('--root requires a non-empty directory')
    for switch, reports in (('--junit', args.junit), ('--junit-labels', args.junit_labels)):
        # Some argparse versions consume known options as part of a nargs pair.
        if any(operand in cli._option_string_actions for pair in reports for operand in pair):
            cli.error(f'{switch} requires BASE and REPORT operands')
    result = run(args)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        show_text(result)
    return result['exit']


if __name__ == '__main__':
    raise SystemExit(main())
