---
name: plan-critique
description: Critiques a completed plan through four independent lenses — AI-slop, logical gaps, unnecessary complexity, uncovered edge cases — and consolidates findings into blocking / non-blocking. Use as a gate after writing a plan or spec, before splitting into tasks, or on triggers "critique the plan", "stress-test the plan", "plan critique".
---


# plan-critique — four lenses on a plan

The gate between “plan written” and “execute the plan”. It differs from `grilling`: `grilling` asks
**you**, while this skill reads **the plan** and returns findings.

**Lens** is the central concept: four independent readings of the same text, each blind to
the rest. One reading “for everything bad” yields one finding and a feeling of completion; four narrow
readings yield four different ones.


## 1. Prepare the material

Input: the plan file (`plan.md`, `spec.md`, task). Add the context without which the lenses are blind:
repository briefing (`cto-research`), repository standards, existing mechanisms the plan could reuse.


## 2. Run four lenses in parallel

Each lens is **a separate subagent with clean context**, seeing the plan and context but not
the other lenses' conclusions. (When the user enabled orchestration, use the same fan-out through
`Workflow`; behavior is identical.) Each lens appends to its own working file per
[agent stream-to-file](../../../rules/agent-stream-to-file.md) §2 (`_agent-critique-<lens>.md`); lenses never share a file.

| Lens | What it looks for |
|---|---|
| **AI-slop** | plausible filler: invented abstractions for one call, ceremony without a user, steps restating the obvious, “for the future” without anyone requesting that future |
| **Logical gaps** | steps that do not follow from earlier ones: unstated prerequisites, state nobody establishes, wrong ordering, a gap between “we did X” and “therefore Y works” |
| **Unnecessary complexity** | the same result with fewer moves: a new mechanism where one exists (reuse-first), a layer without a second client, configuration for a single case; also price what the plan could drop and what each cut would lose (a cut that weakens an owner requirement goes back to the owner as an option with its price, never straight into the plan) |
| **Edge cases** | empty / boundary / duplicate data, repeated and concurrent invocation, dependency failure, partial application midway through a step |

Each finding returns in a fixed format:

```
[lens] <title>
where:   <plan section or line>
why:     <what specifically will break or cost extra>
action:  <change to the plan — not the code>
weight:  blocking | non-blocking
```

**Blocking** = this point in the plan leads to an incorrect result or rework.
**Non-blocking** = costs extra, but the result will be correct.


### A lens that did not return

A subagent may fail due to infrastructure, be skipped, or return `null`. This is **not** “clean” —
it is a lens that did not run, and silence makes it look exactly like a clean result.

1. Count returned verdicts against launched lenses **numerically**: `4 launched / N returned`.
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

- [ ] State the `launched / returned` count. Handle discrepancies using “a lens that did not
      return”: either retry produced a verdict, or the gate is red with the lens named.
- [ ] Every returned lens supplied ≥1 finding or an explicit “clean, because <what exactly was checked>”.
- [ ] Every finding has a weight.
- [ ] Every blocking finding is either incorporated into the plan or recorded as deliberately accepted — with a reason.
- [ ] State the final count of open blocking findings (zero → plan ready for `plan-defense`).
- [ ] The round and the loop's end state are recorded (§5).


## 5. Rounds and stop

A plan edit that changes a decision (a material change in the
[pre-code checkpoint](../../../ai-factory/pre-code-checkpoint.md) sense) owes a fresh critique of the affected scope.
A wording or completeness fix made after a round does not.

- **Stop** when no blocking finding is open, or when a round brings no new cited evidence
  ([adversarial core](../../../ai-factory/adversarial-core.md) rule 7). A finding that only appears at the seam of the
  previous round's fix earns another round when that fix is actually broken; otherwise fix it in place or reject it.
- **Record every round** in the plan's existing record: `launched / returned`, blocking and non-blocking counts, and
  each rejected finding with its reason. A recorded rejection is not raised again without new evidence. A finding the
  author disputes goes to [court](../../court/SKILL.md), not to another round.
- **Write the end state**, never let the loop lapse: `critiqued ×K, 0 blocking open`, or
  `critique overridden by <owner>: <reason>`.
- **Read raw.** The authoring session gives the owner the findings file by path and reports counts and finding IDs;
  it does not paraphrase, soften or merge the findings. The critic's task names the artifact, its contract and the
  lens, and nothing about what to find or skip.

During the critique, consult the shared [reference anti-patterns](../../../ai-factory/reference-anti-patterns.md) for the 4-field template and the cross-cutting rules (no invented exceptions). The four-lens catalog above (AI-slop, logical gaps, unnecessary complexity, edge cases) is this skill's domain anti-pattern set.

## Clean critic input

Give the selected independent critic the exact artifact, accepted contract, scoped snapshot and raw supporting evidence. Keep the author's proposed verdict, persuasive summary and private reasoning out of the initial packet; preserve relevant factual constraints and raw prior findings. Classify findings as actionable, contract misunderstanding, accepted tradeoff or unsupported, with evidence for each disposition. This refines the existing four-lens/local reviewer route; it does not authorize duplicate reviewers, a different model, paid API fallback or an automatic review loop. Missing authorized execution remains BLOCKED.

Adaptation source: [doubt-driven-development](https://github.com/addyosmani/agent-skills/blob/aeac41d4d005999432bb7312f7ff06383a91d59d/skills/doubt-driven-development/SKILL.md), MIT; [license](LICENSE.addyosmani).
