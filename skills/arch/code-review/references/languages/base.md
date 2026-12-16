# Base code rules (parent of every language file)

Apply these advisory rules to the changed behavior. Accepted project rules take
precedence. Record a disposition for every finding through [review handoff](../../../../../ai-factory/review-handoff.md#fix-round).
A finding blocks on its merits when it shows a requirement failure or violates
an adopted project rule. These adaptations carry no NASA, JPL or MISRA compliance claim.

## R1 Failure reaches the caller

Trace each failure through cleanup to the caller's observable outcome. Preserve
the primary failure when cleanup also fails, and justify intentional discards.

Why: Generated fallbacks can emit success after an incomplete operation.

Evidence: Force an operation or its finalization to fail and inspect the caller response and resulting state.

Sources: [P7][power], [J14–J16][jpl], [SWE-134(k)][npr].

## R2 Values, ranges and units

Identify representation, units and legal range at each changed boundary.
Validate before conversion, scaling or indexing, and make any accepted loss explicit.

Why: Generated producers and consumers can agree on the same wrong scale.

Evidence: Compare actual values on both sides against independent vectors, including an out-of-range case.

Sources: [J12, J15, J17][jpl], [STD Table 2, coding group, p. 61, items 4, 8, 30](https://standards.nasa.gov/sites/default/files/standards/NASA/B/0/NASA-STD-87398RevB.pdf#page=61).

## R3 Bound total work

Budget the full operation across input size, loops, waits, fan-out, queues and
retained state. Give retry chains a shared limit and backoff. For a service loop,
bound each request and define how the service stops.

Why: A local cap can leave nested attempts or queued work growing without limit.

Evidence: Follow the budget into blocking dependencies and exercise saturation, a stalled peer or an endless input.

Sources: [P1–P3][power], [J3–J5][jpl].

## R4 Interruption and replay

Define the consistent state after interruption at each effect boundary. Specify
when a retry is safe and how restart or reconciliation handles ambiguous outcomes.

Why: An automatic retry can duplicate a side effect that completed before the response was lost.

Evidence: Interrupt between effects, restart or replay, then inspect the durable state and external effects.

Sources: [SWE-134(a–c, e–l)][npr], [STD Appendix A, Table 2][std].

## R5 Ownership and completion

Identify who can write shared state and how write authority transfers. Give
each worker and resource an owner who observes completion or failure, coordinates
shutdown with a real signal and preserves a consistent lock order where needed.

Why: A generated queue refactor can share mutable data after ownership has supposedly transferred.

Evidence: Trace writers, locks and cleanup, and observe child termination under cancellation or peer failure.

Sources: [J6–J9][jpl], [P6][power].

## R6 Tests from requirements

Derive expected results from the requirement or another independent oracle.
Test consequential boundaries and adverse outcomes, and isolate condition
effects where the decision warrants it. Keep gaps and skipped cases visible.

Why: Tests inferred from a generated predicate can repeat its mistake.

Evidence: Identify the requirement for each critical case and show the assertion detecting a deliberate mismatch.

Sources: [SWE-052, SWE-066, SWE-189, SWE-190, SWE-192, SWE-219][npr].

## R7 Inspectable decisions

Keep decision inputs, precedence, effects and exit paths traceable. Separate
mutations from predicates when mixing them hides a branch or changes whether
the effect runs.

Why: Extracting helpers to lower a metric can scatter a single invariant across more code.

Evidence: Trace the changed decision on an adverse path, including skipped operands and cleanup.

Sources: [P4, P6][power], [J13, J18, J19, J25][jpl], [SWE-220][npr].

## R8 Visible dynamic behavior

Identify the selectors, permitted targets and fallback for runtime dispatch
and configuration-dependent paths. Make the boundary and its lifetime or
isolation assumptions inspectable for indirect and native calls.

Why: A generated extension point can introduce execution paths outside the reviewed configuration.

Evidence: Trace an actual selection from entry to target, including an unknown selection or a relevant build variant.

Sources: [P8, P9][power], [J20, J28–J31][jpl].

## R9 Demonstrate surplus before removal

Verify reachability across supported builds, public entry points and indirect
registration before removing a candidate. Show that replacement behavior and
regression detection cover the cases that still matter.

Why: An apparently unused handler can still have callers, and a replacement can leave the old path live.

Evidence: Identify the searched roots and variants, and show the contract evidence for removal.

Sources: [SWE-060, SWE-189][npr], [STD §4.4.2.39][std].

## R10 Reproducible checks

Bind check results to the revision, tool versions, options and analyzed scope.
Resolve new warnings and record a reason for every suppression in scope. Record
skips and exclusions with the discovered targets and actual results.

Why: A clean summary can hide a skipped build or tests that never loaded.

Evidence: Inspect the commands and results, then reproduce a high-risk observation independently.

Sources: [P10][power], [J2][jpl], [SWE-061, SWE-088, SWE-135, SWE-146, SWE-186][npr].

## Not adopted as defaults

- A single final return, assertion quotas or fixed line and parameter limits.
- Blanket bans on recursion, allocation, callbacks, imports or indirection.
- Locks as the only sharing mechanism or elapsed sleeps as readiness evidence.
- Automatic deletion or blanket diagnostic suppression.
- Universal complexity or MC/DC gates, mandatory flight hardware or an IV&V badge.
- Imported MISRA text or claims of NASA/JPL compliance.

## Primary sources

- [Gerard J. Holzmann, Power of Ten, author version][power] ([publication DOI](https://doi.org/10.1109/MC.2006.212)).
- [JPL D-60411, external v1.0 (2009), published document on a mirror][jpl].
- [NASA NPR 7150.2D][npr].
- [NASA-STD-8739.8B][std].

[power]: https://spinroot.com/gerard/pdf/P10.pdf
[jpl]: https://ldra.com/wp-content/uploads/2021/06/JPL_Coding_Standard_C.pdf
[npr]: https://nodis3.gsfc.nasa.gov/npg_img/N_PR_7150_002D_/N_PR_7150_002D_.pdf
[std]: https://standards.nasa.gov/sites/default/files/standards/NASA/B/0/NASA-STD-87398RevB.pdf
