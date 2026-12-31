---
name: tdd
description: "Test-driven development (TDD). Use when the user wants to build features or fix bugs test-first, mentions \"red-green-refactor\" or wants integration tests."
---

# Test-Driven Development

TDD is the red → green loop. This skill is the reference that makes that loop produce tests worth keeping: what a good test is, where tests go, the anti-patterns, and the rules of the loop. Every section applies on every cycle: consult them before and during the loop, not after.

When exploring the codebase, read `GLOSSARY.md` (if it exists) so test names and interface vocabulary match the project's domain language, and respect ADRs in the area you're touching.

## What a good test is

Tests verify behavior through public interfaces, not implementation details. Code can change entirely; tests shouldn't. A good test reads like a specification: "user can checkout with valid cart" tells you exactly what capability exists, and it survives refactors because it doesn't care about internal structure.

Name the behavior each test protects in its name or assertion. Assert outcomes this repository owns
and use dependencies to exercise those outcomes. Use a visual snapshot only when its appearance is a
chosen contract, and keep any required screenshots as review evidence. Wait for the relevant
condition instead of using a fixed sleep.

See [tests.md](tests.md) for examples and [mocking.md](mocking.md) for mocking guidelines.

## Required coverage reference

Pick [test ideas](../code-review/references/break-it.md) for the changed behavior at agreed seams.

Before selecting tests for changed behavior, read
[behavior coverage](../code-review/references/behavior-coverage.md) in full.
During the red/green loop, require plain CI-running coverage when the applicable
service test is skipped in CI and is the behavior's only coverage. Evidenced real
CI execution satisfies this particular gap requirement; preserve stronger local
rules. Provide individual mutation evidence at review within the agreed seams below.
Keep real integration claims separate from plain/fake-backed logic coverage;
missing evidence remains BLOCKED/NOT_TESTED. This does not authorize live mutations.

## Seams: where tests go

A **seam** is the public boundary you test at: the interface where you observe behavior without reaching inside. Tests live at seams, never against internals.

**Test only at pre-agreed seams.** Before writing any test, write down the seams under test and confirm them with the user. No test is written at an unconfirmed seam. You can't test everything, so agreeing the seams up front is how testing effort lands on the critical paths and complex logic instead of every edge case.

For each behavior, honor required gates and agreed public seams, then choose the lightest layer that
can observe the behavior. Among equally sufficient choices, prefer existing seams and fewer seams.
Extend an existing slow journey when the behavior needs that layer.

Ask: "What's the public interface, and which seams should we test?"

When the shape of that interface is itself in question (how deep the module is, where the seam belongs, what the interface should expose), call the Skill tool with "codebase-design" for the vocabulary. It is the shared source of the module, interface, depth, seam, adapter, leverage and locality terms, and it is a reference to consult, not a session to run.

## Anti-patterns

- **Implementation-coupled**: mocks internal collaborators, tests private methods, or verifies through a side channel (querying the database instead of using the interface). The tell: the test breaks when you refactor but behavior hasn't changed.
- **Tautological**: the assertion recomputes the expected value the way the code does (`expect(add(a, b)).toBe(a + b)`, a snapshot derived by hand the same way, a constant asserted equal to itself), so the correlated oracle can reproduce the same mistake and provides weak independent evidence. Expected values must come from an independent source of truth: a known-good literal, a worked example, the spec.
- **Horizontal slicing**: writing all tests first, then all implementation. Bulk tests verify _imagined_ behavior: you test the _shape_ of things rather than user-facing behavior, the tests go insensitive to real changes, and you commit to test structure before understanding the implementation. Work in **vertical slices** instead: one test → one implementation → repeat, each test a **tracer bullet** that responds to what the last cycle taught you.

## Rules of the loop

- **Red before green.** Write the failing test first, then only enough code to pass it. Don't anticipate future tests or add speculative features.
- **One slice at a time.** One seam, one test, one minimal implementation per cycle.
- **Refactoring is not part of the loop.** It belongs to the review stage (see the `code-review` skill), not the red → green implementation cycle. The reviewer recommends refactoring; the authorized author implements it, reruns relevant checks and submits the final delta for review. Review itself does not authorize writes.

## Dashboard status (only when the project has one)

If the project's managed block (AGENTS.local.md) contains "Dashboard status for this project",
publish the primary task's status after the implementation's test run is recorded and after your own commit, with the
command named there: first without `--apply`, then with it. Build the status only from the task
record's recorded evidence (stages without evidence stay `Unknown`), with no paths, URLs or secrets.
Then publish the open-task list (`kit.py project queue`) from the task index: every not-closed task with a
one-line summary, the proposed next task marked `recommended`.
Report a refusal; do not work around it or retry in a loop.
See [publishing a project's status](../../../docs/dashboard-status.md).
