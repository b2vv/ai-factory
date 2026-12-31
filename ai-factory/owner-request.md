# Owner request and plan promises

Keep the request as a bounded section of the existing primary task, plan or spec record. Link
the bounded section and its revision from the plan and later slices. Keep one authoritative request.
Flag a separate request copy as a duplicate. A few lines in the existing checkpoint suffice for
a small fix. A kit change follows the same rule. Use the request section already in its plan.
Flag a separate request file if the plan requires one.

## Request format

- **The ask.** State the outcome and the surfaces it affects.
- **Why.** Explain the problem or opportunity driving the change.
- **Must stay true.** State the promises in the owner's terms. The author derives the corner cases.
- **Not this.** Mark exclusions `out` for this scope and `later` for deferred work.
- **Owner's call.** List decisions the owner reserves, or record “none.”
- **Investigate first.** List questions the author should answer from evidence.
- **Hunches.** Capture ideas to explore. Decisions are recorded separately.

Return each choice with options and a recommendation. Where work can proceed, develop the design
on the provisional recommendation. Record the answer as `Settled: <answer> (source)`.
Dependent slicing waits for that line. “Default to selected rows or all rows?” is an owner's call
when the request reserves it. The proposed default can appear in the design. Without a sourced answer,
the dependent slice waits.

There are only two reasons for a new, unrequested escalation. Ask if a promise cannot be kept or
the plan needs something under **Not this**. Return the listed owner's calls as requested.
Required grilling confirmation, local gates and authorization rules still apply.
Preserve standing owner rules for operations such as push, kit update and tests before merge.

The owner requested one non-blocking [assurance question](../rules/assurance.md) about searching for a tool when a check is missing.

## Request-only read

Before planning, a fresh [request reader](../prompts/request-reader.md) is required on the full
route when an authorized usable helper is available. On the small route, record `reader: N/A`
with a one-line reason. Small work requires no request file or reader launch. A stronger local gate
still applies.

Use the existing [binding, capability floor and authorized fallback policy](models.md) for the
`helper` role. Fast is the default tier. Confirm the model and effort on the target host.
With `next`, try the authorized candidates in order and record the fallback taken.
With `ask`, propose the fallback and get the owner's decision first. Consider the remaining
authorized options in the model policy, including its current-host route where applicable.
Dispatch under current authorization and the existing [working file rule](../rules/agent-stream-to-file.md).

Give the reader only the bounded request section. Keep Assumptions, Investigated answers and
evidence outside the input. Run one pass for quoted ambiguities and guesses. Show the raw report
to the owner. The author discovers routes and the critic judges the plan.

Record `reader: not run — <reason>` only after exhausting authorized usable options. Keep the raw
output when a launch returned empty or unusable material. Record the reason for the missing report
as unresolved. An empty required return leaves the check unresolved.

Fast is unavailable and the next candidate has owner approval. With host support and an adequate
binding, the next helper reads only the request and the fallback is recorded. Without host support,
if the other authorized options are exhausted, record the reasoned skip.

## From request to plan

Record each investigation under `Investigated`, with source evidence and the alternative it displaced.
List under `Assumptions` every choice where the request is silent and everything added beyond the ask.
Use the [pre-code checkpoint](pre-code-checkpoint.md) to reconcile actual entry points with requested
surfaces and promises. For each applicable promise × route pair, explain how the plan keeps the
promise and give a realistic example outside the kit's own happy path. Include a concrete input,
the observable result and a break attempt or a reference to an existing check that exercises it.
Keep compact plans inline. Reference existing acceptance row IDs and checkpoint evidence.
Pin the agreed pairs and request in the [review handoff](review-handoff.md).

For a small formatting fix, use a record with two pairs. Preview shows 0 for zero items and a
blank for an absent count. CSV contains 0 for zero items and an empty field for an absent count.
Omit CSV and the route comparison must flag it. Remove the CSV example in the last correction
and the recorded recheck must still cover both pairs before stopping.

For a full feature covering immediate and queued export, use a filter that selects one row.
Both routes return a CSV with that row and the header. Omitting queued export is a `decision`
finding. If a completed fix handles quoting but would drop the queued example, the verifier
compares the result with the agreed pairs and the verdict stays open.
