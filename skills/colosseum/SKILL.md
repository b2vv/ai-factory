---
name: colosseum
description: "Picks exactly one winner from the candidates you give: champions argue, a clean judge decides each bout in both orders."
disable-model-invocation: true
---

# Colosseum — one winner among N candidates

Candidates that already exist (ideas, designs, fixes) fight until **exactly one winner** remains. One **champion** per
candidate argues for it; a clean-context **judge** decides each **bout** (one pairwise comparison against the frozen
rubric, run in both orders). The judge only picks: it never merges candidates or invents a new one. An open question
with no ready candidates belongs to [debate](../debate/SKILL.md); one artifact checked against rules belongs to
[court](../court/SKILL.md).

The shared rules (baseline, clean contexts, rubric, evidence, anonymity, swap, rounds, accounting, escalation, cost,
closer selection, report header) live in the [adversarial core](../../ai-factory/adversarial-core.md); every step
below applies them. `[Sn]` marks a source from the core's list.

## 1. Intake

Take the candidates exactly as the user gave them: no merging, no dropping without the user's choice (size budget, §2). Label them `A`, `B`, `C`… in a
random order (core rule 5). Run the baseline (core rule 1): when a test or measurement already separates the
candidates, report that result instead of a fight. Write and freeze the rubric (core rule 3): numbered criteria from
the task and the owner's decisions, each observable.

Done when: every candidate has a label, the baseline is recorded as "decides" or "does not decide, because …", and
the rubric is frozen.

## 2. Launch question

Choose the format by candidate count N:

- **N ≤ 4: round-robin.** Every pair meets once: N(N−1)/2 bouts, each judged in both orders.
- **N ≥ 5: knockout.** Random bracket; a bye goes to a random candidate when N is odd at a stage; N−1 bouts in
  total including the final, each judged in both orders. [S18]

State the cost line (core rule 10) with the **cost per candidate**: one champion × rounds, plus the judge calls in
which it appears (round-robin: 2(N−1); knockout: 2 per bout it reaches). Then the totals: champions × rounds and all
judge calls (round-robin N(N−1); knockout 2(N−1)). Ask, in the same message, for the closer (core, closer selection)
and whether to change rounds or the length cap.

**Size budget.** The candidate count has no fixed cap, but tokens run out fast, so the default budget depends on the
cost of the models the user picks for champions and judge:

| Models | Default budget |
|---|---|
| expensive (the most capable tier this session offers, or an external agent such as Codex) | up to 4 candidates |
| cheap (a lower-cost tier) | up to 8 candidates |
| mixed (cheap champions, expensive judge) | up to 6 candidates |

When N is above the budget, say so with the totals and let the user choose one: shortlist the candidates
themselves; a **screening** pass (one clean judge call per candidate scores it against the rubric, the top ones up to
the budget enter the fight, the screened-out ones are listed with their scores); or confirm the full N explicitly.
Screening only narrows the field; it never merges or rewrites a candidate.

Done when: the user answered the closer choice and confirmed the size, and any N above the budget has the user's
explicit choice (shortlist, screening or full N).

## 3. Champions argue

Launch one champion per candidate (core rule 2), each with the rubric, its own candidate and its own working file.

- **Opening**: the champion's case for its candidate, criterion by criterion, every claim cited (core rule 4),
  within the cap.
- **Rebuttal**: each champion receives the opponents' openings, anonymized (round-robin: all opponents; knockout:
  the opponent of its current bout) and attacks them with evidence, answering the attacks it expects on its own case.

Apply the stop and position-change rule and count `launched / returned` per round (core rules 7 and 8).

Done when: every champion has an opening and a rebuttal or a recorded forfeit, and the per-round counts are written.

## 4. Bouts

For each bout, launch the judge in a clean context twice: once with the pair as `X, Y`, once as `Y, X` (core rule 6).
Each call receives the rubric first, then the two anonymized cases with their rebuttals. The judge checks the
citations it relies on, writes the evidence per criterion, then names the bout winner. [S16, S17]

- Both orders name the same candidate → that candidate wins the bout.
- The orders disagree → the bout is a **tie**.

Round-robin ranks by bout wins. Equal wins → the head-to-head bout between them decides; a tie there, or a cycle
(A beats B, B beats C, C beats A) → owner question (core rule 9). Knockout: the bout winner advances; a tied bout →
owner question for that bout before the bracket continues.

Done when: every scheduled bout has two judge verdicts or an owner answer, and exactly one candidate is undefeated
in the ranking or the bracket.

## 5. Verdict

Write the report in the format below. Each losing candidate gets the reason it lost: the rubric criterion, the cited
evidence, and the bout that decided it.

```
<report header from the adversarial core>
format:   round-robin | knockout
winner:   <label> — <candidate, as the user gave it>
why:      <the criteria it won on, with cited evidence>
losers:
  <label> — lost bout <label vs label> on criterion <n>: <cited evidence>
  …
bouts:    <label vs label>: order 1 → <label>, order 2 → <label>, result <label | tie → owner>
owner:    <open owner question, or none>
```

## Completion

- [ ] The report header is complete and `launched / returned` matches for every round and every judge call.
- [ ] Exactly one winner is named, or the run is stopped at an owner question or BLOCKED, with the reason.
- [ ] Every losing candidate has a criterion, cited evidence and the deciding bout.
- [ ] Every counted bout win held in both orders.
