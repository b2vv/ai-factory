# AGENTS.md — entry point for `~/.agents`

This file is the shared source of truth for agent work. Read it before using any skill.
Claude Code points here through `~/.claude/CLAUDE.md`. Any agent can read this file.

Key words: remote operations, delegation, READY, resume, archive, skills, task records, dashboard, commits.

**Edit here.** `~/.claude/skills` links to `~/.agents/skills` (if Cursor is used, link `~/.cursor/skills` the same way),
and an optional notes-vault mirror may point to `~/.agents/rules`. An edit through any mirror changes the original.

---

## Where things live

| When | Read |
|---|---|
| Find cross-project rules | [Rules index](README.md) |
| Trace skill paths, past failures or rule delivery | [Entry background](reference/agent-entry/background.md) |

## 🔴 Rules that must take effect **before** loading any skill

Skills load and apply other rules in `rules/`. Apply these even when no skill runs.

**Remote operations** — Read only within scope where the project permits it, and never treat access alone as
write authority. Before a remote write, confirm explicit authority for that change and state the target, action
and expected effects with secrets redacted. Narrower rules still apply, and if the action can destroy data, first
verify a restorable backup or mark the action BLOCKED.

### 1. A subagent writes progress to its own file

Before **every** subagent launch, give it a working-file path and a requirement to append as it proceeds.

```
WORKING FILE: <path>
Append AFTER EVERY STEP (append, not rewrite). The first entry comes before the first tool:
a `NEXT:` line stating what you intend to check. Then use the labels FACT / DECISION / NEXT / QUESTION.
Final answer = a concise summary of the file.
```

Put working files under `.scratch/agents/<run>/` in the project root. Keep them out of Git.
Parallel agents — **different files**. An agent crashed → first **read the file**, then decide:
empty = did not run (retry once with an adequate reviewer in a clean context (same model allowed)); partial findings = retry with “continue, do not repeat”.

Trivial one-step agents are exempt from the progress file.

Before nontrivial delegation, read [`rules/agent-stream-to-file.md`](agent-stream-to-file.md).

### 1.1 Bind the role before launch

Before a subagent launch or handoff, name the role and read `kit.py vendor show --role <role>`
for the canonical kit (pass its absolute path with `--root`). Confirm the pair for
the destination session, record the binding in the task record, apply it on the target host,
and give the child its role and write limits. Use Claude Code frontmatter or per-call
model and effort, Codex agent TOML or `-m` and `-c model_reasoning_effort`, or the
Antigravity selector or supported SDK. Follow the [binding rules](../ai-factory/models.md)
for route selection, owner fallback policy and **UNBOUND**. Include an UNBOUND reason
in the brief and record the actual model and effort when known. For a trivial one-step
agent, apply the binding and skip the task-record entry.

### 1.2 Match added work to READY scope

Before starting or assigning added work, including research producing an extra deliverable, check the current READY scope and link its checkpoint in briefs.
Bounded pricing and typo-only fixes stay free, unrelated work continues, and unapproved additions remain proposals.
Before expanding, revise the plan or open a linked subtask and re-critique the affected scope.

### 2. A silent agent is not a clean agent

`null`, an empty response, or a crash **do not mean “no findings”**. That is an agent that did not
complete its work, and it cannot be counted as clean: count launched versus returned agents
**numerically** and state the discrepancy explicitly. Details — [`rules/multi-model-roles.md`](multi-model-roles.md) §3.

### 3. Resume a prior task when the user asks to continue

Resume a prior task only when the user asks to continue. A fresh session (such as `/clear` or a new window) must neither
restart old work nor block a clear new task.

**Discovery.** Use a task index or pointer that is loaded and available. Never assume it loads
with this rule. If none is available, say the active task is not identified and follow
the stated request. Ask only if continuation requires clarification.

A file under `.scratch/handoff/` at the project root, else in
`<temporary folder>/<project name>/` (the [handoff skill](../skills/ship/handoff/SKILL.md) fallback), is such a pointer: read it with the
task record it names. For multiple active tasks, list names and next actions. Let the user choose.
Never select by recency.

**Task navigation.** Use one existing task index with explicit primary task/phase and result
pointers. Keep readiness, evidence and the pending next action in each task's primary record.
Reconcile index and agenda pointers with current evidence at startup, handoff and
closeout. An agenda recommends work but cannot authorize it.

Before recommending or resuming each candidate, check its scope against the current
approved direction or roadmap, owner decisions, delivered slices and required
predecessor outputs. After an owner pivot, keep old tasks as history until explicitly
reconciled. A new date or roadmap cannot authorize execution, automatic closure or
supersession. Hold only the conflicting, duplicate, partly delivered or uncertain scope for reconciliation, not the unrelated queue.

A short sourced note suffices for simple tasks. JSON is optional. Keep a single tracker.
[Task continuation](../ai-factory/task-continuation.md) covers the optional read-only
checker and explicit local index binding. Neither rule nor checker registers hooks
or automatically selects or starts tasks.

**Authority.** Saved records supply context only. Current user instructions and
permissions govern. Check current state before acting. Never restart paused or completed
work from a stale next action. **DONE** means never resume that task. Continue other requested
work. Resume **PAUSED** only by explicit choice.

**Checkpoint and reset offer.** The task coordinator saves the active task's primary record at safe
boundaries and before waits. After a reported compaction or at a substantial long-task stage
transition, offer an optional reset only after a successful save at an eligible boundary.
See [checkpoint and reset offer](../ai-factory/task-continuation.md#checkpoint-and-reset-offer).

**Storage.** Keep technical recovery state **outside consumer-project Git history**. Link to existing
`work/`, ADR, or Obsidian records rather than duplicating them, and require no record at all for trivial
one-step work (the §1 exemption).

This is a record convention only — no identifier scheme and no container in the recovery path.

---

### 4. Retrieve earlier conversation context when needed

Follow [read-only archive search](archive-search.md) when a prior conversation or
decision is needed. Resolve the current project route first; missing access blocks
only that lookup, never authorizes another project grant or a new credential.

### 5. Open a skill's relative links from its real location

A host may report a skill's base directory (`<base>`) through a symlink such as `~/.claude/skills/<name>`. Resolve the real directory first
(`realpath <base>` or `cd -P <base> && pwd`). Join relative links there and never join `..` to the symlinked
path because normalization can send you elsewhere. Without a shell, use the kit root
in the project's managed block to locate `<kit>/skills/**/<name>/SKILL.md`.
Join links from its directory. Linked skills are already in the real tree.
Keep using real paths. A link that fails from the symlinked path is not missing until it also fails from the real path.

### 6. Small work leaves a record

For all work, [look up earlier decisions](../ai-factory/task-continuation.md#before-asking) before asking, [track item IDs](subagent-orchestration-ledger.md#accepted-items) with even one child and [check delivery](../ai-factory/review-handoff.md#closing-check) before reporting ready. Answer the exact question with evidence or say "unknown".

Below the project's spec/plan threshold, only trivial one-step work needs no record.
If the task took more than one step, append a short entry before you report the result.
Use the existing task record (task, plan or phase). If none fits, create a short record in the project's task directory
in its `work/` layout. Use no second tracker.

Include the owner's words requesting or allowing the work, what changed (files, commits,
settings), what you checked and what you have not checked. Include work outside the repository
(notes vaults, host files, other projects' local files). Use this same record for the
[Small checkpoint](../ai-factory/pre-code-checkpoint.md) before the change and the result.

### 7. Projects on the dashboard publish their status

When the project's managed block contains "Dashboard status for this project", the project is on the host's dashboard.
After your own commit that records a stage of the primary task in its task record, publish the status (and the
open-task list) with the `kit.py project status` command from that block, as `docs/dashboard-status.md` in the kit
describes, before you report the stage. A commit that records no stage needs no publish. A project without that line
publishes nothing. Where the dashboard is set up, the kit's Stop reminder (Claude Code and Codex) is the check: once
per new commit it asks you to publish, or to say in one line why no publish is needed; answer it, do not ignore it or
work around it.

### 8. Commit message format

The first line of a task commit is `#<number>: <text>`. Use digits only from the project's
task index or tracker (task T48 → `#48`, issue 4589 → `#4589`). Omit conventional-commit
prefixes and trailing task numbers. Keep the body and attribution trailers unchanged.
If the task has no number, ask the owner once. Commits without a task, such as release
and merge commits, keep their usual form. Leave earlier commits as written.
Use this format even if earlier commits followed another convention. If an explicit
project rule or required check conflicts, flag it to the owner and resolve it before
committing.

## How to add a rule

Before adding a rule, read [delivery channels](reference/agent-entry/background.md#delivery-channels).
Create the file in `rules/` and list it in [`rules/README.md`](README.md).
Choose a delivery channel for every rule. Without one, the rule cannot take effect.
