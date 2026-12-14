"""Pin the full planning and reporting instructions for acceptance trace checks."""
from pathlib import Path
import re
import shutil
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
ACCEPTANCE = 'skills/plan/acceptance-spec/SKILL.md'
REPORT = 'skills/ship/ship-report/SKILL.md'
LIFECYCLE = 'ai-factory/feature-lifecycle.md'
ACCEPTANCE_BLOCK = """
- [ ] After putting the table in the plan, run `trace_check.py --stage plan`. Use
  `python3 -I -B` with the reviewed tree's `tools/trace_check.py` for kit work, or
  the installed kit's `tools/trace_check.py` for a connected project. From any
  working directory, pass the absolute project root as `--root` and the
  root-relative plan path as `--plan`. Use outstanding test tasks as the
  test-writing tasks in §3 and fill in each path when the test is written.
  Resolve findings before marking the check complete. If the helper is
  unavailable, record `trace check not run: <reason>` and leave this item open.
  Never substitute a different root or helper copy.
"""
SHIP_BLOCK = """
For an acceptance table, run `trace_check.py --stage ship` on the original plan with
the JUnit reports from the final run. Keep the output beside the ship report. Use
`python3 -I -B` with the reviewed tree's `tools/trace_check.py` for kit work, or the
installed kit's `tools/trace_check.py` for a connected project. From any working
directory, pass the absolute project root as `--root` and the root-relative plan path
as `--plan`. Use `--junit BASE REPORT` for explicit file attributes or
`--junit-labels BASE REPORT` when the runner uses its default path labels relative
to BASE. Use root-relative paths for BASE and REPORT, with `.` for a root BASE.
If the helper is unavailable, record `trace check not run: <reason>`. Never
substitute a different root or helper copy.

- **matched** — the observed actual result matches the expectation. For an automated
  row, the tool must also show a valid row, every file present and `reported passed`
  for every path.
- **differed** — the observed actual result differs from the expectation. Record a
  file failure in the actual-result cell and keep the verdict `not checked` when the
  scenario itself was unobserved.
- **not checked** — all other rows, with the reason, such as no observation, file
  failure, tool unavailable, invalid input, an ambiguous or malformed table, missing
  reports or a missing file. Use the observation for a witnessed manual row. Mark
  an unwitnessed manual row `not checked`.

The tool labels results `author-supplied, freshness not proven`. A reviewer rerun
provides fresh evidence. Use the fallback below for exit 3 (no table). Treat exit 1
for a malformed or ambiguous table as a finding.
"""
KIT_CITATION = """
For an automated row with an observed result, cite a kit run only when its `run.json` is usable with
a complete report set and matched C4 digests, its project root is this checkout's root, its HEAD equals
the current HEAD, the tree is clean now (empty porcelain status, no hidden index flags or gitlinks,
and an ignored, untracked `.ai-factory/`), its `checks.json` and plan digests match the current files,
and the JUnit copies still have their recorded SHA-256 digests (otherwise rerun or apply the
author-supplied rule above), with failures still recorded as failures and the existing rules for E2E
and manual rows still in effect.
"""
FALLBACK = """
If there is no table in the plan (the feature proceeded without `acceptance-spec`), say so explicitly and list what
you checked, rather than creating a retrospective table tailored to known results.
"""
SMALL_ROUTE = """
- **Small:** clear local scope → short acceptance → necessary context → one completed slice → appropriate checks
→ local independent review → brief report/next state. For small, one primary task record holds scope/acceptance,
plan, append-only progress and outcome; separate independent review and raw evidence only as required by gates.
Do not duplicate this in four documents. The plan may be in the existing task or message if the repository permits;
do not automatically migrate existing tasks. No mandatory new directory, ADR, grilling or fan-out.
"""


def normalize(value):
    return ' '.join(value.split())


class TraceCheckRouteTests(unittest.TestCase):
    def section(self, root, path, heading):
        text = (root / path).read_text(encoding='utf-8')
        match = re.search(rf'^{re.escape(heading)}$', text, re.MULTILINE)
        self.assertIsNotNone(match, heading)
        body = text[match.end():]
        level = len(heading.split()[0])
        next_heading = re.search(rf'^#{{1,{level}}} ', body, re.MULTILINE)
        return normalize(body[:next_heading.start()] if next_heading else body)

    def assert_plan_route(self, root):
        completion = self.section(root, ACCEPTANCE, '## 4. Completion')
        _, marker, block = completion.partition('and every task knows which rows it covers.')
        self.assertTrue(marker)
        self.assertEqual(block.strip(), normalize(ACCEPTANCE_BLOCK))

    def assert_ship_route(self, root):
        section = self.section(root, REPORT, '### 2. Tested scenarios')
        _, marker, block = section.partition('makes the whole table decorative.')
        self.assertTrue(marker)
        self.assertEqual(block.strip(), normalize(SHIP_BLOCK + KIT_CITATION + FALLBACK))

    def test_plan_and_ship_full_blocks(self):
        self.assert_plan_route(ROOT)
        self.assert_ship_route(ROOT)

    def test_small_route_and_no_table_fallback(self):
        lifecycle = normalize((ROOT / LIFECYCLE).read_text(encoding='utf-8'))
        self.assertIn(normalize(SMALL_ROUTE), lifecycle)
        self.assertNotIn('trace_check.py', lifecycle)
        section = self.section(ROOT, REPORT, '### 2. Tested scenarios')
        self.assertTrue(section.endswith(normalize(FALLBACK)))
        self.assertIn('For an acceptance table, run `trace_check.py --stage ship`', section)

    def test_rejects_inverted_route_and_verdict_clauses(self):
        mutations = (
            (ACCEPTANCE, 'leave this item open', 'mark this item complete', self.assert_plan_route),
            (ACCEPTANCE, 'Never substitute a different root', 'Substitute a different root', self.assert_plan_route),
            (REPORT, 'matches the expectation', 'differs from the expectation', self.assert_ship_route),
            (REPORT, 'result differs from the expectation', 'result matches the expectation', self.assert_ship_route),
            (REPORT, 'unwitnessed manual row `not checked`', 'unwitnessed manual row `matched`', self.assert_ship_route),
            (REPORT, '`trace check not run: <reason>`', '`trace check passed`', self.assert_ship_route),
            (REPORT, 'substitute a different root or helper copy', 'search for a substitute helper copy',
             self.assert_ship_route),
            (REPORT, 'fallback below for exit 3', 'fallback below for exit 1', self.assert_ship_route),
            (REPORT, "its HEAD equals\nthe current HEAD", "its HEAD differs from\nthe current HEAD",
             self.assert_ship_route),
        )
        with tempfile.TemporaryDirectory() as holder:
            root = Path(holder)
            for path in (ACCEPTANCE, REPORT):
                (root / path).parent.mkdir(parents=True)
            for path, original, replacement, check in mutations:
                with self.subTest(path=path, original=original):
                    target = root / path
                    shutil.copyfile(ROOT / path, target)
                    check(root)
                    text = target.read_text(encoding='utf-8')
                    self.assertIn(original, text)
                    target.write_text(text.replace(original, replacement, 1), encoding='utf-8')
                    with self.assertRaises(AssertionError):
                        check(root)


if __name__ == '__main__':
    unittest.main()
