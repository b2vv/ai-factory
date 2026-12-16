---
name: handoff
description: "Compresses the current conversation into a handoff document so another agent can continue the work."
argument-hint: "What will the next session be used for?"
disable-model-invocation: true
---

Write a handoff so a fresh agent can resume this work cold, from the exact stop point, without rediscovering state.

## Where it goes

- **The work has a primary task record** ([task continuation](../../../ai-factory/task-continuation.md)): update that
  record. Put the next action in its [pending next action](../../../ai-factory/review-handoff.md#pending-next-action)
  block and the rest in a short `Handoff` section. Do not start a second file.
- **No task record.** Write one file under `.scratch/handoff/` at the project root. If there is no project root,
  use the OS temporary directory (`$TMPDIR`, else `/tmp` on POSIX, `%TEMP%` on Windows) and tell the user to assume
  the fallback file does not survive a reboot.
- **Native handoff (when requested):** Follow the [native resume contract](../../../docs/managed-native-handoff.md#public-checkpoint-and-exact-resume) and record the selected registered profile and store with the exact snapshot-bound ID. An absent or mismatched profile or missing or mismatched ID stays on file handoff; never retarget automatically.
- **A handoff for the same work already exists:** update it in place. Keep what is still true; replace what changed.

## What it holds

Each item is a few lines. Name files, commands, branches and identifiers; never "the relevant files".

1. **State**: one line, e.g. "plan approved, step 3 of 5 half done", "waiting for the owner's answer to Q2".
2. **Goal**: what the work is for and why, so the next agent can make judgment calls.
3. **What the files do not show**: decisions and their reasons, constraints found, approaches tried and dropped.
   Leave out what the code, diff or records already say.
4. **Stop point**: the last finished unit, precise enough to find it.
5. **Next action**: exactly one, imperative, with its owner, and whether it needs the user's confirmation before it
   runs.
6. **Open questions and blockers**, or `none`. Apply the [open-question rule](../../../ai-factory/task-continuation.md#checkpoint-and-reset-offer) here, including in the scratch fallback, preserving any existing state and evidence.
7. **Read first**: the files to open and commands to run, in order, before acting.
8. **Suggested skills**: which skills the next agent should call the Skill tool for.

## Rules

- Record outcomes, not the conversation.
- Point at existing artifacts (specs, plans, ADRs, issues, commits, diffs) by path or URL; do not copy them.
- A handoff never marks work done. Completion is checked in the session that did the work.
- One piece of work per handoff. Two threads, two handoffs.
- Redact secrets and personal data: API keys, passwords, tokens, personally identifiable information.
- If the user passed arguments, treat them as the next session's focus and tailor the handoff to it.
- Finish by telling the user where the handoff is, its stop point and its next action, one line each.
