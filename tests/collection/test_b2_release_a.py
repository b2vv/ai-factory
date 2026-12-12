"""T48 B2 release A: plan claims, the review fix round and ADR codification."""
import hashlib
import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / 'skills/plan/plan-critique/SKILL.md'
TAIL = b'## Clean critic input\n'
TAIL_SHA256 = 'a1375689cfb0758451825da4309de06542f40e2c6157a81da3b1030344367c50'
HISTORICAL_FILES = {'runtime/storage/SESSION-SUMMARIES.md'}
STALE_COUNT = re.compile(
    rb'\b(?:four|4)[\s-]+(?:(?:independent(?:[\s-]+parallel)?|pre-code[\s-]+planning|'
    rb'separate[\s-]+clean-context)[\s-]+)?lens(?:es)?\b',
    re.I,
)


def flat(text):
    return ' '.join(text.split())


class B2ReleaseA(unittest.TestCase):
    def test_claims_are_cited_and_relied_upon_claims_can_block(self):
        text = SKILL.read_text()
        self.assertEqual(5, len(re.findall(r'^\| \*\*.+?\*\* \|', text, re.M)))
        self.assertIn('## 2. Run five lenses in parallel', text)
        self.assertIn('| **Claims** |', text)
        for path in (SKILL, ROOT / 'prompts/plan-critic.md'):
            with self.subTest(path=path.name):
                contract = flat(path.read_text())
                for phrase in ('claim ledger', '`TRUE`', '`FALSE`', '`UNVERIFIABLE`', '`file:line`'):
                    self.assertIn(phrase, contract)
                self.assertIn('A relied-upon `FALSE` claim is blocking.', contract)
                self.assertIn(
                    'A relied-upon `UNVERIFIABLE` claim is blocking until verified or accepted by the owner.',
                    contract,
                )

    def test_portable_claims_completion_resolves_relied_upon_claims(self):
        text = (ROOT / 'adapters/legacy-planning/plan-critique-portable.md').read_text()
        completion = flat(text.partition('## 4. Completion\n')[2])
        self.assertIn(
            '- [ ] The Claims ledger covers every factual claim. Correct each `FALSE` claim the plan relies '
            "on or remove the dependency. Verify each relied-upon `UNVERIFIABLE` claim or obtain the owner's acceptance.",
            completion,
        )

    def test_clean_critic_input_is_the_original_tail(self):
        text = SKILL.read_bytes()
        self.assertEqual(TAIL.rstrip(), re.findall(rb'^## .+$', text, re.M)[-1])
        tail = text[text.index(TAIL):]
        self.assertEqual(TAIL_SHA256, hashlib.sha256(tail).hexdigest())

    def test_no_stale_lens_count_in_tracked_files(self):
        if (ROOT / '.git').exists():
            paths = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')[:-1]
        else:
            # Exported packages have the release inventory in place of a Git index.
            manifest = json.loads((ROOT / 'release-manifest.json').read_text())
            paths = [entry['path'] for entry in manifest['files']]
        _, heading, suffix = SKILL.read_bytes().partition(TAIL)
        tail = heading + suffix
        self.assertEqual(TAIL_SHA256, hashlib.sha256(tail).hexdigest())
        recorded_append = b'"append": ' + json.dumps('\n' + tail.decode()).encode()
        stale = []
        for name in paths:
            path = ROOT / name
            if name in HISTORICAL_FILES or not path.is_file() or path.is_symlink():
                continue
            body = path.read_bytes()
            if path == SKILL:
                body = body.removesuffix(tail)
            elif name == 'provenance/authorized-additions.json':
                body = body.replace(recorded_append, b'', 1)
            if STALE_COUNT.search(body):
                stale.append(name)
        self.assertEqual([], stale)

    def test_review_contract_defines_one_bounded_fix_round(self):
        text = (ROOT / 'ai-factory/review-handoff.md').read_text()
        reviewer = flat(text.split('## Reviewer contract\n', 1)[1].split('\n## ', 1)[0])
        for phrase in ('fix brief', 'fresh writer', 'one automatic fix round',
                       'one bounded retry', 'working file', 'success-criteria commands verbatim',
                       'verdict message names the model and effort'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, reviewer)
        fix_round = reviewer.split('### Fix round ', 1)[1]
        self.assertIn(
            'A writer who fails to return or leaves the brief partly applied does not consume the round.',
            fix_round,
        )
        self.assertIn('Re-review starts only once the delta is complete.', fix_round)

    def test_codification_precedes_final_review_and_owner_decision_precedes_commit(self):
        workflow = flat((ROOT / 'ai-factory/workflow.md').read_text())
        for phrase in ('implementation → codify → final review → owner decision → commit',
                       '`ADR draft <path>`', '`rejected: <reason>`',
                       'pending next action', '`awaiting owner ADR decision: <paths>`', 'holds the commit'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, workflow)
        adr = flat((ROOT / 'skills/arch/domain-modeling/ADR-FORMAT.md').read_text())
        self.assertIn('`Status` is required for agent drafts', adr)
        self.assertIn('`Proposed` ADRs are never committed', adr)
        routing = adr.split('## Template', 1)[0]
        default = 'If neither is set and the project has no ADRs yet, `docs/adr/` is the conventional default.'
        self.assertIn(
            "Use the project's mapped `adr` directory or the ADR directory established by local convention.",
            routing,
        )
        self.assertIn(default, routing)
        self.assertNotIn('`docs/adr/`', routing.replace(default, '', 1))
        self.assertIn('create the selected ADR directory only when the first ADR is needed.', routing)
        self.assertIn('Put the draft in the task record and ask the owner to map the role.', routing)
        numbering = adr.split('## Numbering ', 1)[1].split(' ## ', 1)[0]
        self.assertIn(
            'Scan the selected ADR directory for the highest existing number, including `Proposed` files,',
            numbering,
        )

    def test_domain_modeling_defers_adr_routing_to_the_format_guide(self):
        text = (ROOT / 'skills/arch/domain-modeling/SKILL.md').read_text()
        structure = flat(text.partition('## File structure\n')[2].partition('\n## ')[0])
        self.assertIn(
            'Follow [ADR-FORMAT.md](ADR-FORMAT.md) for ADR location, directory creation, and numbering.',
            structure,
        )
        self.assertNotIn('If no `docs/adr/` exists, create it', structure)


if __name__ == '__main__':
    unittest.main()
