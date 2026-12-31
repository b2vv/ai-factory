---
name: ship-report
description: Writes the final feature report in six fixed sections — done, tested scenarios, non-obvious findings, screenshots, user-flow walkthrough, risks and limitations — as a delta from the plan. Use at feature or task completion, before deployment, when a report rather than a wall of text is needed, or on triggers "ship report", "feature report", "summarize the work".
---


# ship-report — the report people read instead of the diff

The feature's final artifact. Not a retelling of work, but the basis for a deployment decision.

**Delta** is the key word: the report explains how **actual results** differ from what
the plan promised. The plan is already written and sits nearby; restating it in the report creates a second copy
that will diverge. If it matched the plan, say that in one line and move on.


## Home

`plan.md` already lives in the repository's artifacts home (`.claude/standards.md` → `## Artifacts`, the manifest section heading).
Put the report **there too**, beside the plan, and apply the [synchronization step](../../../ai-factory/onboarding.md#obsidian-verification-and-agreed-synchronization) before copying it as an Obsidian Report note. Resolve the target, current authority and local source rules, and record the pending fallback or verified result.

**One report per feature.** Append Post-deploy to this same file (`post-deploy-check`),
not a new one — otherwise the feature's history scatters across files nobody reconnects.


## Six sections

The order is fixed. Fill a section without content with “not applicable because <reason>” —
do not delete it. An empty section is visible; a deleted one looks as though it was never needed.


### 1. What was done

Steps with files and results. Compress what matched the plan into one line referencing
the plan section. Expand only **deviations**: what was done differently and why.


### 2. Tested scenarios

**This is not prose.** Take the plan's `acceptance-spec` table and add two columns:
**actual result** and **verdict** (matched / differed / not checked).

A “not checked” row is allowed and valuable — it shows the boundary of verification. A row where
the expectation was silently rewritten to fit the actual result makes the whole table decorative.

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

For an automated row with an observed result, cite a kit run only when its `run.json` is usable with
a complete report set and matched C4 digests, its project root is this checkout's root, its HEAD equals
the current HEAD, the tree is clean now (empty porcelain status, no hidden index flags or gitlinks,
and an ignored, untracked `.ai-factory/`), its `checks.json` and plan digests match the current files,
and the JUnit copies still have their recorded SHA-256 digests (otherwise rerun or apply the
author-supplied rule above), with failures still recorded as failures and the existing rules for E2E
and manual rows still in effect.

If there is no table in the plan (the feature proceeded without `acceptance-spec`), say so explicitly and list what
you checked, rather than creating a retrospective table tailored to known results.


### 3. Non-obvious findings

What makes the report worth reading closely: discoveries made along the way that nobody expected —
a discrepancy between documentation and code, an unknown dependency, behavior at a boundary.
Every finding has an anchor (`path:line`, commit, test name).

If nothing non-obvious happened, say so. That is a normal result for a small feature
and suspicious for a large one.


### 4. Screenshots

For visible changes — before/after. For invisible ones (SDK, worker, schema) — “not applicable because the change
has no on-screen manifestation”.


### 5. User-flow walkthrough

What the person does, step by step, and sees at each step — exactly the path
a real user will take. One end-to-end walkthrough, not a list of checked functions.

State whether it was performed manually or by an e2e run, and exactly how.


### 6. Risks and limitations

For each applicable property not proven, give the [four facts](../../../rules/assurance.md#explain-the-gap-and-ask-once).

What remains uncovered; where it may break; what was deliberately excluded from scope (with a reason). Debt created
by this feature is named here, not left in someone's head.

Read the review findings from the task record's review-handoff package (where `code-review` wrote them). Name any unresolved findings here. Per `ai-factory/review-handoff.md`, completion is blocked by unresolved BLOCKERS; non-blocking recommendations are recorded, not gating. Do not present the report as a completion verdict while a BLOCKER is unresolved.


Include the result of the [base comparison](../../../ai-factory/workflow.md#compare-the-candidate-with-its-base) when it applies.

## Completion

The skill is complete when **all** of the following hold:

- [ ] All six sections exist; none deleted, empty ones say “not applicable because…”.
- [ ] Every acceptance-table row has an actual result and a verdict; state the number of
      “not checked” rows.
- [ ] Section 1 is a delta: matches compressed into references, only deviations expanded.
- [ ] Every §3 finding has an anchor.
- [ ] The report lives in the artifacts home beside the plan; the Post-deploy section is left empty
      for the future `post-deploy-check`.
- [ ] §6 accounts for the review-handoff findings; any unresolved BLOCKER is named and the report
      does not claim completion over it.

## Dashboard status (only when the project has one)

If the project's managed block (AGENTS.local.md) contains "Dashboard status for this project",
publish the primary task's status after the report (closeout) is recorded and after your own commit, with the
command named there: first without `--apply`, then with it. Build the status only from the task
record's recorded evidence (stages without evidence stay `Unknown`), with no paths, URLs or secrets.
Then publish the open-task list (`kit.py project queue`) from the task index: every not-closed task with a
one-line summary, the proposed next task marked `recommended`.
Report a refusal; do not work around it or retry in a loop.
See [publishing a project's status](../../../docs/dashboard-status.md).
