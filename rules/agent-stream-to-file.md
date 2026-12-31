---
title: Agent stream-to-file — every agent writes its progress to its own file so a failure does not erase its work
---

> **Historical English adaptation — authored derivative.** Historical source: an earlier private revision of this kit. Original SHA256: `4b35270e78dc9bfdf2ff849cfeca28266649e40dc380c0e2ef2aaa0c6110a7e0`. Source base: `2c0960885926075502a319a19eafbed901690dde`. The immutable source at this commit and hash remains the historical reference; the [current in-repository document](agent-stream-to-file.md) is an English adaptation. Historical assertions, statuses, examples, and limitations are retained; this document does not establish current policy, execution evidence, or activation. Current labels, placeholders, and section navigation are English; local-project links remain removed.

# 🧵 Agent stream-to-file

Cross-project rule: **a subagent that crashes must leave something from which work can resume.**
Applies to the `Agent` tool, `Workflow` `agent()` and any manual orchestration.

---

## 1. Why — and why the existing transcript is not enough

For the two series of crashes and the dispatch fix, read the [failure history](reference/agent-stream-to-file/background.md).

---

## 2. The rule

**Every dispatch carries the path to a working file and requires writing to it during the work, not at the end.**

The agent prompt contains the following. Use the record labels `FACT:`, `DECISION:`, `NEXT:` and
`QUESTION:`.

```
WORKING FILE: <path>
Append to it AFTER EVERY STEP — do not accumulate everything for the final answer, and do not rewrite
the entire file (append, not rewrite). If you are interrupted, this file will remain the only work trail.
Final answer = a concise summary of the file.

**First entry immediately, before the first tool:** a `NEXT:` line with what you intend to check.
Then record what is expensive to reconstruct:
- FACT: verified in code <exactly what, path:line> — before it becomes a conclusion;
- DECISION: <what was chosen>, because <reason> — before writing the section that carries it;
- NEXT: <what you intended to do next> — the most useful line if the agent dies;
- QUESTION: <what remains unresolved>.
```

**Why these four.** The harness transcript records **tool calls** — it cannot reconstruct the work.
What is expensive to reproduce is not commands but verified facts and accepted decisions; the “NEXT”
line turns an interruption from “start over” into “continue here”.

**Where the file lives**

| Context | Path |
|---|---|
| Pipeline step (`spec-flow`, waves) | `.scratch/agents/<run>/agent-<role>-<n>.md` under the project root |
| Ad-hoc subagent | `.scratch/agents/<run>/agent-<role>.md` under the project root |
| Multiple lenses for one step | a separate file per lens — a shared file will collide in a race |

The path placeholders above identify the run, agent role and agent number. For ad-hoc work with no project
root, use an OS temporary directory. Store durable results in the task artifact directory and link them from the task record.

**Parallel agents write to different files.** One file for two agents = a corrupted file; this is not
a recommendation but a consequence of having no locking.

---

## 3. What the orchestrator does

1. **Creates the path before dispatch** (the directory must exist) and puts it in the prompt.
2. **After `null` / a crash — reads the working file first**, rather than restarting blindly:
   - file empty → the agent accomplished nothing; retry according to
     [[multi-model-roles]] §3 (once, adequate capability and clean context; same model allowed);
   - file has partial findings → retry with an **addition to the prompt**: “here is what you already
     found (path); continue from here, do not repeat it”.
3. **Does not confuse this with the ledger.** The ledger ([[subagent-orchestration-ledger]]) answers
   “which task is complete”; the working file answers “what the agent had time to think through”.
   Different questions, different files.
4. **Cleans up afterward**: working files are disposable after successful completion and after recording durable results.

---

## 4. Who needs this most

For examples by role, see [who risks losing findings](reference/agent-stream-to-file/background.md#4-who-needs-this-most).

---

## 5. Limits

- **The guarantee begins with the first flush, not with launch.** Observed: an agent died on an API error
  **before** the first write — no file was created at all, no trail. That is why the first entry
  (`NEXT:` with the verification plan) is made before the first tool: it costs one line and avoids
  “it died — and we do not even know what it intended to do”.
- For the orchestrator, this has a simple implication: **missing or empty file = agent did not run**
  ([[multi-model-roles]] §3, retry once with an adequate reviewer in a clean context (same model allowed)). Do not try to guess what it accomplished.
- The rule does **not** apply to trivial single-step agents (one answer to one question without
  research): the file costs more than the work it saves.
- The file is **not** a replacement for the final answer. The orchestrator reads the answer; the file
  is needed only when there will be no answer.
- Do not try to read `<session-tmp>/tasks/<agentId>.output` instead — its size is the very reason
  this rule exists.

## 🔗 Related

- [[multi-model-roles]] §3 — `null` = lens did not run; retry once with an adequate reviewer in a clean context (same model allowed).
- [[subagent-orchestration-ledger]] §1 — durable task ledger; §3 — brief-file handoff (input),
  whereas this rule concerns output.
