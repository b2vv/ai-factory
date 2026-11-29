---
name: court
description: "Tries one artifact or claim against written law: a prosecutor files cited charges, the defense answers each, a clean judge rules per charge."
disable-model-invocation: true
---

# Court — charges, defense, ruling per charge

Court asks a closed question: **does this artifact violate this law?** The **accused** is one pinned artifact or
claim (a plan, a commit or diff, a file, a review finding, a decision). A **prosecutor** files charges, the
**defense** answers each one, and a clean-context **judge** rules on every charge separately. The judge rules only:
it writes no new design. An open question belongs to [debate](../debate/SKILL.md); several ready candidates belong
to [colosseum](../colosseum/SKILL.md).

Court is the standard route when an author disputes a review finding: the finding becomes the charge, the reviewer's
evidence goes to the prosecutor, the author's case to the defense.

The shared rules live in the [adversarial core](../../ai-factory/adversarial-core.md); every step below applies them.
Position swap (core rule 6) does not apply: the roles are asymmetric and the judge rules per charge, not per pair.

## Law and burden

The **law** is written sources only, in this precedence (highest first):

1. **Owner decisions** (recorded in the task record, an ADR or the owner's own words in the conversation).
2. **Written requirements and contracts** (spec, acceptance criteria, API or data contracts, the task record).
3. **Skill and kit rules** (the project's `AGENTS.md`, the kit's rules and skills).
4. **General best practice**, admissible only with a cited primary source.

A higher source outranks a lower one: a charge built on a lower source fails where a higher source explicitly
permits the act. A best-practice charge never outranks levels 1–3.

The **burden of proof is on the prosecution**. A charge that the evidence does not establish is **not proven**,
whatever the defense said or left unsaid.

## 1. Docket

Pin the accused (path and commit, or the exact text). Collect the applicable law by level, each source with its
path or link. Run the baseline (core rule 1): a charge that one test or lookup settles is settled by running it, and
the result goes into the docket as evidence. This docket is the frozen standard (core rule 3).

Done when: the accused is pinned, every law source carries its level and location, and baseline results are recorded.

## 2. Launch question

State the cost line (core rule 10): prosecutor and defense × rounds, plus one judge call. Default: charges, one
defense answer, one prosecution reply. Ask, in the same message, for the closer (core, closer selection), and whether
to raise the number of rounds.

Done when: the user answered the closer choice and confirmed the size.

## 3. Charges

Launch the prosecutor in a clean context (core rule 2) with the docket and its own working file. It files numbered
charges; each charge names:

```
charge <n>: <what in the accused violates the law>
law:        level <1-4> — <source and the exact line or quote>
evidence:   <file:line | command and output | primary source link>
```

A charge without a law citation or without evidence is filed as it stands; the judge dismisses it in step 5.

Done when: every charge carries the three fields, or the prosecutor returned "no charges, because <what was checked>".

## 4. Defense

Launch the defense in a separate clean context with the docket, the charges and its own working file. For every
charge it either **rebuts** (counter-evidence, a higher source that permits the act, a citation that does not say
what the charge claims, the act lies outside the accused) or **concedes**. The prosecutor may then reply once to
the rebuttals; further rounds follow core rule 7. Count `launched / returned` per round (core rule 8); a silent
defense forfeits, and its charges still need proof.

Done when: every charge has a rebuttal, a concession or a recorded forfeit, and the reply round has run or stopped
with the reason.

## 5. Ruling

Launch the judge in a clean context; it argued no side. It receives the docket (law first), then the charges, the
defense and the reply. Authors appear only as "prosecution" and "defense" (core rule 5). For each charge it opens the
cited law and evidence (core rule 4), writes what it found, and rules:

- **proven**: the law applies at its level, the evidence is verified, and the rebuttal fails; it states the
  **required fix**, the smallest change that makes the accused comply;
- **not proven**: the evidence is missing, fails verification, or the rebuttal stands;
- **dismissed**: no law cited, the law is outranked by a higher source, the act lies outside the accused, or the
  charge duplicates another.

A conceded charge is still ruled on its evidence. A charge where the precedence does not settle a conflict between
sources, or the judge cannot decide → owner question (core rule 9).

Done when: every charge has exactly one ruling with the evidence the judge checked, and every proven charge has a
required fix.

## 6. Report

```
<report header from the adversarial core>
accused:  <path@commit | text>
law:      <sources by level>
| # | charge | law (level, source) | defense | ruling | required fix |
|---|---|---|---|---|---|
| 1 | <…> | <2, spec §3> | rebutted / conceded / forfeit | proven / not proven / dismissed | <fix or —> |
proven: <n>  not proven: <n>  dismissed: <n>
owner: <owner question, or none>
```

When Court settles a disputed review finding: proven → the author applies the required fix; not proven or dismissed
→ the finding closes with this ruling recorded where the review lives.

## Completion

- [ ] The report header is complete and `launched / returned` matches for prosecutor, defense, reply and judge.
- [ ] Every charge has exactly one ruling: proven, not proven or dismissed.
- [ ] Every proven charge cites its law with level and has a required fix.
- [ ] No ruling rests on a lower source where a higher source permits the act.
