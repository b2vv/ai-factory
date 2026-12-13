"""Check the documentation validation contract and the packaged rule corpus."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

from package_view import package_root


ROOT = Path(__file__).resolve().parents[2]
SKILL = 'skills/utils/doc-validation/SKILL.md'
REFERENCE = 'skills/utils/doc-validation/references/corpus-scan.md'


def flat(path):
    return ' '.join(path.read_text().split())


class DocValidationCollectionTests(unittest.TestCase):
    def test_single_document_contract(self):
        skill = flat(ROOT / SKILL)
        self.assertRegex(skill, r'name: doc-validation description: .+Use when')
        entry, single = skill.split('## One document against code', 1)
        self.assertRegex(entry, r'Read .*corpus-scan\.md\) only when .*report-only corpus branch')
        self.assertIn('for the full corpus instructions', entry)
        self.assertRegex(single, r'^ Provide the document path and code root\. Choose \*\*report-only\*\* \(default\) or \*\*apply\*\*')
        self.assertIn('Use a read-only walkthrough by default. Commands with effects require separate '
                      'authorization and an isolated copy.', single)
        self.assertIn('Code establishes current behaviour. Cite the governing accepted decision separately. '
                      'Keep accepted ADRs and owner rules authoritative.', single)
        for phrase in ('Dead references', 'Freshness', 'Load-bearing claims', 'Scenario stress',
                       'Synthetic-task replay', 'Glossary conflicts', 'run the lanes in parallel',
                       'adversarial counter-claim', 'TRUE, FALSE or UNVERIFIABLE',
                       'staged, unstaged and relevant untracked', 'read-only walkthrough',
                       'separate authorization and an isolated copy', 'UNVERIFIED with a reason',
                       'Edit only the selected document', 'Breakglass', 'stop and ask the owner',
                       'Re-run the lanes on changed parts', 'One apply pass', 'coverage and residuals'):
            self.assertIn(phrase, skill)
        self.assertRegex(skill, r'One apply pass, then return .* to the owner')

    def test_corpus_contract_and_router(self):
        reference = flat(ROOT / REFERENCE)
        self.assertIn('Cite the accepted decision separately and preserve its authority.', reference)
        for phrase in ('Duplication without a single owner', 'Contradictions', 'Terminology drift',
                       'Broken cross-links and unreferenced documents', 'Scope qualifications',
                       'before a release', 'after a rule-document change', 'when an index changes',
                       'two documents begin describing one topic', 'report-only',
                       'code establishes current behaviour', 'accepted decision separately',
                       'implementation drift or unresolved policy', 'even when the mechanical check is clean'):
            self.assertIn(phrase, reference)
        router = (ROOT / 'skills/plan/ask-factory/SKILL.md').read_text()
        self.assertRegex(router, r'(?m)^- \*\*`/doc-validation`\*\*.*existing document.*corpus')

    def test_review_gate_requires_semantics_even_after_reuse(self):
        report = flat(ROOT / 'ai-factory/review-handoff.md')
        self.assertRegex(report, r'adds, changes, removes or renames.*scan the changed documents against their neighbours')
        self.assertRegex(report, r'The corpus scan is required and report-only')
        self.assertIn('Either route may reuse equivalent same-snapshot test-suite mechanical evidence. '
                      'Perform the required semantic reading for the review. '
                      'Missing required scan evidence stays UNRESOLVED.', report)
        for phrase in ('changed documents', 'neighbours', 'command and exit code', 'semantic verdict'):
            self.assertIn(phrase, report)

    def test_kit_review_with_only_adr_mapping_and_older_install(self):
        report = flat(ROOT / 'ai-factory/review-handoff.md')
        _, routes = report.split('**Kit review.** ', 1)
        kit, _ = routes.split('**Connected project review.** ', 1)
        self.assertTrue(kit.startswith("Use the candidate package's `tools/doc_checks.py` and "
                                       '[corpus scan reference](../skills/utils/doc-validation/references/corpus-scan.md) '
                                       'even if only an ADR directory is mapped.'))
        self.assertIn('In the candidate package run `python3 -I tools/doc_checks.py --root . '
                      '--scope ai-factory --scope rules --scope docs --index README.md` '
                      'plus an explicit `--index` for every packaged `SKILL.md`.', kit)
        self.assertIn('Read changed tracked `AGENTS.md` semantically too.', kit)
        self.assertIn('If the candidate package lacks the helper or reference, mark the scan UNRESOLVED.', kit)
        self.assertNotIn('installation', kit)

    def test_connected_review_with_older_install(self):
        report = flat(ROOT / 'ai-factory/review-handoff.md')
        _, tail = report.split('**Connected project review.** ', 1)
        connected, shared = tail.split('Either route', 1)
        self.assertIn("Run the installed kit's `tools/doc_checks.py` with `python3 -I` and the reviewed "
                      'project as `--root`, passing its mapped `adr` and `rules` directories as `--scope`. '
                      "Use the installed skill's corpus scan reference.", connected)
        self.assertIn('If a required mapping is missing or the installed kit lacks the helper or skill '
                      '(including an older or core-only install), mark this scan UNRESOLVED.', connected)
        self.assertNotIn('installation', shared.split('The reviewer explicitly records', 1)[0])

    def test_package_exports_skill_and_components(self):
        package = package_root(ROOT)
        additions = {row['destination'] for row in
                     json.loads((package / 'provenance/authorized-additions.json').read_text())['files']}
        registry = {row['id']: row for row in
                    json.loads((package / 'provenance/skill-registry.json').read_text())['skills']}
        manifest = {row['path']: row['component'] for row in
                    json.loads((package / 'release-manifest.json').read_text())['files']}
        self.assertEqual(registry['doc-validation']['path'], SKILL)
        self.assertEqual(registry['doc-validation']['provenance'], 'authorized-additions.json')
        for name in (SKILL, REFERENCE):
            self.assertIn(name, additions)
            self.assertEqual(manifest[name], 'skills')
            self.assertTrue((package / name).is_file())
        for name in ('docs/adr/README.md', 'tools/doc_checks.py', 'tests/projects/test_doc_checks.py',
                     'tests/collection/test_doc_validation.py'):
            self.assertEqual(manifest[name], 'core')
            self.assertTrue((package / name).is_file())

    def test_packaged_rule_documents_have_no_findings(self):
        package = package_root(ROOT)
        args = [sys.executable, '-I', str(package / 'tools/doc_checks.py'), '--root', str(package),
                '--scope', 'ai-factory', '--scope', 'rules', '--scope', 'docs', '--index', 'README.md']
        for skill in sorted((package / 'skills').rglob('SKILL.md')):
            args.extend(('--index', skill.relative_to(package).as_posix()))
        result = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
