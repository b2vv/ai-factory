# What the evidence shows

Use the [Scope and acceptance trigger](../ai-factory/pre-code-checkpoint.md) in any language.
Outside it, this rule adds no work. Skip its questions, tables and status lines.
Keep every existing check.
No tool is required by this rule.

## Property and harm

In the existing promise row, write one sentence from the request or contract.
Say what must hold and who or what could suffer if it fails. Mark any property
you infer and confirm it against the contract or with the owner through the coordinator.

## Choose evidence

State what the check must cover. Start with existing project checks and pick
the cheapest one that covers it. Check support for the actual language construct.

| Check | What a pass shows |
|---|---|
| Types or static analysis | The named checks gave no diagnostics in scope. Claim absence of an error only under a tool guarantee and its assumptions. |
| Examples | The named assertions passed on the examples run. |
| Property tests or fuzzing | No counterexample to this property in N evaluated cases. Exclude discarded cases. Zero cases show nothing. |
| Runtime contracts | The checks ran on observed paths. Claim prevention only if the check stops the effect before it happens. |
| Model checking | An exhaustive search establishes the property on reachable model states within the stated bounds. Otherwise report only the states explored. |
| Proof | Only the discharged statement about the named subject under its assumptions. Show termination and the link from model to code separately before claiming either. |

For example, two simultaneous payments could overdraw an account. Tests that run
one payment at a time leave that property open.

## Check the verdict

Apply this rule only when the project has agreed to use a command from the
check list as evidence for a named property. Other lint, type and test checks
need no changes.

Exit 0 only if the tool reports a pass for that property. If the method counts
cases, require at least the stated minimum of evaluated cases. Exit nonzero
for an unknown verdict, a timeout, zero cases or a missing harness. If you
claim fresh generation, replaying saved seeds alone must also give a nonzero exit.

The [check runner](../docs/adr/0005-check-run-store.md) judges the exit code
and any declared JUnit file. It does not read the verdict. It keeps command
output only on failure.

If the tool breaks these rules, add a small wrapper to the project.
The reviewer reads the wrapper and tries it on a case that must fail.

With or without a wrapper, write a verdict file in `AI_FACTORY_CHECK_OUT`.
Record the property, verdict and tool version. Include counts, bounds and
seed where applicable. Without that file, do not cite the result.

## Report the run

Give the exact assertion or statement, subject, bounds, assumptions, command,
exit code, tool verdict and [revision](../ai-factory/pre-code-checkpoint.md).
An agent's opinion cannot supply a run result. Never write just “verified”.

- **Shown** within the limits above.
- **Falsified** by a counterexample for this subject. Keep it. A read-only
  reviewer passes it to the writer. Reproduce it in a failing test at an agreed
  seam before the fix or explain why that is impossible.
- **Not proven** in all other cases. These include a timeout, crash, skip,
  unknown verdict, empty output, zero cases, exit 0 with a verdict other than
  pass, or a pass for another statement.

Reopen the claim if the code, property, assumptions, bounds, configuration or
tool version changes. A narrower pass leaves the original open. Closing it requires
independent review and explicit approval from the contract owner.

See also [constraint adoption](../ai-factory/constraint-adoption.md).

## Explain the gap and ask once

For each property not proven, give four facts in the existing report.

1. What remains unproven?
2. What did you check, with what, and what result did you get?
3. Why is that insufficient and what can go wrong?
4. What kind of check is missing?

Report a failure or timeout as such. Only consider a tool search if no available
project check supports this property, language and scope. Coders and reviewers
return the gap. Only the coordinator asks.

1. Read the project's private `.ai-factory/assurance.md` in its main checkout.
   Git must ignore it. Never copy it into a linked worktree. If the file is missing, check
   the current task record and handoff before assuming no one asked.
2. Match the language, kind of evidence and named harm within the owner's scope
   in this project. A different harm needs its own entry. A match in any state
   (`asked`, `yes`, `no`, `searched` with result) prevents a repeat.
   For `no` or `asked`, just mention it in the report.
3. If the file is unreadable, unwritable or outside Git's ignore rules, leave
   exclusions alone. Keep state in the task record and its index line. Say the
   answer is unavailable to other tasks. If someone may have asked already,
   report the gap without asking.
4. For each unmatched gap, save `asked` with task and time before sending.
   At planning or when gaps surface later, group new questions in one message. “Look for
   a tool for this?” In unattended work, ask in the final message. On finding
   this task's `asked` entry, send only if you know the message never went out.
   If unsure, mention the pending question in the report.
5. Save each answer separately with the date and owner's words. Unanswered
   parts and “later” stay `asked`. Record a refusal as `no`.
6. On `yes`, search by public names only. Never send project content. Save
   `searched` with the result, including why a search failed or found nothing.
   Recommend the best fit with coverage, cost, limits and licence. Give an
   alternative only for a real trade-off. Installing needs separate approval.

These notes cannot lock out simultaneous sessions or another computer. Both may ask.
Continue permitted work while waiting. Finish with the gap if evidence is optional.
If project rules or the accepted plan require it, finish independent work and
leave the affected gate BLOCKED with its next action.
