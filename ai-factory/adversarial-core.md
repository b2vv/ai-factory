# Adversarial core — shared rules for colosseum, debate and court

The single source of the rules that the three adversarial skills ([colosseum](../skills/colosseum/SKILL.md),
[debate](../skills/debate/SKILL.md), [court](../skills/court/SKILL.md)) and their entry skill
([adversarial](../skills/adversarial/SKILL.md)) share. Each skill holds only its own steps and output and points here.
It is a plain file because user-invoked skills cannot reach one another's text.

Terms used below:

- **Coordinator**: the session running the skill. It frames the subject, launches agents, counts them and reports.
  It never issues the closing verdict.
- **Participant**: an agent that argues an assigned side (champion, advocate, prosecutor, defense).
- **Closer**: the agent that closes the run (colosseum judge, debate finalizer, court judge). It argues no side.
- **Round**: one turn in which every participant submits once.

Source numbers `[Sn]` refer to the list at the end of this file.

## The ten rules

1. **Baseline first.** If the answer is checkable (a test, a measurement, a spec or contract lookup), check it and
   stop. If several independent answers are cheap, take N independent answers and a majority vote. Use an adversarial
   mode only for a judgment call where critique can surface evidence the closer would miss alone: debate helps a judge
   with an information or verification gap and does not reliably beat voting otherwise. [S5, S6, S7, S8, S9, S20]
2. **Clean, separate contexts.** Every participant and the closer is its own subagent with a clean context and its
   own working file ([agent stream-to-file](../rules/agent-stream-to-file.md) §2). The coordinator assigns each side;
   a participant argues the side it was given. The same adequate model may fill every role in separate contexts
   ([model roles](../rules/multi-model-roles.md#3-independence-rule)); the closer authored no position. Parallel
   participants keep a ledger per [subagent orchestration](../rules/subagent-orchestration-ledger.md). [S2, S12]
3. **Rubric before arguments.** Before any position is written, the coordinator writes the standard (colosseum: rubric;
   debate: criteria a good answer must meet; court: the law) from the task and the owner's decisions, and freezes it.
   The closer reads it first and weighs only against it; participants receive it with their brief. [S13, S14, S21]
4. **Evidence rule.** Every claim cites `file:line`, a command with its output, or a primary source (link and a short
   quote). An uncited claim weighs zero. The closer opens each citation it relies on before weighing it, and a
   citation that does not say what was claimed discredits that argument. The closer writes the evidence it found
   before its decision. [S6, S14, S19]
5. **Anonymity and length cap.** The closer sees positions labelled `A`, `B`, `C`… in a random order, never by
   author, model, order of creation, "ours", or stated confidence. Each submission stays within the cap the
   coordinator sets at launch (default 400 words per submission). [S12, S13, S15]
6. **Position swap.** Every pairwise judgment in colosseum, and the finalizer's reading in debate, runs in both
   orders; a result counts only if it holds in both. A result that changes with the order is a tie, not a win.
   [S13, S14, S17]
7. **Rounds, stop and position change.** Default: one opening round, then one rebuttal round. The user may raise the
   number of rounds and of participants at launch. Stop before the planned last round when a round brings no new cited
   evidence, since extra rounds can lower accuracy. A participant changes its position only with a stated reason and
   new cited evidence; opening positions stay on record unchanged. [S2, S9, S10, S11]
8. **Accounting.** Report `launched / returned` per round, numerically. A participant that returns nothing: read its
   working file first, then one bounded retry in a fresh clean context; still empty → it forfeits that round, its
   earlier submissions stand, and the report names it. A forfeit is never counted as agreement or concession. A closer
   that returns nothing after its retry → the run is **BLOCKED**; the coordinator does not close it itself.
   ([agent entry](../rules/agent-entry.md) §2, [model roles](../rules/multi-model-roles.md#3-independence-rule))
9. **Owner escalation.** A split or low-confidence close goes to the owner as one question with the options and their
   evidence: a result that flips under swap, a tie the skill's tie rule leaves open, a closer that says it cannot
   decide, or a conclusion that would contradict an owner decision. [S9, S14]
10. **Cost line before launch.** Before launching anything, state `agents × rounds` and the closer calls, and propose
    the smallest form that answers the question; launch after the user confirms. A multi-agent run costs several
    times a single review (about 15× tokens in one reported system). [S20, S21]

## Closer selection

Ask the user at launch, in the same message as the cost line, which closer to use:

- **Another agent (Codex)**: offer it only when this session already lists an integration for it (for example a Codex
  plugin's rescue agent or command among the available agents or skills). The kit ships no Codex integration; use
  what exists and install nothing. A closer from another provider lowers self-preference toward the participants'
  model. [S15]
- **Another model in a clean context**: an adequate model other than the participants' model, when available.
- **The same model in a clean context**: always available; anonymity (rule 5) carries the bias guard.

Propose the first available option as the default and record the chosen binding in the report. A chosen closer that
turns out unavailable → BLOCKED and ask again; substitute only with the user's answer
([model roles](../rules/multi-model-roles.md) §2.1).

## Report header

Every mode's output starts with these lines, then the mode's own format:

```
mode:      colosseum | debate | court
subject:   <what was decided, pinned: file, commit, or the user's text>
standard:  <rubric | criteria | law sources, as frozen at launch>
closer:    <binding chosen at launch>
rounds:    <planned> planned / <run> run (stopped early: yes|no, why)
accounting: round 1 <launched>/<returned>; …; closer <launched>/<returned>; forfeits: <names or none>
```

## Sources

Primary sources as verified (arXiv abstract or official page) in the T38 research, November 2026.

- S1. Du et al. 2023, Multiagent Debate — https://arxiv.org/abs/2305.14325
- S2. Liang et al. 2023, MAD / Degeneration-of-Thought — https://arxiv.org/abs/2305.19118
- S3. Chan et al. 2023, ChatEval — https://arxiv.org/abs/2308.07201
- S4. Irving, Christiano, Amodei 2018, AI safety via debate — https://arxiv.org/abs/1805.00899
- S5. Michael et al. 2023, Debate Helps Supervise Unreliable Experts — https://arxiv.org/abs/2311.08702
- S6. Khan et al. 2024, Debating with More Persuasive LLMs… — https://arxiv.org/abs/2402.06782
- S7. Kenton et al. 2024, Scalable oversight with weak LLM judges — https://arxiv.org/abs/2407.04622
- S8. Smit et al. 2023/24, Should we be going MAD? — https://arxiv.org/abs/2311.17371
- S9. Choi, Zhu, Li 2025, Debate or Vote — https://arxiv.org/abs/2508.17536
- S10. Wynn, Satija, Hadfield 2025, Talk Isn't Always Cheap — https://arxiv.org/abs/2509.05396
- S11. Yao et al. 2025, Peacemaker or Troublemaker — https://arxiv.org/abs/2509.23055
- S12. Choi, Zhu, Li 2025, When Identity Skews Debate — https://arxiv.org/abs/2510.07517
- S13. Zheng et al. 2023, Judging LLM-as-a-Judge — https://arxiv.org/abs/2306.05685
- S14. Wang et al. 2023, LLMs are not Fair Evaluators — https://arxiv.org/abs/2305.17926
- S15. Panickssery, Bowman, Feng 2024, LLM evaluators favor their own generations — https://arxiv.org/abs/2404.13076
- S16. Qin et al. 2023, Pairwise Ranking Prompting — https://arxiv.org/abs/2306.17563
- S17. Liusie, Manakul, Gales 2023, LLM Comparative Assessment — https://arxiv.org/abs/2307.07889
- S18. Sandan, Dinh, Niehues 2025, Knockout LLM Assessment — https://arxiv.org/abs/2506.03785
- S19. McAleese et al. 2024, LLM Critics Help Catch LLM Bugs — https://arxiv.org/abs/2407.00215
- S20. Anthropic 2024, Building effective agents — https://www.anthropic.com/engineering/building-effective-agents
- S21. Anthropic 2025, Multi-agent research system — https://www.anthropic.com/engineering/multi-agent-research-system
