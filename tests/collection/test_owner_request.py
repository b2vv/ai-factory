"""Pin the shipped instructions for the compact, full and kit routes."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REQUEST = 'ai-factory/owner-request.md'
READER = 'prompts/request-reader.md'
CHECKPOINT = 'ai-factory/pre-code-checkpoint.md'
SKILL = 'skills/plan/plan-critique/SKILL.md'
CRITIC = 'prompts/plan-critic.md'
HANDOFF = 'ai-factory/review-handoff.md'
SPEC_FLOW = 'skills/deliver/spec-flow/SKILL.md'

CHECKPOINT_REVIEW = '## Bind critique to the plan, not to the conversation'
REVIEWER = '## Reviewer contract'
FIX_ROUND = '### Fix round'
ROUNDS = '## 5. Rounds and stop'
REQUEST_FORMAT = '## Request format'
REQUEST_READ = '## Request-only read'
EXAMPLES = '## From request to plan'

LOCAL_CRITIC_RULES = """
    Apply the [owner request](owner-request.md) and [checkpoint](pre-code-checkpoint.md)
    contract with any critic, including a selected local prompt. Reconcile the requested
    surfaces and promises with actual entry points and the author’s search evidence.
    Each applicable pair has a concrete input, observable result and break attempt or
    existing check ID. Try to break each applicable promise × route pair using its
    supplied example. An omitted route is a `decision` finding. A broken or unshown
    promise is also a `decision` finding.
"""
EXAMPLE_CHALLENGE = """
    Try to break every promise on each applicable route using the supplied examples.
    An omitted route or a broken or unshown promise is a `decision` finding.
"""
COMPLETED_BATCH = """
    Re-check every agreed promise × route pair after each completed fix batch, including
    the terminal batch. Use the assigned independent checker or a recorded author check
    when independent review is justifiably N/A. Give each pair a result and record the
    results before stopping or rebinding. Keep the gate unresolved: a required check
    without a checker stays open. This check does not start a fresh full critique or
    change which edits earn one.
"""
PARTIAL_BATCH = """
    For an unfinished batch, all pairs stay pending on a partial return. Use the working
    file for one bounded retry in a fresh context. If it finishes, re-check the completed
    batch; if still incomplete, block for the owner. Independent rechecks use completed deltas.
"""
TABLE_COMPARISON = """
    Compare the current table with the agreed table on initial review and after each
    completed fix batch. A dropped or narrowed pair requires a sourced owner scope change.
    Record a result for each pair and cite any reused evidence against the current snapshot.
    Any missing evidence keeps the verdict open.
"""


def normalize(text):
    return ' '.join(text.split())


def section(path, heading=None):
    content = (ROOT / path).read_text(encoding='utf-8')
    if heading is None:
        return content
    _, separator, body = content.partition(heading + '\n')
    if not separator:
        raise AssertionError(f'Missing section {heading!r} in {path}')
    return re.split(r'^#{1,6} ', body, maxsplit=1, flags=re.MULTILINE)[0]


class OwnerRequestTests(unittest.TestCase):
    def require_block(self, body, expected):
        blocks = [normalize(block) for block in re.split(r'\n\s*\n', body)]
        self.assertIn(normalize(expected), blocks)

    def require_rules(self, body, *rules):
        for rule in rules:
            with self.subTest(rule=normalize(rule)):
                pattern = r'(?:^|[.!?] |\*\*Small:\*\* )' + re.escape(normalize(rule))
                self.assertRegex(normalize(body), pattern + r'(?: |$)')

    def test_format_and_two_stops(self):
        body = section(REQUEST, REQUEST_FORMAT)
        self.require_block(body, """
            - **The ask.** State the outcome and the surfaces it affects.
            - **Why.** Explain the problem or opportunity driving the change.
            - **Must stay true.** State the promises in the owner's terms. The author derives the corner cases.
            - **Not this.** Mark exclusions `out` for this scope and `later` for deferred work.
            - **Owner's call.** List decisions the owner reserves, or record “none.”
            - **Investigate first.** List questions the author should answer from evidence.
            - **Hunches.** Capture ideas to explore. Decisions are recorded separately.
        """)
        self.require_block(body, """
            There are only two reasons for a new, unrequested escalation. Ask if a promise cannot be
            kept or the plan needs something under **Not this**. Return the listed owner's calls as
            requested. Required grilling confirmation, local gates and authorization rules still apply.
            Preserve standing owner rules for operations such as push, kit update and tests before merge.
        """)
        self.require_rules(section(REQUEST, EXAMPLES),
            'Record each investigation under `Investigated`, with source evidence and the alternative it displaced.',
            'List under `Assumptions` every choice where the request is silent and everything added beyond the ask.')

    def test_a_small_request_stays_inline(self):
        self.require_rules(section(REQUEST, '# Owner request and plan promises'),
            'A few lines in the existing checkpoint suffice for a small fix.')
        self.require_rules(section(REQUEST, REQUEST_READ), """
            On the small route, record `reader: N/A` with a one-line reason.
            Small work requires no request file or reader launch. A stronger local gate still applies.
        """)
        self.require_rules(section(CHECKPOINT, '# Pre-code checkpoint — one record per task, no parallel tracker'), """
            For small work, keep the request in a few lines in this record and record `reader: N/A`
            with the reason. A compact plan can keep its pairs inline. A sound local scope reason
            can make additional grilling/plan lenses N/A; existing stronger gates remain.
        """)

    def test_b_full_request_is_linked_and_owner_call_blocks_slicing(self):
        self.require_rules(section(REQUEST, '# Owner request and plan promises'), """
            Keep the request as a bounded section of the existing primary task, plan or spec record.
            Link the bounded section and its revision from the plan and later slices.
            Keep one authoritative request. Flag a separate request copy as a duplicate.
        """)
        self.require_block(section(REQUEST, REQUEST_FORMAT), """
            Return each choice with options and a recommendation. Where work can proceed, develop
            the design on the provisional recommendation. Record the answer as `Settled: <answer> (source)`.
            Dependent slicing waits for that line. “Default to selected rows or all rows?” is an owner's
            call when the request reserves it. The proposed default can appear in the design. Without
            a sourced answer, the dependent slice waits.
        """)
        self.require_block(section(SPEC_FLOW, '## 1. Setup'), """
            Record the request section before writing the spec. Follow
            [owner request and promises](../../../ai-factory/owner-request.md), including the
            full-route request reader, and link the section’s revision from the plan and slices.
        """)
        self.require_rules(section(SPEC_FLOW, '## 3. GATE 1 — shared understanding'),
            'Delegate `grilling` on `spec.md`. Move to the plan after user confirmation.')
        self.require_block(section(SPEC_FLOW, '## 6. tasks → `tasks.md` + `work/`'),
            'Dependent slicing waits for the sourced settlement of every applicable owner’s call.')
        for path in ('ai-factory/feature-lifecycle.md', 'skills/plan/ask-factory/SKILL.md'):
            self.assertIn('owner-request.md', section(path))

    def test_c_kit_request_uses_primary_record(self):
        self.require_rules(section(REQUEST, '# Owner request and plan promises'), """
            A kit change follows the same rule. Use the request section already in its plan.
            Flag a separate request file if the plan requires one.
        """)

    def test_scope_and_acceptance_reconciles_entry_points(self):
        self.require_rules(section(CHECKPOINT, '# Pre-code checkpoint — one record per task, no parallel tracker'), """
            List use routes from actual entry points with search evidence and reconcile them with
            the requested surfaces and promises. For each applicable promise × route pair in a full
            or compact plan, explain how the promise holds and give a realistic example outside
            the kit's own happy path with concrete input, observable result and break attempt or
            an existing check ID.
        """)
        self.require_rules(section(REQUEST, EXAMPLES),
            'Keep compact plans inline. Reference existing acceptance row IDs and checkpoint evidence.')

    def test_compact_example_covers_both_outputs_and_terminal_batch(self):
        self.require_block(section(REQUEST, EXAMPLES), """
            For a small formatting fix, use a record with two pairs. Preview shows 0 for zero
            items and a blank for an absent count. CSV contains 0 for zero items and an empty
            field for an absent count. Omit CSV and the route comparison must flag it. Remove
            the CSV example in the last correction and the recorded recheck must still cover
            both pairs before stopping.
        """)

    def test_local_critic_challenges_omitted_broken_and_unshown_routes(self):
        self.require_rules(section(CHECKPOINT, CHECKPOINT_REVIEW), """
            For every applicable promise × route pair, the selected critic, including one using a
            local prompt, tries to break the promise using its supplied example. An omitted route
            or a broken or unshown promise is a `decision` finding.
        """)
        local_prompt = 'Review the export plan against the shared reviewer contract.'
        self.require_block(local_prompt + '\n\n' + section(HANDOFF, REVIEWER), LOCAL_CRITIC_RULES)
        self.require_block(section(REQUEST, EXAMPLES), """
            For a full feature covering immediate and queued export, use a filter that selects
            one row. Both routes return a CSV with that row and the header. Omitting queued export
            is a `decision` finding. If a completed fix handles quoting but would drop the queued
            example, the verifier compares the result with the agreed pairs and the verdict stays open.
        """)
        expected_csv = 'id\nselected\n'
        for queued, expected in (
            ({'queued': expected_csv}, {}),
            ({}, {'queued': 'decision'}),
            ({'queued': 'id\nselected\nextra\n'}, {'queued': 'decision'}),
            ({'queued': None}, {'queued': 'decision'}),
        ):
            with self.subTest(queued=queued):
                observed = {'immediate': expected_csv, **queued}
                findings = {
                    route: 'decision' for route in ('immediate', 'queued')
                    if observed.get(route) != expected_csv
                }
                self.assertEqual(findings, expected)

    def test_generic_critic_and_lenses_challenge_each_example(self):
        for body in (section(SKILL, '## 2. Run five lenses in parallel'), section(CRITIC)):
            self.require_rules(body, EXAMPLE_CHALLENGE)

    def test_terminal_batch_rechecks_all_pairs_before_stop(self):
        for path, heading in ((SKILL, ROUNDS), (CRITIC, None), (HANDOFF, FIX_ROUND)):
            with self.subTest(path=path):
                self.require_block(section(path, heading), COMPLETED_BATCH)
        self.require_rules(section(CHECKPOINT, CHECKPOINT_REVIEW),
            'A recorded author check when independent review is justifiably N/A still covers all pairs.')

    def test_partial_return_waits_for_the_bounded_retry(self):
        for path, heading in ((SKILL, ROUNDS), (CRITIC, None), (HANDOFF, FIX_ROUND)):
            with self.subTest(path=path):
                self.require_block(section(path, heading), PARTIAL_BATCH)
        self.require_rules(section(CHECKPOINT, CHECKPOINT_REVIEW), """
            During writing, all pairs stay pending on a partial return. Resume once from the
            working file with one bounded retry; if still incomplete, block for the owner.
        """)
        self.require_rules(section(HANDOFF, FIX_ROUND),
            'Re-review starts only once the delta is complete.')
        # Each retry ending must keep its consequence in the handoff instructions.
        for outcome, weaker_rule in (
            ('If it finishes, re-check the completed batch;',
             'If it finishes, wait for a further review before rechecking;'),
            ('if still incomplete, block for the owner.',
             'if still incomplete, recheck the partial changes and close the batch.'),
        ):
            with self.subTest(outcome=outcome):
                instructions = normalize(PARTIAL_BATCH)
                self.assertIn(outcome, instructions)
                self.require_block(instructions, PARTIAL_BATCH)
                with self.assertRaises(AssertionError):
                    self.require_block(instructions.replace(outcome, weaker_rule), PARTIAL_BATCH)

    def test_initial_and_completed_review_compare_pinned_pairs(self):
        self.assertIn("Read the [package fields](reference/review-handoff/package.md) before assembly.",
                      section(HANDOFF, '## Handoff package'))
        package = (ROOT / HANDOFF).parent / 'reference/review-handoff/package.md'
        self.assertIn(normalize("""
            - the pinned request section and its revision plus the agreed promise × route table,
            linked from the existing acceptance package; carry over acceptance IDs and evidence references;
        """), normalize(section(package, '## Package')))
        self.require_block(section(HANDOFF, REVIEWER), TABLE_COMPARISON)

    def test_reader_gets_only_request(self):
        self.require_block(section(REQUEST, REQUEST_READ), """
            Give the reader only the bounded request section. Keep Assumptions, Investigated
            answers and evidence outside the input. Run one pass for quoted ambiguities and
            guesses. Show the raw report to the owner. The author discovers routes and the critic
            judges the plan.
        """)
        self.assertEqual(section(READER).splitlines()[0], '# Request reader — version 1')
        self.require_block(section(READER), """
            Use a fresh `helper` context (fast by default) under the existing model binding and
            authorization. Read only the supplied request file or bounded section. Exclude the
            surrounding plan, Assumptions, Investigated answers and evidence. If the boundary
            is missing, report that you cannot isolate the request from the supplied input.
        """)
        self.require_block(section(READER), """
            Quote the wording behind each ambiguity. Report where you would stall or guess,
            including missing promises or surfaces, ambiguous non-goals, and choices the author
            appears to have made that the request leaves open. Name a missing field when there
            is no wording to quote. Return one compact raw report, or state which fields you read
            if none raised a question.
        """)
        self.require_block(section(READER), """
            The author discovers routes and the critic judges the plan. Route discovery, design
            and approval are outside this role.
        """)

    def test_reader_fallback_with_same_approval_and_different_host_support(self):
        body = section(REQUEST, REQUEST_READ)
        self.require_rules(body, """
            Before planning, a fresh [request reader](../prompts/request-reader.md) is required on
            the full route when an authorized usable helper is available.
        """)
        self.require_block(body, """
            Use the existing [binding, capability floor and authorized fallback policy](models.md)
            for the `helper` role. Fast is the default tier. Confirm the model and effort on the
            target host. With `next`, try the authorized candidates in order and record the fallback
            taken. With `ask`, propose the fallback and get the owner's decision first. Consider
            the remaining authorized options in the model policy, including its current-host route
            where applicable. Dispatch under current authorization and the existing
            [working file rule](../rules/agent-stream-to-file.md).
        """)
        self.require_block(body, """
            Record `reader: not run — <reason>` only after exhausting authorized usable options.
            Keep the raw output when a launch returned empty or unusable material. Record the
            reason for the missing report as unresolved. An empty required return leaves the
            check unresolved.
        """)
        self.require_block(body, """
            Fast is unavailable and the next candidate has owner approval. With host support
            and an adequate binding, the next helper reads only the request and the fallback is
            recorded. Without host support, if the other authorized options are exhausted,
            record the reasoned skip.
        """)


if __name__ == '__main__':
    unittest.main()
