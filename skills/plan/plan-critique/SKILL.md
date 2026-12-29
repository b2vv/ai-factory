---
name: plan-critique
description: Critiques a completed plan through five independent lenses — AI-slop, logical gaps, unnecessary complexity, uncovered edge cases, factual claims — and consolidates findings into blocking / non-blocking. Use as a gate after writing a plan or spec, before splitting into tasks, or on triggers "critique the plan", "stress-test the plan", "plan critique".
---


# plan-critique — five lenses on a plan

The gate between “plan written” and “execute the plan”. It differs from `grilling`: `grilling` asks
**you**, while this skill reads **the plan** and returns findings.

**Lens** is the central concept: five independent readings of the same text, each blind to
the rest. Each reading checks one kind of defect.


## 1. Prepare the material

Input: the plan file (`plan.md`, `spec.md`, task). Add the context without which the lenses are blind:
repository briefing (`cto-research`), repository standards, existing mechanisms the plan could reuse.
Add the pinned [owner request](../../../ai-factory/owner-request.md) and agreed promise × route table,
with entry-point evidence and realistic examples.


## 2. Run five lenses in parallel

Each lens is **a separate subagent with clean context**, seeing the plan and context but not
the other lenses' conclusions. (When the user enabled orchestration, use the same fan-out through
`Workflow`; behavior is identical.) Each lens appends to its own working file per
[agent stream-to-file](../../../rules/agent-stream-to-file.md) §2 (`_agent-critique-<lens>.md`); lenses never share a file.

| Lens | What it looks for |
|---|---|
| **AI-slop** | plausible filler: invented abstractions for one call, ceremony without a user, steps restating the obvious, “for the future” without anyone requesting that future |
| **Logical gaps** | steps that do not follow from earlier ones: unstated prerequisites, state nobody establishes, wrong ordering, a gap between “we did X” and “therefore Y works” |
| **Unnecessary complexity** | the same result with fewer moves: a new mechanism where one exists (reuse-first), a layer without a second client, configuration for a single case. Does each responsibility belong in its module? Do dependencies use contracts rather than internals? Does each rule live in one place? Cite a concrete cost or wrong outcome for each finding. Naming a principle alone is insufficient. |
| **Edge cases** | empty / boundary / duplicate data, repeated and concurrent invocation, dependency failure, partial application midway through a step. When the plan adds or changes a server, database, queue or cache: what load and data volume does it expect, and where do those numbers come from? How stale may the data it serves be? What happens when work arrives faster than it is processed, or when a failed cache sends its full load to the source? Report a missing answer only with a concrete scenario. For any other plan, skip only these load, staleness and overload questions. |
| **Claims** | every factual claim the plan makes about code, files, behavior or existing mechanisms. Read across the repository as needed and return a claim ledger with `TRUE`, `FALSE` or `UNVERIFIABLE` and `file:line` evidence per claim. For `UNVERIFIABLE`, cite the closest checked source or the plan line and name the missing evidence. Does each performance claim or optimization step cite a prior measurement or schedule one before implementation? Scheduling is enough only if the plan does not rely on the figure before measurement. |

The Logical gaps and Edge cases lenses apply this check. Compare the pinned request and the plan with actual entry points and the author’s route evidence. Try to break every promise on each applicable route using the supplied examples. An omitted route or a broken or unshown promise is a `decision` finding.

A relied-upon `FALSE` claim is blocking. A relied-upon `UNVERIFIABLE` claim is blocking until verified or accepted by the owner.

Before the first round, one more fresh agent prices what the plan could drop and what each cut would lose, as
[easier routes](references/easier-routes.md) describes. It prices and decides nothing; its routes are not findings and
are not merged with them. Count it apart from the lenses (`routes: 1 launched / N returned`); a pass that does not
return gets the same single retry, and if it is still empty the round record says the routes pass did not run. That
leaves the plan unpriced, not the lens gate red.

Each finding returns in a fixed format:

```
[lens] <title>
where:      <plan section or line>
scenario:   <inputs or steps → the wrong outcome or the extra cost>
why:        <which decision in the plan it indicts>
action:     <change to the plan — not the code>
weight:     blocking | non-blocking
class:      decision | completeness | wording
provenance: plan | seam
```

`decision` changes what gets built; `completeness` is a case the plan does not cover; `wording` is the plan saying it
badly. `plan` means the flaw is in the plan's original argument; `seam` means it lives in text a previous round's fix
added. Weight says whether the result is wrong; class and provenance say whether the finding earns another round (§5).
They are separate from the disposition the author records under "Clean critic input" below (actionable, contract
misunderstanding, accepted tradeoff, unsupported).

**Blocking** = this point in the plan leads to an incorrect result or rework.
**Non-blocking** = costs extra, but the result will be correct.


### A lens that did not return

A subagent may fail due to infrastructure, be skipped, or return `null`. This is **not** “clean” —
it is a lens that did not run, and silence makes it look exactly like a clean result.

1. Count returned verdicts against launched lenses **numerically**: `5 launched / N returned`.
   State the discrepancy before consolidating findings.
2. Read the missing lens's working file first. One bounded authorized retry with a fresh clean context and an adequate reviewer; the model may stay the same. If the file holds partial findings, the retry continues from it instead of repeating them.
3. Empty again → **gate red**, and the summary names the missing lens.

Reviewer capability and lens independence: [model roles](../../../rules/multi-model-roles.md#3-independence-rule). A fresh clean-context subagent is mandatory. Inheriting authoring history does not count as a lens; using the same adequate model in an independent context does.


## 3. Consolidate

- Collapse duplicates across lenses into one finding, retaining how many lenses saw it
  (a finding from two lenses carries more weight than two separate ones).
- Sort blocking first.
- Turn each blocking finding into a plan edit — and name the changed line.


## 4. Completion

The skill is complete when **all** of the following hold:

- [ ] State the count for all five lenses (`5 launched / N returned`). Handle discrepancies using “a lens that did not
      return”: either retry produced a verdict, or the gate is red with the lens named.
- [ ] Every returned lens supplied ≥1 finding or an explicit “clean, because <what exactly was checked>”.
- [ ] The Claims ledger covers every factual claim, and all relied-upon `FALSE` claims are corrected or no longer needed.
- [ ] Every finding has a weight.
- [ ] Every blocking finding is either incorporated into the plan or recorded as deliberately accepted — with a reason.
- [ ] State the final count of open blocking findings (zero → plan ready for `plan-defense`).
- [ ] The round and the loop's end state are recorded (§5).


## 5. Rounds and stop

A plan edit that changes a decision (a material change in the
[pre-code checkpoint](../../../ai-factory/pre-code-checkpoint.md) sense) owes a fresh critique of the affected scope.
A wording or completeness fix made after a round does not.

Re-check every agreed promise × route pair after each completed fix batch, including the terminal batch. Use the assigned independent checker or a recorded author check when independent review is justifiably N/A. Give each pair a result and record the results before stopping or rebinding. Keep the gate unresolved: a required check without a checker stays open. This check does not start a fresh full critique or change which edits earn one.

For an unfinished batch, all pairs stay pending on a partial return. Use the working file for one bounded retry in a fresh context. If it finishes, re-check the completed batch; if still incomplete, block for the owner. Independent rechecks use completed deltas.

- **No scenario, no finding.** A finding that cannot name inputs or steps leading to a wrong outcome or an extra cost is dropped, not
  softened into a non-blocking one.
- **What earns a round.** `decision` findings do. A `decision` finding with provenance `seam` earns one only when the
  previous fix is actually broken; otherwise fix it in place or reject it with a reason. `completeness` and `wording`
  findings are fixed in one batch, or deferred to the task, without another round. A blocking finding still has to be
  resolved before the stop: batch-fixed, accepted by the owner with a reason, or taken to court.
- **Diagnose the loop.** From round 2 on, the consolidated result opens with one line:
  `Convergence: r<N>, yield <decision findings per round, e.g. 5→3→1>, seam share <seam findings>/<all findings>`.
  The loop is **churning** when the seam share is at least half and the yield has stopped falling: the critique is
  attacking its own fixes, not the plan. Churning or a round with zero `decision` findings is the signal to stop
  after the batch fix; an open blocking finding still has to be resolved first, as above.
- **Stop** when no blocking finding is open, or when a round brings no new cited evidence
  ([adversarial core](../../../ai-factory/adversarial-core.md) rule 7).
- **Replacement text** for the plan is written in the target section's own register: a decision section states the
  decision and its reason timelessly, never as a narration of what changed in which round. The correction trail
  belongs in the round record.
- **Record every round** in the plan's existing record: `launched / returned`, blocking and non-blocking counts, and
  each rejected finding with its reason. A recorded rejection is not raised again without new evidence. A finding the
  author disputes goes to [court](../../court/SKILL.md), not to another round.
- **Write the end state**, never let the loop lapse: `critiqued ×K, 0 blocking open`, or
  `critique overridden by <owner>: <reason>`.
- **Read raw.** The authoring session gives the owner the findings file by path and reports counts and finding IDs;
  it does not paraphrase, soften or merge the findings. The critic's task names the artifact, its contract and the
  lens, and nothing about what to find or skip.

During the critique, consult the shared [reference anti-patterns](../../../ai-factory/reference-anti-patterns.md) for the 4-field template and the cross-cutting rules (no invented exceptions). The five-lens catalog above is this skill's domain anti-pattern set.

## Clean critic input

Give the selected independent critic the exact artifact, accepted contract, scoped snapshot and raw supporting evidence. Keep the author's proposed verdict, persuasive summary and private reasoning out of the initial packet; preserve relevant factual constraints and raw prior findings. Classify findings as actionable, contract misunderstanding, accepted tradeoff or unsupported, with evidence for each disposition. This refines the existing four-lens/local reviewer route; it does not authorize duplicate reviewers, a different model, paid API fallback or an automatic review loop. Missing authorized execution remains BLOCKED.

Adaptation source: [doubt-driven-development](https://github.com/addyosmani/agent-skills/blob/aeac41d4d005999432bb7312f7ff06383a91d59d/skills/doubt-driven-development/SKILL.md), MIT; [license](LICENSE.addyosmani).
