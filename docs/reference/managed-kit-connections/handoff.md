# Retired handoff hooks

Read this when you need to remove old hooks after HANDOFF_HOOKS_REMAIN or COMPONENT_REMOVED.

## The removed native handoff

The kit no longer has the hook-based native handoff or its Docker variant (owner decision, 2026-12-25). A session
continues from its task record; the [handoff skill](../../../skills/ship/handoff/SKILL.md) writes a file under
`.scratch/handoff/`, or in a temporary folder when Git does not ignore that path. The components `session-guard` and `session-guard-docker` are gone: a command that names one stops
with COMPONENT_REMOVED, so repeat it without that `--component`. The update deletes their files and
`runtime/legacy/session-size/`; its rollback puts them back.

Hooks are not removed with the files. While a hook still runs one of these scripts from this kit, the update stops with
HANDOFF_HOOKS_REMAIN before it writes anything and names each file; `setup` and `phase1` stop the same way. It looks in
`~/.claude/settings.json`, `~/.codex/hooks.json` and, for each listed project, `.claude/settings.json`,
`.claude/settings.local.json` and `.codex/hooks.json`. A file it cannot read stops it too (HANDOFF_HOOKS_UNKNOWN). Run the
`tools/kit.py` of the new release: the installed one of an older release does not make this check. Hooks of projects that
are not listed, and scripts of your own that call these files, are not seen.

To remove the hooks by hand:

1. Close the Claude Code and Codex sessions of this home and copy the named file aside.
2. In each event (`SessionStart`, `UserPromptSubmit`, `PostToolUse`, `Stop`) find the entries whose `command` names
   `session-size/native.py`, `session-size/session_guard.py` or `session-size-docker/`. Delete only those entries. Keep every
   other hook and the `permissions` section as they are.
3. In a Claude Code file, delete a group whose `hooks` list is now empty. In a Codex `hooks.json`, trust is keyed by the
   position of a hook, so a group that is followed by others must stay as an empty group, `{"hooks": []}`; otherwise the hooks
   after it lose their trust. For the same reason, when the entry is followed by others inside its own group, review
   those hooks again in Codex with `/hooks`. Never write trust hashes yourself.
4. Repeat the update.

The kit neither reads nor deletes what the handoff stored: saved handoffs (by default `~/.agents/session-handoffs`, or
the `store` your profile names), the profile, the connector's registration folder, the loader
`~/.agents/ai-factory/session-size/session_guard.py` and the record `.ai-factory-state/handoff.json`. They are yours to keep or delete.
