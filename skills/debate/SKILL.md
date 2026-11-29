---
name: debate
description: "Runs a hard debate on an open question between assigned advocates, then a clean finalizer writes the best-supported conclusion, with dissent."
disable-model-invocation: true
---

# Debate — advocates argue, a finalizer concludes

An open question ("what is the best answer?") gets two or more **advocates**, each assigned a position, who attack
each other's arguments with evidence. A clean-context **finalizer** then writes the conclusion.

The **finalizer is not a judge**. A judge applies a fixed standard to fixed options and picks one; the finalizer
weighs the arguments that survived attack and writes the best-supported conclusion, which may merge positions or go
beyond them, and it must say what stays disputed. It may also conclude "no decision" and hand the question to the
owner. Ready candidates that need one winner belong to [colosseum](../colosseum/SKILL.md); one artifact checked
against rules belongs to [court](../court/SKILL.md).

The shared rules live in the [adversarial core](../../ai-factory/adversarial-core.md); every step below applies them.

## 1. Frame

Write the question in one sentence. Run the baseline (core rule 1): when a test, measurement or lookup answers it,
report that instead of a debate. Take the positions the user gave; when the user gave only the question, draft two
or more distinct positions that each answer it. Label positions `A`, `B`, `C`… in a random order (core rule 5). Write
and freeze the criteria a good answer must meet, from the task and the owner's decisions (core rule 3).

Done when: the question, the labelled positions and the frozen criteria are written, and the baseline is recorded as
"decides" or "does not decide, because …".

## 2. Launch question

Show the user the positions and state the cost line (core rule 10): advocates × rounds, plus two finalizer calls.
Default: two advocates, one opening and one rebuttal round. Ask, in the same message, for the closer (core, closer
selection), and whether to edit the positions or raise the number of advocates or rounds.

Done when: the user answered the closer choice and confirmed positions and size.

## 3. Advocates argue

Launch one advocate per position (core rule 2) with the question, the criteria, its assigned position and its own
working file.

- **Opening**: each advocate's independent case, every claim cited (core rule 4), within the cap. Openings are
  written without seeing each other and stay on record unchanged.
- **Rebuttal rounds**: each advocate receives the other advocates' latest submissions, anonymized, and must
  (a) attack them with cited evidence, (b) answer every attack on its own case, and (c) state each concession
  explicitly.

Apply the stop and position-change rule and count `launched / returned` per round (core rules 7 and 8).

Done when: every planned round has run or stopped early with the reason written, and every advocate has an opening
plus a submission or a recorded forfeit for each round.

## 4. Finalize

Launch the finalizer in a clean context; it never acted as an advocate. It receives the question and criteria
first, then the anonymized transcript. It runs twice, once with the advocates in label order and once in reverse
(core rule 6); the conclusion counts only if both readings reach it.

The finalizer:

1. checks the citations it relies on (core rule 4) and marks every argument **survived** (cited, verified, its
   attacks answered), **refuted** (a cited attack it did not answer, or a citation that fails) or **unsupported**
   (uncited);
2. writes the conclusion from survived arguments only; it may adopt one position, merge several, or state a new one
   that the survived arguments support;
3. lists the **dissent**: every survived argument the conclusion overrides, with the reason it was outweighed;
4. lists the **open points**: what stays disputed and which evidence would settle each;
5. returns **no decision → owner** when the survived arguments do not support one conclusion, or the two readings
   disagree (core rule 9).

Done when: both finalizer readings returned, every argument carries one mark, and the conclusion is either stated
with dissent and open points or returned as no decision with the owner question.

## 5. Report

```
<report header from the adversarial core>
question:    <one sentence>
positions:   A — <…>; B — <…>; …
conclusion:  <the conclusion | no decision → owner>
because:     <survived arguments it rests on, with citations>
new position: yes | no
dissent:     <label: survived argument overridden — why outweighed>, or none
open points: <point — evidence that would settle it>, or none
refuted:     <label: argument — the attack or failed citation that refuted it>
readings:    order 1 → <conclusion>, order 2 → <conclusion>
owner:       <owner question, or none>
```

## Completion

- [ ] The report header is complete and `launched / returned` matches for every round and both finalizer readings.
- [ ] The finalizer argued no position, and the conclusion rests only on survived, cited arguments.
- [ ] Dissent and open points are each listed or stated as none.
- [ ] A conclusion that differed between the two readings went to the owner.
