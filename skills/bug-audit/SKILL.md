---
name: bug-audit
description: Use when the owner asks to find unknown bugs across a project or a large part of it. Search in stages and report coverage.
---

# Search for bugs in stages

Route a known bug to diagnosing-bugs and a diff to code-review.
Send visual faults to ui-audit and an interface review to interface-review.
Reuse matching evidence there. Flag anything that still needs inspection.

Leave the project untouched. Run only authorized isolated checks.
Write only the audit record and agent notes.
Follow the [dispatch rules](../../rules/agent-entry.md#1-a-subagent-writes-progress-to-its-own-file).

## Map

Freeze the commit. Say what to include and exclude. Name the sources of truth.
Record the exact scope of each accepted limit.

Trace each area from its trigger to its result. Follow its data from origin to use.
Split the path until one reader can read it all.
Assign each link between areas to a reader or list it as unexamined.

Show the owner the map, the proposed order by harm and the agent count.
Recommend one area first. Let the owner decide from the results whether to continue.
Wait for the owner to choose.

## Search

Send one fresh reader per chosen area. Run at most three at once.
Use the same [search list](../arch/code-review/references/break-it.md) everywhere.
Use Prediction, Sensitivity and Reach as methods on the other lines without separate audit rows.
For Deviations and Combinations, name the cases tried and leave the rest not checked.
Keep every other line. If a line cannot apply, give the reason.
Add project risks and checks from the relevant
[language references](../arch/code-review/references/languages/index.md).

For each line name the files and cases read. Mark it found, clean or not checked.
Use clean only after reading the whole case and every part of the line.
A test alone cannot make a case clean. Check the expected result against an independent source.
Without one, keep the case unclear even if a test records the result.
List every unread file and case. A partial return covers only what the reader read.

For each finding give the place, steps, effect and expected behavior.
Cite its source. Without a source, keep the finding as unclear.

## Check and report

Use one other fresh agent for the [Reviewer contract](../../ai-factory/review-handoff.md#reviewer-contract).
This agent closes the audit and checks the findings. Use no extra reviewer.
Give this agent only the owner’s scope, map and sources for the first pass.
Have the agent save its own rows.
Only then open the findings and try to disprove each on the same path
with the same input and the same state.
A pass on a different input leaves the finding unclear.

Record one verdict per case with evidence. Choose confirmed by a run,
confirmed in code only, disproved, unclear or needs the owner.
When merging findings, keep each distinct case.
Give new siblings the same check or mark them not verified.

Report confirmed cases by harm, then unclear cases and questions for the owner,
disproved cases and unread parts. Stop.
When the owner selects a fix, pass the whole finding with all affected paths.
Use the [closing check](../../ai-factory/review-handoff.md#closing-check)
to close the fix against that text.

## Save and resume

As coordinator, use AUDIT.md as the task record or link it from the
[existing record](../../ai-factory/task-continuation.md).
Use the [audit template](references/audit-template.md).
Save each dispatch. Update the record before each wait and after each area.
Mark interrupted work as unread until evidence returns.

Resume only when the owner asks. Continue only unfinished work on the same snapshot.
On a newer commit, reuse an area only if its files, shared code, contracts,
decisions and settings are unchanged. Search affected areas again. Recheck links to changed areas.
If unsure, search again.
