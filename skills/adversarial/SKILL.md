---
name: adversarial
description: "Picks colosseum, debate or court for your input, states the cost, and runs it; chains modes when you ask."
disable-model-invocation: true
---

# Adversarial — pick the mode, then run it

One entry for the three adversarial modes. It reads the shape of the input, names the fitting mode with its cost,
and runs that mode. Rules shared by all modes live in the [adversarial core](../../ai-factory/adversarial-core.md).

## 1. Pick the mode

| Input shape | Mode |
|---|---|
| Two or more ready candidates (ideas, designs, fixes), one must be chosen | [colosseum](../colosseum/SKILL.md) |
| An open question with no ready answers, or positions to argue | [debate](../debate/SKILL.md) |
| One artifact or claim to check against rules, or an author disputing a review finding | [court](../court/SKILL.md) |

Run the baseline first (core rule 1): when a check answers the input, report it and stop. When the input fits two
rows, ask the user one question naming the two modes and what each would return.

Done when: one mode is chosen, or the baseline answered, or the user was asked to choose.

## 2. State the choice

Tell the user the chosen mode, the input shape that chose it, and the cost line from that mode's launch step
(core rule 10).

Done when: mode, reason and cost are stated.

## 3. Run the mode by reading it

User-invoked skills cannot invoke each other, so this skill reads the chosen mode's `SKILL.md` and follows it.
Resolve this skill's real location first (realpath of its base directory,
[agent entry](../../rules/agent-entry.md) §5), join `../<mode>/SKILL.md` to that real path, read the whole file, and
follow its steps from step 1, including its launch question.

Done when: the chosen mode's completion checklist is met, or the run stopped at an owner question or BLOCKED.

## 4. Chain on request

Chain only when the user asks for it. Each stage is a full run of its mode with its own launch question; the
previous stage's output, pinned, becomes the next stage's input. Typical chains:

- **colosseum → court**: the winner is the accused, tried against the law before adoption.
- **debate → court**: the conclusion is the accused claim.

A stage that ends BLOCKED or at an owner question stops the chain until the user answers.

Done when: every requested stage has its report, or the chain stopped with the stage and reason named.

## Output

```
mode:    <colosseum | debate | court>   chosen because: <input shape>
cost:    <cost line from the mode's launch step>
chain:   <stage 1 mode → stage 2 mode …, or none>
<each stage's report, in the format of its mode>
```
