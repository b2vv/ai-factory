"""Structural reference checks only; no claim about model selection or recipe execution."""
import copy
import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
BASE = 'skills/arch/code-review/references/languages/'
LANGUAGES = ('java.md', 'typescript.md', 'php.md', 'python.md', 'rust.md', 'go.md',
             'c.md', 'cpp.md', 'shell.md', 'sql.md')
PARENTS = {name: 'base.md' for name in LANGUAGES} | {
    'frameworks/react.md': '../typescript.md',
    'frameworks/laravel.md': '../php.md',
    'frameworks/django.md': '../python.md',
    'frameworks/fastapi.md': '../python.md',
}
NAMES = ('index.md', 'base.md', *PARENTS)
EXPECTED = {BASE + name for name in NAMES}
ORIGINS = 'provenance/language-reference-origins.json'
TEST = 'tests/collection/test_language_references.py'
PROMPT = 'prompts/coder.md'
MODELS = 'ai-factory/models.md'
FINAL_HANDOFF = 'ai-factory/review-handoff.md'
IMPLEMENT_SPEC = 'skills/deliver/implement-spec/SKILL.md'
LAUNCH = 'Route and fallback at launch'
ROUTES = (
    ('ai-factory/workflow.md', 'Model roles and CRG',
     ('Use the launch instructions', 'for every coder brief and report')),
    (FINAL_HANDOFF, 'Fix round',
     ('Follow the coder launch instructions', 'for every fresh writer and retry')),
    (FINAL_HANDOFF, 'Final-review coverage and ADR decisions',
     ('Check the available coder report against the current diff', 'follow the fix round')),
    (IMPLEMENT_SPEC, 'Steps',
     ('- receives a coder brief under the launch instructions',
      'including the checklist and report, for initial work, fixes and retries')),
)
IDS = [f'R{i}' for i in range(1, 11)]
PRECEDENCE = ('The accepted plan and project rules take precedence, so report conflicts instead of silently redesigning '
              'and never use D1 to drop validation, error handling, security or requested behavior.')
DESIGN_IDS = [f'D{i}' for i in range(1, 8)]
REPORT = (
    'Report only exceptions by ID (N/A, deviations and NOT_TESTED with reasons, grouped if helpful), '
    'check evidence (R10 scope, skips and results per property), D2 reuse or why nothing fit, '
    'and D7 before and after figures. An unnamed ID counts as not reported, never as done.'
)
RULE_ROW = re.compile(r'^- (R\d+):[ \t]*(.*)$', re.M)
OVERRIDE_MARKER = re.compile(r'^Override[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]+—')
LINK = re.compile(r'\[([^\]\n]+)\]\(([^)\n]+)\)')
SHORT_RULE = 'Bound retries under one shared deadline.'
PARENT_SOURCE_FIXTURE = 'Sources: [Example](https://example.invalid).'
TS_CONTRACT = 'Assertions and double casts cannot substitute for boundary validation.'
SELECTOR_ROWS = {
    'Java': ([('Java', 'java.md')], []),
    'TypeScript or TSX': ([('TypeScript', 'typescript.md')], [('React', 'frameworks/react.md')]),
    'PHP': ([('PHP', 'php.md')], [('Laravel', 'frameworks/laravel.md')]),
    'Python': ([('Python', 'python.md')], [('Django', 'frameworks/django.md'), ('FastAPI', 'frameworks/fastapi.md')]),
    'Rust': ([('Rust', 'rust.md')], []),
    'Go': ([('Go', 'go.md')], []),
    'C': ([('C', 'c.md')], []),
    'C++': ([('C++', 'cpp.md')], []),
    'Mixed C/C++': ([('C', 'c.md'), ('C++', 'cpp.md')], []),
    'Unresolved `.h`': ([], []),
    'Shell': ([('Shell', 'shell.md')], []),
    'SQL': ([('SQL', 'sql.md')], []),
}
SELECTOR_FIXTURE = '''
Read [base.md](base.md) once.

| Task evidence | Reference | Optional framework / limitation |
|---|---|---|
| Java | [Java](java.md) | Confirm version |
| TypeScript or TSX | [TypeScript](typescript.md) | [React](frameworks/react.md) |
| PHP | [PHP](php.md) | [Laravel](frameworks/laravel.md) |
| Python | [Python](python.md) | [Django](frameworks/django.md) or [FastAPI](frameworks/fastapi.md) |
| Rust | [Rust](rust.md) | Confirm target |
| Go | [Go](go.md) | Confirm target |
| C | [C](c.md) | Confirm build mode |
| C++ | [C++](cpp.md) | Confirm build mode |
| Mixed C/C++ | [C](c.md) and [C++](cpp.md) | Confirm both modes |
| Unresolved `.h` | UNKNOWN | Resolve build evidence |
| Shell | [Shell](shell.md) | Confirm shell |
| SQL | [SQL](sql.md) | Confirm dialect |
'''
LAUNCH_FIXTURE = (
    'For every coder brief (initial, ticket, fix round or retry on any host), the '
    'dispatcher supplies the resolved managed-kit path to [prompts/coder.md](../prompts/coder.md), '
    'version 5, requires the coder to read it, and names where to return the coder '
    "report. Put any report from the current delta in the reviewer's "
    'package. If the change is complete, ask once for a missing or incomplete report and proceed to [review](review-handoff.md#fix-round).'
)
TICKET_FIXTURE = (
    'receives a coder brief under the [launch instructions]'
    '(../../../ai-factory/models.md#route-and-fallback-at-launch), including the checklist '
    'and report, for initial work, fixes and retries;'
)
FINAL_FIXTURE = (
    'Check the [available coder report](models.md#route-and-fallback-at-launch) '
    'against the current diff and follow the fix round above for base/language/design findings. '
    'Check every applicable ID the report does not name yourself. Silence never means done, '
    'and an unnamed ID alone does not make the report incomplete.'
)
DELIVERY_SENTENCE = "Put any report from the current delta in the reviewer's package."


def section(document, heading):
    match = re.search(rf'^(#{{2,6}}) {re.escape(heading)}[ \t]*$', document, re.M)
    if not match:
        return ''
    tail = document[match.end():]
    return re.split(rf'^#{{1,{len(match[1])}}} ', tail, maxsplit=1, flags=re.M)[0]


def substantive_blocks(document):
    # Break at Markdown block boundaries while preserving wrapped prose.
    document = re.sub(r'^\[[^\]\n]+\]:[^\n]*|^#+[^\n]*|^Extends:[^\n]*',
                      '', document, flags=re.M)
    document = re.sub(r'^\*{0,2}Sources\*{0,2}:[^\n]*', '', document, flags=re.M)
    document = re.sub(r'^[-*][ \t]+', '\n\n', document, flags=re.M)
    document = re.sub(r'^R\d+:[ \t]*', '', document, flags=re.M)
    document = re.sub(r'^\*{0,2}(?:Why|Evidence)\*{0,2}:[ \t]*',
                      '\n\n', document, flags=re.M)
    document = re.sub(r'^Override —[ \t]*|^as base[ \t]*$', '', document, flags=re.M)
    for block in re.split(r'\n[ \t]*\n', document):
        prose = ' '.join(block.split())
        prose = re.sub(r'\[([^\]\n]+)\]\[[^\]\n]*\]', r'\1', prose)
        yield LINK.sub(r'\1', prose)


def words(text):
    return ' '.join(re.findall(r'\w+', text.casefold()))


def parent_sentences(document):
    document = re.sub(r'^## Primary sources[ \t]*\n[\s\S]*?(?=^#{1,2} |\Z)', '', document, flags=re.M)
    return {normalized for block in substantive_blocks(document)
            for sentence in re.split(r'[.!?](?=\s|$)', block)
            if (normalized := words(sentence))}


def validate_structure(root, documents):
    issues = []
    base = documents.get('base.md', '')
    base_rules = re.findall(r'^## (R\d+)\b[^\n]*\n?([\s\S]*?)(?=^#{1,2} |\Z)', base, re.M)
    if ([rule for rule, _ in base_rules] != IDS
            or re.search(r'^\s*Extends[ \t]*:', base, re.M)
            or not all(has_rule_content(body) for _, body in base_rules)):
        issues.append('base-rules')
    base_sentences = parent_sentences(base)
    if not valid_selector(documents.get('index.md', '')):
        issues.append('selector-targets')

    for name, target in PARENTS.items():
        child = documents.get(name, '')
        path = root / BASE / name
        extends = re.findall(r'^\s*Extends[ \t]*:[ \t]*(.*)$', child, re.M)
        link = LINK.fullmatch(extends[0]) if len(extends) == 1 else None
        if link is None or (path.parent / link[2]).resolve() != (path.parent / target).resolve():
            issues.append('parent:' + name)
        rows = [(rule, delta.strip()) for rule, delta in RULE_ROW.findall(section(child, 'Base rules'))]
        ids = [rule for rule, _ in rows]
        if (len(ids) != len(set(ids)) or any(rule not in IDS or not delta for rule, delta in rows)
                or (name in LANGUAGES and set(ids) != set(IDS))):
            issues.append('child-rules:' + name)
        if any(rule not in IDS for rule in re.findall(r'\bR\d+\b', child)):
            issues.append('unknown-rule:' + name)
        if any((marker := OVERRIDE_MARKER.match(delta))
               and not delta[marker.end():] for _, delta in rows):
            issues.append('override-reason:' + name)

        sentences = base_sentences
        if name not in LANGUAGES:
            direct_parent = documents.get(Path(target).name, '')
            sentences = sentences | parent_sentences(direct_parent)
        child_blocks = [' ' + words(block) + ' ' for block in substantive_blocks(child)]
        if any(f' {sentence} ' in block for sentence in sentences for block in child_blocks):
            issues.append('copied-rule:' + name)

    prompt_file = root / PROMPT
    prompt = prompt_file.read_text() if prompt_file.is_file() else ''
    items = re.findall(r"^- ([RD]\d+):[ \t]*(.*)$", prompt, re.M)
    if (not re.search(r'^version 5$', prompt, re.M) or [rule for rule, _ in items] != IDS + DESIGN_IDS
            or any(not item.strip() for _, item in items)
            or not all(term in ' '.join(prompt.split()) for term in
                       (PRECEDENCE, REPORT, 'self-report is not verification'))):
        issues.append('coder-prompt')

    models = root / MODELS
    launch_text = LINK.sub(r'\1', LAUNCH_FIXTURE)
    if not has_instruction(models, LAUNCH, prompt_file, '', (launch_text,)):
        issues.append('coder-launch')
    for filename, heading, duties in ROUTES:
        if not has_instruction(root / filename, heading, models, 'route-and-fallback-at-launch', duties):
            issues.append('coder-route:' + heading)
    return issues


def has_rule_content(body):
    prose = re.split(r'^(?:Why|Evidence|Sources):', body, maxsplit=1, flags=re.M)[0]
    prose = re.sub(r'^ {1,3}#+[ \t].*$', '', prose, flags=re.M)
    prose = LINK.sub('', prose)
    prose = re.sub(r'\[[^\]\n]+\]\[[^\]\n]*\]', '', prose)
    return any(words(block) for block in substantive_blocks(prose)) and any(
        line.startswith('Sources:') and line.removeprefix('Sources:').strip()
        for line in body.splitlines())


def valid_selector(index):
    # Assert the documented table bindings, not language inference.
    if not any(target == 'base.md' for _, target in LINK.findall(index.split('|', 1)[0])):
        return False
    rows = {}
    for line in index.splitlines():
        if not line.startswith('|'):
            continue
        cells = [cell.strip() for cell in line.strip('|').split('|')]
        if cells[0] in SELECTOR_ROWS:
            if len(cells) != 3 or cells[0] in rows:
                return False
            if cells[0] == 'Unresolved `.h`' and cells[1] != 'UNKNOWN':
                return False
            rows[cells[0]] = (LINK.findall(cells[1]), LINK.findall(cells[2]))
    return rows == SELECTOR_ROWS


def has_instruction(path, heading, destination, fragment, duties):
    if not path.is_file() or not destination.is_file():
        return False
    for block in re.split(r'\n[ \t]*\n|\n(?=[ \t]+- )', section(path.read_text(), heading)):
        text = ' '.join(block.split())
        visible = LINK.sub(r'\1', text)
        if (not re.search(rf'(?:^|(?<=[.!?]) ){re.escape(duties[0])}', visible)
                or not all(duty in visible for duty in duties[1:])):
            continue
        for _, link in LINK.findall(text):
            target, _, anchor = link.partition('#')
            if anchor == fragment and (path.parent / target).resolve() == destination.resolve():
                return True
    return False


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(root):
    """Check bounded local documents, inventory and provenance, without following external URLs."""
    root = Path(root).resolve()
    issues = []
    actual = {p.relative_to(root).as_posix() for p in (root / BASE).rglob('*')
              if p.is_file() or p.is_symlink()}
    if actual != EXPECTED:
        issues.append('inventory')
    documents = {}
    for name in sorted(EXPECTED):
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
            issues.append('unsafe-or-missing:' + name)
            continue
        limit = 8192 if Path(name).name in {'base.md', 'index.md'} else (
            10240 if '/frameworks/' in name else 12288)
        if not 0 < path.stat().st_size <= limit:
            issues.append('budget:' + name)
            continue
        documents[name.removeprefix(BASE)] = path.read_text()
        for _, raw in LINK.findall(documents[name.removeprefix(BASE)]):
            target = unquote(raw.split('#', 1)[0])
            if not target or target.startswith(('https://', 'mailto:')):
                continue
            dest = path.parent / target
            if (Path(target).is_absolute() or ':' in target or '\\' in target or
                    not dest.resolve().is_relative_to(root) or not dest.is_file()):
                issues.append('link:' + name)
    issues.extend(validate_structure(root, documents))
    try:
        origins = json.loads((root / ORIGINS).read_text())
        rows = origins['records']
        if origins['schema_version'] != 1 or not isinstance(rows, list):
            raise ValueError('schema')
        destinations = [r['destination'] for r in rows]
        if len(destinations) != len(EXPECTED) or set(destinations) != EXPECTED:
            issues.append('origins-inventory')
        for row in rows:
            name = row['destination']
            if name not in EXPECTED:
                continue
            path = root / name
            if not path.is_file() or row['sha256'] != digest(path):
                issues.append('origin-digest:' + name)
            if row['origin_kind'] != 'owner-authored' or not row['conceptual_sources'] or not row['adaptation_notes']:
                issues.append('origin-fields:' + name)
        manifest = json.loads((root / 'release-manifest.json').read_text())['files']
        for name in sorted(EXPECTED | {ORIGINS, TEST, PROMPT}):
            matches = [r for r in manifest if r['path'] == name]
            component = 'skills' if name in EXPECTED else 'core'
            if (len(matches) != 1 or matches[0]['component'] != component or
                    not (root / name).is_file() or matches[0]['sha256'] != digest(root / name)):
                issues.append('manifest:' + name)
    except (OSError, ValueError, KeyError, TypeError):
        issues.append('metadata')
    return issues


class LanguageReferencesTests(unittest.TestCase):
    def test_review_exemptions_and_holds(self):
        fix = section((ROOT / FINAL_HANDOFF).read_text(), 'Fix round')
        self.assertIn(
            'Flag missing or incomplete coder reports or writer answers to advice once. Neither delays '
            'review or delivery if the reviewer independently checks applicable rules and findings '
            'against the final snapshot and cites equivalent evidence. Keep unresolved advice visible. '
            'Block affected work for missing required checks, proof, independent verdicts, '
            'authority or decisions, requirement failures or adopted rule violations. '
            'Preserve stricter project gates.', ' '.join(fix.split()))
        self.assertNotIn('Missing or inadequate dispositions keep review open', ' '.join(fix.split()))

    def test_fix_round_responsibilities(self):
        fix = section((ROOT / FINAL_HANDOFF).read_text(), 'Fix round')
        final = section((ROOT / FINAL_HANDOFF).read_text(), 'Final-review coverage and ADR decisions')
        self.assertIn(FINAL_FIXTURE, ' '.join(final.split()))
        self.assertIn('Writers record fixes or explain rejections.', fix)
        self.assertIn('Reviewers verify fixes on the new diff, check rejection reasons and evidence, '
                      'and explain N/A.', ' '.join(fix.split()))

    def test_blocking_findings_route(self):
        lifecycle = (ROOT / 'ai-factory/feature-lifecycle.md').read_text()
        review = section(lifecycle, '8. Independent review')
        gate = next(line for line in review.splitlines() if line.startswith('- **Gate → next:**'))
        self.assertIn('no open blocking findings', gate)
        self.assertIn('Apply the [fix round](review-handoff.md#fix-round). '
                      'Next 9 for any open blocking finding, otherwise 10.', gate)
        fixes = section(lifecycle, '9. Fixes and repeated gate')
        self.assertIn('- **Input / when:** open blocking findings.', fixes)
        self.assertIn('- **Result:** each blocking finding → fix+verification or evidenced '
                      'disagreement/accepted owner decision; no unconditional execution of advice.', fixes)

    def test_repository_inventory_links_origins_and_packaging(self):
        self.maxDiff = None
        self.assertEqual([], validate(ROOT))


class StructuralNegativeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in EXPECTED | {TEST}:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture\n')
        # Minimal valid inheritance plus a legitimate backlink and shared heading.
        (self.root / BASE / 'index.md').write_text(SELECTOR_FIXTURE)
        (self.root / BASE / 'base.md').write_text('\n'.join(
            f'## {rule} Example\n\n' + (SHORT_RULE if rule == 'R3' else f'Parent guidance for {rule}.')
            + f'\n\n{PARENT_SOURCE_FIXTURE}\n'
            for rule in IDS))
        for name, parent in PARENTS.items():
            rows = '- R1: as base\n' if name not in LANGUAGES else ''.join(
                f'- {rule}: as base\n' for rule in IDS)
            if name == 'typescript.md':
                rows = rows.replace('R1: as base', 'R1: Await rejected fetches.')
            (self.root / BASE / name).write_text(f'# Example\n\nExtends: [parent]({parent})\n\n'
                                                 f'## Base rules\n\n{rows}')
        self.append(BASE + 'typescript.md', f'\n## Contract\n\n{TS_CONTRACT}\n')
        self.append(BASE + 'frameworks/react.md',
                    '\n## Contract\n\n[index](../index.md)\n\n'
                    'Sources: [Example][example].\n\n[example]: https://example.invalid\n')
        self.append(BASE + 'typescript.md', '\nSources: [Example][example].\n'
                    '\n[example]: https://example.invalid\n')
        for name in {PROMPT, MODELS, *(name for name, _, _ in ROUTES)}:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).touch()
        (self.root / PROMPT).write_text('version 5\n\n' + ''.join(f'- {rule}: Inspect it.\n' for rule in IDS + DESIGN_IDS)
            + '\n' + PRECEDENCE + '\n' + REPORT + '\nA self-report is not verification.\n')
        (self.root / MODELS).write_text(f'### {LAUNCH}\n\n{LAUNCH_FIXTURE}\n')
        for name, heading, _ in ROUTES:
            paragraph = {
                'Model roles and CRG': 'Use the [launch instructions](models.md#route-and-fallback-at-launch) '
                                       'for every coder brief and report.',
                'Fix round': 'Follow the [coder launch instructions](models.md#route-and-fallback-at-launch) '
                             'for every fresh writer and retry.',
                'Final-review coverage and ADR decisions': FINAL_FIXTURE,
                'Steps': '   - ' + TICKET_FIXTURE,
            }[heading]
            prefix = '' if heading == 'Steps' else 'Keep the assigned reviewer. '
            self.append(name, f'\n## {heading}\n\n{prefix}{paragraph}\n')
        self.origins = dict(schema_version=1, records=[dict(destination=n,
            sha256=digest(self.root / n), origin_kind='owner-authored',
            conceptual_sources=[dict(path='synthetic')], adaptation_notes='Synthetic fixture')
            for n in sorted(EXPECTED)])
        self.save()

    def append(self, name, extra):
        path = self.root / name
        path.write_text(path.read_text() + extra)

    def assert_mutation(self, name, old, new, expected):
        path = self.root / name
        original = path.read_text()
        self.assertIn(old, original)
        try:
            path.write_text(original.replace(old, new, 1))
            self.save()
            self.assertEqual(expected, validate(self.root))
        finally:
            path.write_text(original)
            self.save()

    def test_wrong_parent_and_multiple_parents(self):
        name = 'frameworks/react.md'
        for replacement in ('Extends: [Go](../go.md)',
                            'Extends: [TS](../typescript.md)\nExtends: [Go](../go.md)'):
            with self.subTest(replacement=replacement):
                self.assert_mutation(BASE + name, 'Extends: [parent](../typescript.md)', replacement,
                                     ['parent:' + name])

    def test_base_cannot_extend_and_index_covers_each_route(self):
        self.assert_mutation(BASE + 'base.md', '## R1 Example', 'Extends: [Go](go.md)\n\n## R1 Example',
                             ['base-rules'])
        self.assert_mutation(BASE + 'index.md', '[base.md](base.md)', '[base.md](go.md)', ['selector-targets'])

    def test_selector_rejects_swapped_links_and_forced_header_selection(self):
        for first, second in (('java.md', 'go.md'), ('go.md', 'c.md'),
                              ('frameworks/react.md', 'frameworks/laravel.md')):
            with self.subTest(first=first, second=second):
                swapped = re.sub(r'(?<=\()(' + '|'.join(map(re.escape, (first, second))) + r')(?=\))',
                                 lambda m: second if m[1] == first else first, SELECTOR_FIXTURE)
                self.assert_mutation(BASE + 'index.md', SELECTOR_FIXTURE, swapped, ['selector-targets'])
        for old, new in (('[C](c.md) and [C++](cpp.md)', '[C](c.md) and [C++](c.md)'),
                         ('| Unresolved `.h` | UNKNOWN |', '| Unresolved `.h` | [C](c.md) |'),
                         ('| Unresolved `.h` | UNKNOWN |', '| Unresolved `.h` | C only |')):
            with self.subTest(new=new):
                self.assert_mutation(BASE + 'index.md', old, new, ['selector-targets'])

    def test_child_rows_require_distinct_nonempty_deltas(self):
        for replacement in ('R6', '- R2: as base', '- R6:   '):
            with self.subTest(replacement=replacement):
                self.assert_mutation(BASE + 'java.md', '- R6: as base', replacement,
                                     ['child-rules:java.md'])

    def test_base_headings_and_unknown_framework_reference(self):
        for replacement in ('## R3 Duplicate', '## Unnumbered'):
            with self.subTest(replacement=replacement):
                self.assert_mutation(BASE + 'base.md', '## R1 Example', replacement, ['base-rules'])
        self.assert_mutation(BASE + 'frameworks/react.md', '[index]', 'See R11. [index]',
                             ['unknown-rule:frameworks/react.md'])

    def test_base_rule_requires_prose(self):
        name = BASE + 'base.md'
        url = 'https://example.invalid/npr'
        self.append(name, f'\n[npr]: {url}\n')
        for body in ('', '[NPR][npr]', f'[NPR]({url})', '  ### Test coverage'):
            with self.subTest(body=body):
                self.assert_mutation(name, 'Parent guidance for R6.', body, ['base-rules'])
        self.assert_mutation(name, 'Parent guidance for R6.',
                             f'Derive tests from the requirements in [NPR]({url}).', [])

    def test_base_rule_requires_source_line(self):
        self.assert_mutation(BASE + 'base.md', f'Parent guidance for R6.\n\n{PARENT_SOURCE_FIXTURE}\n',
                             'Parent guidance for R6.\n', ['base-rules'])

    def test_copied_rules_from_base_and_direct_parent(self):
        for name, rule, copied in (
                ('go.md', 'R3', SHORT_RULE),
                ('go.md', 'R3', f'[{SHORT_RULE[:-1]}](https://example.invalid/rule).'),
                ('cpp.md', 'R3', SHORT_RULE),
                ('frameworks/react.md', 'R1', TS_CONTRACT),
                ('go.md', 'R3', 'A concern. ' + SHORT_RULE.replace('one ', 'one\n  ')),
                ('frameworks/react.md', 'R1', 'Await rejected fetches.'),
                ('frameworks/react.md', 'R1', SHORT_RULE)):
            with self.subTest(name=name, copied=copied):
                self.assert_mutation(BASE + name, f'- {rule}: as base', f'- {rule}: {copied}',
                                     ['copied-rule:' + name])

    def test_copied_rule_with_inline_link_survives_reflow(self):
        parent = self.root / BASE / 'base.md'
        parent.write_text(parent.read_text().replace(
            SHORT_RULE, SHORT_RULE + ' Give retry chains a shared limit and backoff.'))
        for label in ('retry chains', 'retry\nchains'):
            with self.subTest(label=label):
                self.assert_mutation(BASE + 'go.md', '- R10: as base\n',
                                     f'- R10: as base\n\nGive [{label}](https://example.invalid) '
                                     'a shared limit and backoff.\n', ['copied-rule:go.md'])

    def test_parent_bibliography_entry_and_inline_title_citation_are_allowed(self):
        url = 'https://example.invalid/npr'
        bibliography = f'\n## Primary sources\n\n- [NASA NPR 7150.2D][npr].\n\n[npr]: {url}\n'
        self.append(BASE + 'base.md', bibliography)
        for citation in (bibliography, f'\nSee [NASA NPR 7150.2D]({url}) for the applicable revision.\n'):
            with self.subTest(citation=citation):
                self.assert_mutation(BASE + 'go.md', '- R10: as base\n', '- R10: as base\n' + citation, [])

    def test_override_reason_must_be_nonblank_on_same_line(self):
        for delta in (' Override —', ' Override —\t', ' Override —\u00a0',
                      ' Override —\n  Protocol forbids retries',
                      '\u00a0Override —\u00a0', ' Override\u00a0—\u00a0'):
            with self.subTest(delta=delta):
                self.assert_mutation(BASE + 'shell.md', '- R3: as base', '- R3:' + delta,
                                     ['override-reason:shell.md'])
        self.assert_mutation(BASE + 'shell.md', '- R3: as base',
                             '- R3: Override — Protocol forbids retries', [])

    def test_base_budget_boundary(self):
        path = self.root / BASE / 'base.md'
        original = path.read_bytes()
        for limit in (8192, 8193):
            with self.subTest(limit=limit):
                path.write_bytes(original.ljust(limit, b' '))
                self.save()
                self.assertEqual([] if limit == 8192 else ['budget:' + BASE + 'base.md',
                                 'base-rules'], validate(self.root))

    def test_prompt_version_order_and_report_contract(self):
        for old, new in (('version 5', 'version 4'), ('- R3: Inspect it.', '- R5: Inspect it.'),
                         ('- D3: Inspect it.\n', ''), ('- D4: Inspect it.', '- D4: '),
                         ('- D2: Inspect it.\n- D3: Inspect it.', '- D3: Inspect it.\n- D2: Inspect it.'),
                         (PRECEDENCE, ''), ('never as done', ''), ('NOT_TESTED', 'unchecked'),
                         ('D2 reuse or why nothing fit', ''), ('skips and results per property', ''),
                         ('D7 before and after figures', '')):
            with self.subTest(old=old):
                self.assert_mutation(PROMPT, old, new, ['coder-prompt'])

    def test_operational_launch_and_route_links(self):
        self.assertEqual([], validate(self.root))
        for clause in ('the resolved managed-kit path to ', 'requires the coder to read it, and ',
                       'and names where to return the coder report.',
                       DELIVERY_SENTENCE + ' ',
                       'If the change is complete, ask once for a missing or incomplete report and proceed to [review](review-handoff.md#fix-round).'):
            with self.subTest(clause=clause):
                self.assert_mutation(MODELS, clause, '', ['coder-launch'])
        historical = ('The old coder brief asked the writer to read '
                      '[prompts/coder.md](../prompts/coder.md) version 5 and return a coder report.')
        launch_tail = (
            'and names where to return the coder report. '
            f'{DELIVERY_SENTENCE} If the change is complete, ask once for a missing or incomplete report and proceed to [review](review-handoff.md#fix-round).'
        )
        historical_tail = launch_tail.replace('and names', 'The dispatcher names', 1)
        for label, filename, old, new, issues in (
            ('historical launch', MODELS, LAUNCH_FIXTURE, historical, ['coder-launch']),
            ('historical delivery', MODELS, DELIVERY_SENTENCE,
             f'The retired rule said “{DELIVERY_SENTENCE}”', ['coder-launch']),
            ('quoted historical tail', MODELS, launch_tail,
             f'and quotes the retired rule “{historical_tail}”', ['coder-launch']),
            ('parenthesized historical tail', MODELS, launch_tail,
             f'(Formerly: {historical_tail})', ['coder-launch']),
            ('wrong version', MODELS, 'version 5', 'version 4', ['coder-launch']),
            ('wrong path', MODELS, '../prompts/coder.md', 'coder.md', ['coder-launch']),
            ('reflow', MODELS, 'coder report', 'coder\nreport', []),
            ('exception IDs', PROMPT, ' by ID', '', ['coder-prompt']),
            ('current diff', FINAL_HANDOFF, 'against the current diff and ', '',
             ['coder-route:Final-review coverage and ADR decisions']),
            ('historical ticket', IMPLEMENT_SPEC, TICKET_FIXTURE,
             TICKET_FIXTURE.replace('receives a coder brief under', 'previously received a coder brief under'),
             ['coder-route:Steps']),
        ):
            with self.subTest(label=label):
                self.assert_mutation(filename, old, new, issues)
        for name, heading, _ in ROUTES:
            anchor = '#route-and-fallback-at-launch'
            paragraph = section((self.root / name).read_text(), heading).strip()
            with self.subTest(heading=heading):
                self.assert_mutation(name, paragraph, paragraph.replace(anchor, '#history'),
                                     ['coder-route:' + heading])

    def test_new_children_contract_and_budgets(self):
        self.assert_mutation(BASE + 'c.md', '- R7: as base\n', '', ['child-rules:c.md'])
        for name in ('c.md', 'cpp.md', 'shell.md', 'sql.md'):
            with self.subTest(name=name):
                self.assert_mutation(BASE + name, 'Extends: [parent](base.md)', 'Extends: [parent](go.md)',
                                     ['parent:' + name])
                path = self.root / BASE / name
                original = path.read_bytes()
                try:
                    path.write_bytes(original.ljust(12288, b' '))
                    self.save()
                    self.assertEqual([], validate(self.root))
                    path.write_bytes(original.ljust(12289, b' '))
                    self.save()
                    self.assertIn('budget:' + BASE + name, validate(self.root))
                finally:
                    path.write_bytes(original)
                    self.save()

    def test_missing_coder_prompt(self):
        (self.root / PROMPT).unlink()
        self.save()
        self.assertEqual(['coder-prompt', 'coder-launch', 'manifest:' + PROMPT], validate(self.root))

    def save(self):
        for row in self.origins['records']:
            if row['destination'] in EXPECTED:
                current = self.root / row['destination']
                if current.is_file():
                    row['sha256'] = digest(current)

        path = self.root / ORIGINS
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.origins))
        files = [dict(path=n, sha256=digest(self.root / n),
                      component='skills' if n in EXPECTED else 'core')
                 for n in sorted(EXPECTED | {ORIGINS, TEST, PROMPT}) if (self.root / n).is_file()]
        (self.root / 'release-manifest.json').write_text(json.dumps(dict(files=files)))

    def test_all_framework_links_and_backlink_are_valid(self):
        self.assertEqual([], validate(self.root))

    def test_removed_target(self):
        (self.root / BASE / 'php.md').unlink()
        self.assertIn('inventory', validate(self.root))

    def test_escaping_link(self):
        (self.root / BASE / 'php.md').write_text('[bad](../../../../../../outside.md)')
        self.assertIn('link:' + BASE + 'php.md', validate(self.root))

    def test_absolute_link(self):
        (self.root / BASE / 'php.md').write_text('[bad](/etc/passwd)')
        self.assertIn('link:' + BASE + 'php.md', validate(self.root))

    def test_missing_origin(self):
        self.origins['records'].pop()
        self.save()
        self.assertIn('origins-inventory', validate(self.root))

    def test_duplicate_origin(self):
        self.origins['records'].append(copy.deepcopy(self.origins['records'][0]))
        self.save()
        self.assertIn('origins-inventory', validate(self.root))

    def test_wrong_origin_digest(self):
        row = self.origins['records'][0]
        row['sha256'] = '0' * 64
        (self.root / ORIGINS).write_text(json.dumps(self.origins))
        self.assertIn('origin-digest:' + row['destination'], validate(self.root))

    def test_extra_unrecorded_payload(self):
        (self.root / BASE / 'extra.md').write_text('not recorded')
        self.assertIn('inventory', validate(self.root))

    def test_oversize_document(self):
        (self.root / BASE / 'go.md').write_bytes(b'x' * 12289)
        self.assertIn('budget:' + BASE + 'go.md', validate(self.root))

    def test_wrong_component(self):
        path = self.root / 'release-manifest.json'
        m = json.loads(path.read_text())
        next(r for r in m['files'] if r['path'] == ORIGINS)['component'] = 'skills'
        path.write_text(json.dumps(m))
        self.assertIn('manifest:' + ORIGINS, validate(self.root))

    def test_unknown_origin_kind(self):
        row = self.origins['records'][0]
        row['origin_kind'] = 'upstream-copy'
        self.save()
        self.assertIn('origin-fields:' + row['destination'], validate(self.root))

    def test_empty_document(self):
        (self.root / BASE / 'go.md').write_bytes(b'')
        self.assertIn('budget:' + BASE + 'go.md', validate(self.root))

    def test_index_and_framework_budgets(self):
        for name, limit in [('index.md', 8192), ('frameworks/react.md', 10240)]:
            with self.subTest(name=name):
                (self.root / BASE / name).write_bytes(b'x' * (limit + 1))
                self.assertIn('budget:' + BASE + name, validate(self.root))

    def test_missing_file_reports_unsafe_and_manifest(self):
        name = BASE + 'go.md'
        (self.root / name).unlink()
        try:
            issues = validate(self.root)
        except Exception as exc:
            self.fail('Missing document must return issues, not raise ' + type(exc).__name__)
        self.assertIn('unsafe-or-missing:' + name, issues)
        self.assertIn('manifest:' + name, issues)

    def test_symlink_to_internal_file_rejected(self):
        name = BASE + 'go.md'
        target = self.root / 'target.md'
        target.write_text('fixture\n')
        (self.root / name).unlink()
        (self.root / name).symlink_to(target)
        self.assertIn('unsafe-or-missing:' + name, validate(self.root))

    def test_parent_symlink_escape_rejected(self):
        with tempfile.TemporaryDirectory() as external:
            parent = self.root / BASE / 'frameworks'
            for p in parent.iterdir():
                Path(external, p.name).write_bytes(p.read_bytes())
                p.unlink()
            parent.rmdir()
            parent.symlink_to(external, target_is_directory=True)
            self.assertIn('unsafe-or-missing:' + BASE + 'frameworks/react.md', validate(self.root))

    def test_absolute_internal_link_rejected(self):
        path = self.root / BASE / 'go.md'
        path.write_text('[absolute](' + str(self.root / BASE / 'php.md') + ')')
        self.assertIn('link:' + BASE + 'go.md', validate(self.root))

    def test_encoded_escape_link_rejected(self):
        (self.root / BASE / 'go.md').write_text('[bad](%2Fetc%2Fpasswd)')
        self.assertIn('link:' + BASE + 'go.md', validate(self.root))

    def test_special_local_link_names_rejected(self):
        for target in ['foo:bar.md', 'foo\\bar.md']:
            with self.subTest(target=target):
                (self.root / BASE / target).write_text('fixture')
                (self.root / BASE / 'go.md').write_text('[bad](' + target + ')')
                self.assertIn('link:' + BASE + 'go.md', validate(self.root))

    def test_missing_local_link_rejected(self):
        (self.root / BASE / 'go.md').write_text('[bad](absent.md)')
        self.assertIn('link:' + BASE + 'go.md', validate(self.root))

    def test_fragment_and_external_links_are_navigation(self):
        self.append(BASE + 'go.md', '\n[section](#section) [remote](https://example.invalid/doc) [mail](mailto:review@example.invalid)\n')
        self.save()
        self.assertEqual([], validate(self.root))

    def test_schema_version_rejected(self):
        self.origins['schema_version'] = 2
        self.save()
        self.assertIn('metadata', validate(self.root))

    def test_records_type_rejected(self):
        self.origins['records'] = {}
        self.save()
        self.assertIn('metadata', validate(self.root))

    def test_missing_metadata_rejected(self):
        (self.root / ORIGINS).unlink()
        self.assertIn('metadata', validate(self.root))

    def test_malformed_metadata_rejected(self):
        (self.root / ORIGINS).write_text('{')
        self.assertIn('metadata', validate(self.root))

    def test_origin_missing_source_or_notes_rejected(self):
        row = self.origins['records'][0]
        for key, empty in [('conceptual_sources', []), ('adaptation_notes', '')]:
            with self.subTest(key=key):
                original = row[key]
                row[key] = empty
                self.save()
                self.assertIn('origin-fields:' + row['destination'], validate(self.root))
                row[key] = original

    def test_manifest_duplicate_missing_and_hash(self):
        path = self.root / 'release-manifest.json'
        original = json.loads(path.read_text())
        name = ORIGINS
        for defect in ['duplicate', 'missing', 'hash']:
            with self.subTest(defect=defect):
                m = copy.deepcopy(original)
                row = next(r for r in m['files'] if r['path'] == name)
                if defect == 'duplicate':
                    m['files'].append(copy.deepcopy(row))
                elif defect == 'missing':
                    m['files'].remove(row)
                else:
                    row['sha256'] = '0' * 64
                path.write_text(json.dumps(m))
                try:
                    issues = validate(self.root)
                except Exception as exc:
                    self.fail('Manifest validation must return issues, not raise ' + type(exc).__name__)
                self.assertIn('manifest:' + name, issues)

    def test_relative_link_to_existing_external_file(self):
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / 'outside.md'
            target.write_text('outside')
            path = self.root / BASE / 'go.md'
            path.write_text('[bad](' + os.path.relpath(target, path.parent) + ')')
            self.assertIn('link:' + BASE + 'go.md', validate(self.root))

    def test_encoded_internal_link_resolves(self):
        target = self.root / 'with space.md'
        target.write_text('fixture')
        self.append(BASE + 'go.md', '\n[valid](../../../../../with%20space.md)\n')
        self.save()
        self.assertEqual([], validate(self.root))

    def test_unknown_origin_is_not_resolved(self):
        self.origins['records'][0]['destination'] = '../untrusted.md'
        self.save()
        self.assertEqual(['origins-inventory'], validate(self.root))


if __name__ == '__main__':
    unittest.main()
