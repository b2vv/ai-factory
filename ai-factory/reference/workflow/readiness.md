Read before calculating a readiness ratio or interpreting a percentage.

# How do counts affect readiness?

If reporting readiness/compliance counts, the denominator includes all applicable criteria, including
FAIL and NOT_RUN; the numerator includes only evidenced PASS. N/A has a separate explanation. A blocker overrides
any percentage; stale evidence is not PASS. There is no numerical cutoff: the percentage is only
informational and does not replace acceptance or independent review.

| Synthetic example | Counts | Decision |
|---|---|---|
| Two current PASS, one mandatory NOT_RUN; UI criterion N/A for docs-only | 2/3 (66.7%); N/A: 1 with rationale | BLOCKED dependent step due to missing evidence |
| Nine PASS, one mandatory FAIL | 9/10 (90%) | BLOCKED; a high ratio does not close a finding |
| A former PASS has a stale hash; the second criterion is PASS | 1/2 (50%); stale → NOT_RUN | Check the changed scope; do not repeat unaffected work |
| Criteria are not yet defined or measured | NOT_RUN, ratio not calculated | First establish applicability/evidence |

This is a docs/checkpoint convention, not a dashboard, automatic metric gate or proof
of actual project readiness. The examples are synthetic, not product measurements.
