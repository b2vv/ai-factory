"""Check the staged audit at each point where the reader needs it."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL = 'skills/bug-audit/SKILL.md'
SEARCH = 'skills/bug-audit/references/search-list.md'
TEMPLATE = 'skills/bug-audit/references/audit-template.md'
ROUTER = 'skills/plan/ask-factory/SKILL.md'


def section(path, heading):
    body = (ROOT / path).read_text().split('## ' + heading + '\n', 1)[1]
    return ' '.join(body.split('\n## ', 1)[0].split())


class BugAudit(unittest.TestCase):
    def anchors(self, body, *terms):
        for term in terms:
            with self.subTest(condition=term):
                self.assertIn(term, body)

    def test_route(self):
        line = next(line for line in section(ROUTER, 'On-ramps').split('- **')
                    if '`/bug-audit`' in line)
        self.anchors(line, 'Find unknown bugs', 'across a project or a large part')
        intro = (ROOT / SKILL).read_text().split('## ', 1)[0]
        self.anchors(intro, 'name: bug-audit', 'owner asks', 'across a project or a large part',
                     'known bug to diagnosing-bugs', 'diff to code-review',
                     'visual faults to ui-audit', 'interface review to interface-review',
                     'Leave the project untouched', 'only authorized isolated checks',
                     'only the audit record and agent notes')

    def test_map(self):
        self.anchors(section(SKILL, 'Map'), 'Freeze the commit', 'include and exclude',
                     'sources of truth', 'exact scope of each accepted limit',
                     'trigger to its result', 'data from origin to use',
                     'one reader can read it all', 'Assign each link between areas',
                     'list it as unexamined', 'Show the owner the map', 'order by harm',
                     'agent count', 'one area first', 'decide from the results',
                     'Wait for the owner to choose')

    def test_search(self):
        self.anchors(section(SKILL, 'Search'), 'one fresh reader per chosen area',
                     'at most three at once', 'references/search-list.md',
                     'same [search list]', 'Keep every line', 'cannot apply', 'give the reason',
                     'project risks', 'language references', 'languages/index.md',
                     'files and cases read', 'found, clean or not checked', 'clean only after reading the whole case',
                     'List every unread file and case', 'partial return covers only what the reader read',
                     'place, steps, effect',
                     'expected behavior', 'Cite its source', 'Without a source',
                     'keep the finding as unclear')

    def test_search_examples(self):
        heading, _, body = (ROOT / SEARCH).read_text().partition('\n')
        self.assertEqual(heading, '# Search list')
        self.assertIn('Example. A read-only user can replace a value.', body)
        lines = body.split('\n#', 1)[0].splitlines()
        checks = {
            'Decision': 'latest decision', 'Design': 'follow the design',
            'Contract': 'match the promise', 'Siblings': '#closing-check',
            'Units': 'units agree', 'Limits': 'both ends', 'Rounding': 'precision drop',
            'Time': 'clock and the boundary', 'Empty': 'empty input', 'Absent': 'missing value',
            'Late': 'delayed result', 'Failure': 'error to the caller',
            'Partial success': 'what survives', 'Repeat': 'same input twice',
            'Races': 'order of competing steps', 'Roles': 'who may act',
            'Duplicate calculation': 'Compare both results', 'After change': 'dependent state',
            'After removal': 'remaining references',
        }
        for topic, check in checks.items():
            with self.subTest(topic=topic):
                line, = [s for s in lines if s.startswith('- ' + topic + '. ')]
                self.assertIn(check, line.partition('Example.')[0])
                self.assertRegex(line, r'[.?] Example\. \S[^.]{5,85}\.$')

    def test_proof(self):
        body = section(SKILL, 'Check and report')
        contract = '[Reviewer contract](../../ai-factory/review-handoff.md#reviewer-contract)'
        proof, stop, fix = body.partition('Stop.')
        self.assertTrue(stop)
        self.assertIn('one other fresh agent for the ' + contract, proof)
        self.assertIn('Use the [closing check](../../ai-factory/review-handoff.md#closing-check) '
                      'to close the fix against that text', fix)
        self.anchors(proof, 'closes the audit and checks the findings', 'no extra reviewer',
                     'save its own rows', 'only the owner’s scope', 'map and sources for the first pass', 'Only then open the findings',
                     'try to disprove each', 'same path', 'same input', 'same state',
                     'different input leaves the finding unclear', 'confirmed by a run',
                     'confirmed in code only', 'disproved, unclear or needs the owner', 'verdict per case with evidence',
                     'keep each distinct case', 'new siblings', 'same check', 'not verified',
                     'confirmed cases by harm', 'then unclear', 'disproved cases', 'unread parts')
        self.anchors(fix, 'owner selects a fix', 'whole finding', 'all affected paths')
        self.assertLess(body.index('own rows'), body.index('Only then open the findings'))

    def test_resume(self):
        self.anchors(section(SKILL, 'Save and resume'), 'coordinator', 'AUDIT.md', 'Save each dispatch',
                     'task record or link it', 'references/audit-template.md',
                     'before each wait', 'after each area', 'interrupted', 'unread',
                     'only when the owner asks', 'only unfinished work', 'newer commit',
                     'reuse an area only', 'its files', 'shared code', 'contracts',
                     'decisions', 'settings are unchanged', 'Search affected areas again',
                     'Recheck links to changed areas', 'If unsure, search again')

    def test_record(self):
        self.anchors(section(TEMPLATE, 'Snapshot'), 'Commit', 'scope', 'sources', 'limits',
                     'areas and links', 'unexamined links', 'Order by harm', 'owner’s choice', 'returned', 'expected',
                     'unread', 'next action')
        self.anchors(section(TEMPLATE, 'Area'), 'trigger', 'result', 'dependencies',
                     'Reader', 'Search line', 'Files read', 'Cases read', 'Outcome', 'Reason', 'unread')
        self.anchors(section(TEMPLATE, 'Finding'), 'place', 'steps', 'effect', 'Expected behavior',
                     'source', 'path', 'input', 'state', 'evidence and verdict')

    def test_portable(self):
        route = next(line for line in (ROOT / ROUTER).read_text().splitlines()
                     if '`/bug-audit`' in line)
        for body in [route, *((ROOT / path).read_text() for path in (SKILL, SEARCH, TEMPLATE))]:
            self.assertNotRegex(body, r'(?i)\b(python|java|rust|typescript|react|django|spring|'
                                      r'angular|node\.js|postgres|docker|shipment|invoice|customer|'
                                      r'warehouse|vehicle|cargo|dashboard|browser|screen|portal)\b')
            self.assertNotRegex(body, r'(?i)\b(require|requires|must use|install|prefer)\s+\S+')

    def test_registration(self):
        registry = json.loads((ROOT / 'provenance/skill-registry.json').read_text())
        rows = [r for r in registry['skills'] if r['name'] == 'bug-audit']
        self.assertEqual(rows, [dict(id='bug-audit', name='bug-audit', path=SKILL,
                                     status='INCLUDED', provenance='authorized-additions.json')])
        manifest = json.loads((ROOT / 'release-manifest.json').read_text())
        components = {r['path']: r['component'] for r in manifest['files']}
        for path in (SKILL, SEARCH, TEMPLATE):
            self.assertEqual(components[path], 'skills')
        self.assertEqual(components['tests/collection/test_bug_audit.py'], 'core')


if __name__ == '__main__':
    unittest.main()
