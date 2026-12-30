# Managed kit updates and global skill discovery

Factory skills are installed once in an explicitly selected managed kit. Global
agent discovery links to that installed kit. Project-specific Factory wiring lives
in AGENTS.local.md; CLAUDE.local.md may import it. Preserve project AGENTS.md as its
existing project contract. Do not inject Factory policy blocks there, vendor shared
skills into projects, or create project-local links to a development checkout.
The source repository's maintainer AGENTS.md is not a cross-project entry point.
See the [shared-source mode withdrawal notice](shared-source-mode.md) for the retired wiring.

## One update writer, complete component selection

Inspect the current managed inventory, installed.json, latest receipt integrity,
actual signatures, pending transaction and unmanaged files first. A running agent
alone does not prove a writer; coordinate actual writers and recheck touched files.
Use the installer's lock and exclusive-window contract. Four consumers do not mean
four concurrent updates of the same kit.

Build and independently verify an exact package using the normal manifest/export
workflow. Do not include local credentials, routes, caches or private evidence.
The installer's default plan is read-only. Every requested `--component` contributes
to the **complete desired set**, not an incremental addition: retain all existing
needed components and inspect every proposed removal. Never update with only the
new skill's component. Use explicit source/destination paths and the reviewed
plan ID for `kit.py update --execute --exclusive-window`.

After an update, read its `projects` report: each listed project is OK, NEEDS_REPAIR (run
the `kit.py project install` command it names) or PROBLEM (for example a root that no longer
exists: restore the checkout, `kit.py project move-root`, or `kit.py project remove`).

One global kit per home: `~/.agents/.ai-factory-instructions/owner.json` names it. Registering
instructions or capture from another kit directory stops with HOME_BOUND_TO_ANOTHER_KIT and
names the existing kit; run the update from that kit. `tools/connect-skills.sh` refuses
the same way.

A kit is not moved to another directory, and no command releases a home's binding; rolling
back the registration does not either. For another home or computer, clone the repository,
install a new kit there (see "Bootstrap a fresh home" below) and connect
the projects to it with `kit.py project install`.

Older releases had a `kit.py move` command. A kit they moved stays valid: its instruction
lineage starts with a current record that only the move record in
`.ai-factory-state/move-records` created, so keep that directory. Later instruction updates and
their rollbacks accept that start when the move record matches it, and still require a receipt
for every other parent. If such a move was interrupted, the kit holds
`.ai-factory-state/move-interrupted.json` and every `kit.py` command on it refuses; recover it
with the release that started the move: `kit.py move --root <root> --recover`.

Keep checksums and receipts as integrity evidence. Projects reference the stable
managed root rather than a development branch or commit-specific checkout. A kit
update is an explicit reviewed publication; it is not a background Git pull.
Source Git changes must not block product work merely because the source checkout
is dirty or on a task branch. Runtime hooks, images, credentials, grants and data
remain separately controlled; installing helper files does not activate them.

## The removed native handoff

The kit no longer has the hook-based native handoff or its Docker variant (owner decision, 2026-12-25). A session
continues from its task record; the [handoff skill](../skills/ship/handoff/SKILL.md) writes a file under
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

## Interpreter approval

Use `kit.py python set PATH --root K` to preview an interpreter approval. Review
its requested path, resolved file, SHA-256 and previous pin, then repeat with
`--plan-id ID --exclusive-window` to apply. The locked apply checks the identity,
probes Python 3.13 or newer with an isolated five-second probe, and checks again
before writing the private `.ai-factory-state/host.json` record. An identical
approval is NOOP and preserves `approved_at`. The interpreter path may be a
trusted Homebrew symlink.

Run `kit.py python status --root K` to compare the recorded identity without
executing it. If it reports `interpreter changed` after an interpreter upgrade,
review a new `python set` plan before embedding or starting the interpreter.
Capture, dashboard reminders, archive workers and the capture worker use the approved
path by default when a pin exists; an explicit selector must agree with it.
Existing unpinned registrations retain their legacy selector requirements.
Ordinary rollback republishes a prior registration only when its recorded
interpreter identity matches the approved pin; recovery of an interrupted (pending)
rollback is exempt from approval but still refuses changed targets or invalid
backups. A dashboard rerun that changes only its
configuration does not need the pin to match; a reminder hook write does. An
interrupted worker-repair undo restores its files and configuration first and
leaves a worker stopped, with an explicit message, until the old interpreter is
approved again.

The comparison covers kit-initiated launches. The interpreter that starts
`kit.py` itself is chosen by the caller. External hook and launchd invocations
run the command already registered with their host. The exclusive window must
keep the approved interpreter and its trusted directories stable during use.

## Recovery of inconsistent historical metadata

Mismatch means BLOCKED, not permission to rewrite installed.json or forge a receipt.
Preserve the full current kit, state, unmanaged files and exact overlay differences.
Only restore metadata from independently verified authoritative original bytes,
using guarded before hashes, backups and a separate recovery record. Do not call
that intermediate overlay receipt-consistent when it is not.

Rehearse a normal full-component update on an isolated copy, including retained
unmanaged data, repeat NOOP and rollback. A new genuine transaction can establish
forward consistency; retain the old discrepancy in its before-state and recovery
evidence. Rollback to an already-inconsistent baseline restores that historical
limitation too. Verify new installed/receipt equality and actual signatures before
connecting projects. Concurrent changes block the affected action, never trigger
reset, clean, untracking or blind retry.

## Global discovery, not project-local shared skill links

Run the connector from the **installed kit**, never the development checkout:

```sh
sh "$KIT/tools/connect-skills.sh" --dry-run "$GLOBAL_SKILLS"
```

Review the exact results before applying the same explicit target. The target may
be the existing shared global directory used by multiple agents; do not replace
that mixed root. Preserve local/custom skill directories and unrelated aliases.
The connector is additive. A dangling link, missing SKILL.md or link to another
location is a CONFLICT, not ALREADY. It is preserved for explicit owner review;
matching text at a different source does not prove the right dependency target.
Do not use identical-adoption or retarget other aliases implicitly.

One-time repair of a known erroneous alias needs its own exact old/new target,
backup, ownership check and guarded atomic replacement. Confirm each actual target
and installed content; printing ALREADY is not itself acceptance. Dependent skill
references should resolve inside the same reviewed installed kit.

## Project-local rules and adapters

Use the existing `connect-project.py` plan/apply workflow after kit identity is valid.
It writes the delimited connection block in AGENTS.local.md and a CLAUDE.local.md
import. The block names the managed root and points agents to its `installed.json`
`latest` for the current identity; it records no version, hash or commit, so a normal
kit update leaves connected projects unchanged (a reconnect is a NOOP). Preserve everything outside managed blocks. An unmanaged import conflict
requires a reviewed surgical migration, not duplicate imports or replacement of
whole local files. Keep local entry files private through the supported ignore
rules. Preserve existing project author changes and stronger local acceptance.

Adapter and read-only search-contract pointers are dependencies, not arbitrary labels.
Both explicit and autodetected pointers must name existing readable regular Markdown
files before planning or applying. A directory, dangling link or missing explicit
path blocks the connection; the mere presence of `.ai/` does not select a route.
Inputs are checked again before publication. This guards observed drift, not a
cross-process lock: coordinate writers for the entire apply window.

When no local Factory adapter is needed, select `--global-only` explicitly. The
managed block then points to the installed kit's workflow, pre-code checkpoint and
review handoff. This choice is retained by subsequent reconnects; an explicit
`--adapter` switches back to a validated local adapter. Project architecture, task
records and stronger local rules remain
in force. This mode does not create a local adapter, copy shared rules or invent an
archive route. An existing search-only contract can still be supplied separately.
A recorded `--search-contract` is retained by later reconnects, like the task index;
if that file is gone the reconnect blocks instead of dropping or replacing the route.
Use `--clear-search-contract` to remove the pointer deliberately.
Do not restore an obsolete version-pinned adapter merely to satisfy a stale link.

The connector owns only its managed blocks. Historical links outside those blocks
require a reviewed, backed-up, narrowly scoped migration preserving all unrelated
text. After update, verify referenced documents are readable, not only that hashes
match or a repeat plan says NOOP. A search-contract file being readable proves its
availability, not credential authorization, endpoint health or complete search.

For explicit task navigation, add `--task-index work/tasks.md` (or the project's
existing Markdown index) to the connector plan, review it, then apply. The target
must already exist inside the project; its bytes are never copied or rewritten.
The managed block retains this pointer on later reconnects without the flag. Use
`--clear-task-index` to remove only that pointer, or `--task-index` to change it.
Missing, ambiguous or changed inputs block the affected connection. This delivers
navigation through AGENTS.local.md, not a second tracker, automatic task selection
or hook registration. See [task continuation](../ai-factory/task-continuation.md).

The connector also records the project's `work/` layout in the managed block: tasks,
in progress, archive and tech debt, plus the rule that a started task moves to in
progress. A closed task's archive entry holds the outcome, journal, plan and review,
with links that resolve from a fresh clone. Reconcile old seeded pointer wording with the
[close step](../ai-factory/workflow.md#close-a-feature-and-archive-its-task-records) when reviewing local instructions.
Existing archive READMEs are preserved by reconnect. A project with no `work/`
subdirectories (or only empty ones named after the roles, as a rolled-back connect leaves) gets `work/tasks/`, `work/in-progress/`, `work/archive/` and
`work/tech-debt/`, each with a short README (project files, mode 0644). A project
with its own layout is kept: nothing is moved or created beside it, its directories are
matched by name (the role name wins; otherwise exactly one of `queue`/`backlog`/`todo`,
`wip`/`doing`/`active`, `archived`/`done`, `debt`/`techdebt`), and a role with no or
several matches is recorded as not mapped, for the owner to decide. Record that choice
with `--work-dir ROLE=DIR` (repeatable, also on `kit.py project install`); it is retained
on later reconnects, `--work-dir ROLE=` clears it, and a recorded directory that is gone
blocks the reconnect. Reconnect is NOOP when nothing changed.

### Optional Obsidian documentation channel

A project with its own Obsidian vault served by the Local REST API with MCP plugin can record it at
connect time: `kit.py project install --root <kit> --project <repo> --obsidian-vault <vaults>/<project>
--obsidian-port <port> [--apply]` (the same two flags exist on `connect-project.py`). The managed
block then names the vault, the MCP server `obsidian` in the project's local scope, the endpoint
`http://127.0.0.1:<port>/mcp/`, the REST fallback (`GET /vault/` → `200` first), the source rule
(contracts, ADRs and evidence stay in the repository; the vault holds overviews, handoffs and links)
and the owner's one step, run from the project root with the token the owner types:

```bash
claude mcp add -s local --transport http obsidian http://127.0.0.1:<port>/mcp/ --header "Authorization: Bearer <TOKEN>"
```

The kit never reads, stores, prints or asks for that token; it never edits `~/.claude.json`, runs
`claude mcp`, configures the plugin or writes into the vault. It does not create a vault layout either.

Authority: through `kit.py project install` the project list is authoritative. The pair is stored as
`capabilities.obsidian` of the entry (`kit.py project list` shows it), two projects cannot record
the same port, and every install regenerates the managed lines from the list — a hand-edited marker
is rewritten and reported as `obsidian.reconciled`, and an entry without the pointer removes any
marker. `--clear-obsidian` removes the entry key and the lines together (both restored on rollback).
Standalone `connect-project.py` keeps the pointer in its block marker on later reconnects instead.

Before writing, a read-only, token-free check runs only when a pointer is configured:
1. The vault path is absolute, without control characters or backticks; it is resolved with
   `realpath` (the resolved path is recorded), must hold a real `.obsidian/` directory and must not
   be inside the project checkout. A violation blocks the connect.
2. Only `enableInsecureServer` and `insecurePort` are taken from the plugin's settings file in the
   vault; everything else in it, including the API key, is dropped and never reported. HTTP disabled
   or a different port blocks the connect ("port N is not this vault's HTTP port"); an unreadable
   or malformed file blocks with a fixed message; a missing file is `PENDING` (install/enable the plugin).
3. `GET http://127.0.0.1:<port>/` with proxies ignored and a 2-second timeout: the plugin answers
   this path without a token. `OK` when it reports the Obsidian REST API; `PENDING` when nothing
   answers (open the vault in Obsidian; an IPv6-only binding also shows here); `WARN` when another
   service answers. Network states never block a connect or a `kit.py update` project row.
4. The authenticated `GET /vault/` and MCP `Connected` are `NOT_VERIFIED` by the kit: after the
   owner adds the MCP server, the agent checks `GET /vault/` through it.

An Obsidian section written by hand outside the managed block is left untouched; connect reports
`obsidian.duplicate_hint` so the owner can remove it once the managed lines are in place.

The installer does not clean project AGENTS.md or project-local symlinks. Retire
only proven task-owned blocks/links with exact baseline guards and recoverable
backups. Do not repeat cleanup another project agent already completed. Resolve
symlinked project aliases to reviewed physical files without weakening path guards.
Keep search-only routing separate from capture; no key substitution, grant expansion,
backfill, hook activation or trust change is implied.

## Verify each consumer and keep the limits honest

Verify the complete install receipt and actual managed signatures, retained local
files and repeat update NOOP. Check native discovery separately in each real project
context: installed canonical paths, enabled state, no dangling/older shared aliases,
and unchanged unrelated skill entries. Files/fixtures prove neither model access
nor invocation. Preserve existing live capture and verify authorized search routes
without emitting secrets or archive text.

Already-loaded session instructions may remain cached. Arrange rereading or a new
session at a safe boundary; do not terminate active work or claim a kit update changes
model memory. The supported guarantee is the current reviewed installed kit, not
continuously latest remote main or automatically refreshed running sessions.

## Registered global archive capture

For explicitly enrolled Claude archive capture, follow [global capture](managed-capture.md).
Normal managed updates reconcile its pinned global registration and approved local-hook
retirements. Installing capture files without that registration does not enroll projects.
Keep exact Git-root routing and existing per-project capture credentials/queues; never
replace them with an operator credential or infer enrollment from a directory prefix.
Add or remove a captured project with `kit.py project install|remove`, or turn capture on for a
listed one with `kit.py project capture --enable`; they keep the
kit's one project list and the mapping together (see "Adding or removing a project" there).
With a host archive configuration (`kit.py project archive`), install also issues the
project's separate capture-only and search-only grants and their files under the operator's
authority, and remove revokes them; the operator secret itself is never used for search or
capture and never leaves its file except as the loopback operator header.

## Bootstrap a fresh home (phase 1)

- One command sets up a new Mac home from a clean clone: `python3 tools/bootstrap_host.py phase1 --home /absolute/home --kit /absolute/kit --source /absolute/clone --python /opt/homebrew/bin/python3 [--agents /absolute/private/agents]`.
- Without `--apply` it is a preview: it checks everything and prints the plan and a `preview_id`; it writes nothing (no lock, export, bytecode or Git index refresh).
- Apply with the same arguments plus `--apply --preview-id ID --exclusive-window`. Any change of inputs since the preview (interpreter, release, home, kit, agents input) is refused; run a new preview.
- Preflight blocks before any write when: the home, kit, clone or agents path is not absolute or not canonical (the interpreter path is judged by the trust walk); the clone and the kit overlap or sit inside the home's managed folders; a home ancestor is not a real directory owned by root or the user, or is group/world-writable without the sticky bit; a managed home folder is not a user-owned real directory; the home is bound to another kit; the interpreter fails the trust walk; the clone's manifest or `checksums.sha256` does not match its files exactly; a seed entry file is already present and was neither registered by this kit nor created by its pending transaction (an empty, single-link, user-owned Codex `AGENTS.md` is accepted, but an unreadable one fails later at the seed step); the shared skills folder or the Claude skills link conflicts (only these two paths are checked early; a conflicting individual skill blocks at the skills step); the kit root is neither fresh, installed, nor an interrupted install this run can recover; the kit or the instruction child reports temporary files neither can account for (a stage the pending instruction transaction recorded and still verifies is its own) (they are named; check and remove them by hand); `.agents`, `.claude` or `.claude/agents` directly holds a `.kit-*` entry (file or folder) that neither bootstrap's own record nor the instruction child accounts for (named the same way); the agents input overlaps the clone, the kit or the home's managed folders (also under another spelling of the same folder), or the temporary export directory would be created inside it; an unfinished run record has other inputs. Other refusals come from a step after earlier steps wrote: an ambiguous child state, a conflicting individual skill, or a change made by another writer between preview and apply.
- On Linux and WSL2 preflight also blocks when the home, its managed folders, the kit, or a recorded secret file, capture folder or queue is on a Windows drive or host share mount (file system type `drvfs`, `9p` or `virtiofs`, read from `/proc/self/mountinfo`; the path name does not matter), or when its file system cannot be determined. The interpreter trust walk there accepts only local file systems with POSIX ACLs (ext2/3/4, xfs, btrfs, tmpfs, overlay), refuses any ACL, any group- or world-writable folder or file and has no Homebrew exception; the mode of a symbolic link is ignored, as the kernel does. On overlay (containers) newer kernels report "no ACL" for a layer that uses another ACL model, such as NFSv4, so such an ACL on a layer is not seen; it does not affect access through the overlay itself. The kit suites have run in a Linux container (Debian, overlay); WSL2 and a real drive mount have not been tried. Known limit: Linux can give a freed inode number to the next file, so a kit file that was deleted and written again with the same bytes and mode can count as the kit's own.
- Steps, recorded in `<kit>/.ai-factory-state/bootstrap-run.json` (PLANNED, APPLYING, DONE, FAILED, SKIPPED): export and verify the release into a new private directory; install (or update) the `core` and `skills` components; pin the interpreter (`kit.py python set`); seed the three global entry files; connect the skills folder; copy the owner agents (SKIPPED without `--agents`); apply the model routing preset.
- An unchanged second run reports overall NOOP (the export step still runs and reports DONE; agents is SKIPPED without `--agents`); it rewrites the run record, and earlier finished runs move to its history (last 10), except a run known to have changed nothing (an interrupted and resumed run counts as changed; a record from an earlier version is always kept). A failed step is retried by the next preview and apply. The record keeps the step, the time and the reason of the last stop (one bounded line; it can name paths of your home, so it stays in this 0600 file and in your terminal), and the `setup` table shows them in the `kit` row and in the row of the module that failed, until the run is finished; a retry moves them to that attempt in the record (last 10 attempts). A step that was killed has no reason: the table says it stopped without a result. When a run was interrupted, the kit and instruction children classify their own state (clean, pending, receipt without marker, rolled back, committed, ambiguous): for a transaction the active child admits, the next apply of the same unfinished run rolls it back through the child's own guarded rollback and repeats the step; it records the rolled-back or committed transaction id when the child result or the classification identifies it (a stop right after an existing kit's rollback can leave no recorded id). Temporary files the active child reports block with those paths named; an ambiguous state, or a state the active child does not admit, blocks without necessarily naming a path. Once instructions are registered, kit updates go through the instruction child. An update interrupted after it started delegating but before the inner kit marker was written (no new kit receipt, or one receipt with no progress, installed and pending records unchanged and every planned file still at its old state) is rolled back by the instruction child, which keeps the kit receipt as history; a capture delegation other than a first registration, or any other state there, still blocks. A registered update that would change files is refused before any write when the kit already holds the maximum number of receipts (4096), so that its own receipt always fits. The receipt of an interrupted update is kept, so an update interrupted at the last free slot rolls back but its retry is then refused as full.
- `--agents` must be outside the clone and hold exactly `gate-reviewer.md`, `spec-author.md`, `log-reader.md` and `SHA256SUMS`.

## Check an installed home (`check`)

Run this from the clone or package you want to compare with the installed kit.

```sh
python3 -B tools/bootstrap_host.py check --home /absolute/home --kit /absolute/kit
```

Use `--json` for structured output. Use `--context NAME` to select an engine.
With another `--home`, launchctl and systemd still report the login user's services.

The default check reads the setup table and plans repairs for managed project blocks.
It writes no files and sends no turns. It reads archive health and checks grants.
For up to ten search projects it checks each pair in both directions.
For larger lists it checks each project against the next one, wrapping at the end.
Each cross-project search grant should get HTTP 403. HTTP 200 means another
project has access. Other replies leave the check open.

Running the check from a newer clone can show OUTDATED because the installed files differ.
The text starts with the counts, then shows problems and waiting steps with their next actions.
It groups matching project results. JSON keeps each row. If the archive is unreachable, comparisons
that need it wait. A damaged project settings file affects that project alone.

CONFIGURED means the settings passed. EXTERNAL means the service
works outside the kit and the kit has not checked its hooks. OFF means disabled.
Agents awaiting owner action and a dashboard without a record or configuration
are optional. A warning about a leftover dashboard still matters before installation.

Queue counts cover the recorded archive endpoint for every enabled capture route, including
manually enrolled projects. Other queues appear as one count. A queue that fails the hook’s
ownership, permissions or link checks is a problem. An item blocked from delivery
needs attention. So does a pending item older than ten minutes without a recent
worker signal, or an hour with one. After sleep a signal may be stale.
Check again in a minute. A manual Codex worker leaves no signal.
A busy queue needs another look. The next hook or worker can recover a crash journal.

### Send a synthetic record

```sh
python3 -B tools/bootstrap_host.py check --home /absolute/home --kit /absolute/kit --probe --project NAME
```

Choose one listed project by name or checkout path. **The records stay in the archive for good.**
Each eligible hook can send an older queued turn and increase its attempt count.
The probe leaves a receipt in the queue. Claude also adds a line to the project's status file.
The command removes its temporary transcript. Codex still needs owner trust.
A synthetic hook call cannot confirm it.

The probe needs an answering archive, a valid search route and the kit's global Claude hook.
The hook command must match its registration and use a trusted interpreter. A Python pin is optional.
The search client uses the interpreter in the Claude registration.
The probe runs each eligible hook once. It waits up to three minutes per live queue for the specific receipt,
then up to three minutes for search. Both records share a random marker.
A slow page retries from the same cursor. If traversal times out before a complete pass,
the acknowledged record stays DELIVERED. A cursor cycle fails the search.
The summary counts verified records. JSON reports VERIFIED when every eligible provider
passed and no problem or waiting step remains.
Every other listed search grant must be refused for the selected project.

| Result | Meaning |
| --- | --- |
| VERIFIED | Search found the marker in the expected project, provider and session. |
| DELIVERED | The archive acknowledged the turn. Search could not finish in time. |
| NOT_FOUND | A complete search missed the acknowledged turn and the search time ran out. |
| QUEUED | Delivery is pending. Check the count ahead of this turn and the worker. |
| NOT_PROBED | The provider is off, external or missing a prerequisite. |
| FAILED | A hook, queue or search request failed. |

Exit 1 means a problem or refusal. This includes a queued probe without a live worker
and a run with no eligible provider. Exit 3 means only waiting steps remain.
Exit 0 means every required check passed. Review external and optional rows in the summary.
Run `setup` to preview repairs or use the action in the affected row.

## What is present, what is missing, and installing it (`setup`)

`python3 -B tools/bootstrap_host.py setup --home /absolute/home --kit /absolute/kit [--project PATH ...] [--capture PROJECT ...] [--python PATH] [--context NAME] [--archive-port N] [--new-archive] [--no-dashboard] [--json]`
prints one row per module (state, reason, planned action), the host facts, a numbered action list and a preview id. It runs from a clone, on Python 3.9 or
newer, also when the kit is absent or older (`-B` stops Apple's system Python from caching its own start-up modules in
the home). It writes nothing and starts nothing except `docker context ls`, `version`,
`ps -a` and `volume ls` with named output fields (during the archive and dashboard checks also `info`, `network ls`, `compose version`
and `buildx version`), read-only `git` questions about the clone, a version probe of the
Python that would be pinned, `launchctl print` for the worker of a project whose capture is asked for, and questions about the
capture worker of the kit (`launchctl print`, or `systemctl --user` with `show`, `is-active` and `is-enabled`); a context
whose endpoint is on another machine is not contacted, and `DOCKER_HOST` is not used. The
archive requests are `/health` and `/v1/whoami` GETs to the endpoint recorded in `archive.json` or in the record of an archive
this command created; only the latter gets its own operator secret, to prove that the port leads to it.

For a dashboard build or health check, the preview can also read Docker security options, labels,
networks, images and container state. It checks the local dashboard with `GET /api/status`.

To run the listed actions, repeat the command with `--apply --exclusive-window --preview-id ID`. Close every running
Claude Code and Codex session of this home first, the one running setup included: a session that writes
`~/.claude/settings.json` meanwhile stops the capture registration and its rollback.

- States: PRESENT; EXTERNAL (works, not created by the kit); MISSING (absence is proven); OUTDATED (another release or
  missing components); STOPPED (recorded, does not answer); PARTIAL (an interrupted write); CONFLICT (unknown or
  contradictory; what depends on it waits); OFF (a listed project
  without capture or search access; nothing is installed until you ask for it); WAITING_OWNER (an owner step).
- On Linux the drive-mount rule of phase 1 gives CONFLICT for the kit or the archive configuration. A project on such a
  mount is only reported: kit writes there are not proven yet, so a new one is WAITING_OWNER. When Python 3.13 or newer is
  missing, the printed step names a folder only if that folder passes the interpreter trust walk at that moment.
- The archive is MISSING only when no record or trace of one exists, its port is free and every Docker context
  answered without an archive-like object. An archive in `archive.json` that this command did not create is EXTERNAL and
  gets no action. Traces are an unfinished project write, kept backups of archive files, search
  routes and contracts, capture hooks and, on macOS, the kit's capture LaunchAgent files. Credential files in a folder
  the kit no longer has a record of cannot be found: when every record and trace is lost, check for them yourself. The
  match list is in `tools/host_detect.py`; a lone postgres or mongo and other named
  volumes are listed for you to check. A silent context means CONFLICT, which is normal while an engine is stopped.
- The [dashboard](#the-dashboard-that-setup-creates) waits for the first project. With projects it can be MISSING,
  PARTIAL, STOPPED, OUTDATED or PRESENT. WAITING_OWNER names the missing Docker step. CONFLICT names an ownership or
  configuration problem. A configured dashboard of your own keeps its existing row and commands. `--no-dashboard`
  gives OFF for this run. A handoff row appears only when hooks still run the scripts of the
  [removed native handoff](#the-removed-native-handoff); nothing runs until you remove them. An unreadable kit folder makes every row CONFLICT.
- A folder given with `--project` that is already listed under another spelling is the listed project. A new one that
  its own hooks already capture is EXTERNAL; when the project list or the folder cannot be used, its rows are CONFLICT.
- A project install that stopped after its first archive change (`project-enrolments.json` in the kit state) is PARTIAL.
  Naming its folder with `--project` repeats the same install; one that was not named is only shown.
- Codex capture is OFF, with the reason, when Codex was not found for the home (no `codex` command and nothing of Codex in
  `~/.codex`), when the kit does not manage the project's Claude capture, or when you did not name the project. PRESENT means that both
  hooks have run with their present command. Before that the row is WAITING_OWNER: open `/hooks` in Codex and trust the
  two hooks labelled "AI Factory Codex capture". Whether Codex trusts them now is not readable. When `CODEX_HOME` names
  another folder, the row says that Codex reads its hooks there.
- `capture worker` is the [one worker](managed-capture.md#the-capture-worker) that sends queued turns when no new turn comes. It is
  wanted when Codex is captured through the kit, or when `archive.json` records worker kind `none` and a captured project has no
  worker that gave a sign of life in the last three minutes. Otherwise it is OFF, or EXTERNAL when a worker you supervise
  yourself serves every queue; a `capture_worker.py` of this kit does, also for Codex. WAITING_OWNER: the supervisor holds the worker, but
  it gave no sign of life for three minutes, so its messages must be read; or systemd does not run (in WSL2 the row names the two lines for `/etc/wsl.conf`) or its user
  manager does not answer. CONFLICT: a file, unit or label of its name that the kit did not write, a symbolic link on the way to its files, or, on Linux, a `--home` that is
  not the login home of this user. OUTDATED: its Python is no longer the pinned one.
- Not checked, because it would start a process or needs a record that does not exist: whether the capture workers of
  projects you did not name, Codex hook trust, a project's managed block, and hooks inside projects that are neither listed nor given with `--project`.

What `--apply` does:

- It detects, runs the first listed action that is still needed and detects again, until nothing is left. It keeps no
  state of its own, so after a stop anywhere a new preview and `--apply` of the same command continue. A step the preview
  did not list, or a module that is still not good after its action, stops the run with the reason. A second run changes
  nothing. The Codex step ends with an owner step (the review in Codex) and does not stop the run.
- Order: roll back an interrupted capture registration; continue an unfinished phase 1 run with its own inputs; restore
  an interrupted project write; the phase 1 steps that are due (kit, Python pin, entry files, skills, routing); create,
  finish or start [the archive](#the-archive-that-setup-creates) and connect the kit to it; install the new projects; register the global Claude Code capture hook; turn capture on for each named project; then
  [Codex capture](managed-capture.md#codex-capture) for each of them, when this home uses Codex; last, the capture worker, when anything
  that the kit captures needs it, also a project you did not name. Setup then refreshes the dashboard and adds missing publishing pointers.
- No action runs until the Python is settled: the pinned one, `--python`, or the newest found that passes the trust check
  and is 3.13 or newer. Without a pin, when capture, its workers or the reminder already name an interpreter,
  setup pins only that one and only when you give it with `--python`.
- The kit gets the installed components plus `core`, `skills`, `capture-bridge`, `codex-capture` and
  `search-client`. OUTDATED only means different: the preview shows both releases and says when the installed one is not in
  the history of the clone, because then the clone may be older.
- Entry files you wrote leave only the instructions out (and capture, which needs them); a blocked skills folder leaves
  only the skills out. Once instructions are registered the kit update goes through them, so a conflict there also stops
  the kit update. A registration made with another `--instruction-spec` is left as it is.
- A project with its own Claude capture hook stays EXTERNAL, listed or not, and gets no action: with the global hook every
  turn would be captured twice. `kit.py project capture --enable` and a `kit.py project install` that turns capture
  on refuse it too, and also a user-level capture hook in `~/.claude/settings.json` that this kit did not register: they
  name the settings file; remove that hook, then repeat the command. A blank hooks file, and an empty or `null` `hooks`
  key, hold no hook; a file that cannot be read is refused with its reason. The capture hook itself cannot be written into
  a `~/.claude/settings.json` of that empty kind: when a named project needs it, setup names the file and runs nothing. What counts is any command, on any event, that names one of the kit's Claude capture
  scripts (`claude-code-stop-hook.sh`, `claude_capture_dispatcher.py`, `capture_bridge.py`) in `.claude/settings.json`,
  `.claude/settings.local.json` or `.codex/hooks.json` at the checkout root; whether it really captures is not checked, so
  a named project that stays EXTERNAL is listed in the notes. A hook of a subfolder or of a linked worktree is not seen.
- Capture is turned on for every other project named with `--project` or `--capture` (a listed name or a folder), and for no
  project you did not name. A project listed without archive access must be removed and installed again first. Projects and capture wait
  until the archive answers. An archive that exists already is connected by you with the `kit.py project archive` step that
  the table prints, because it names the operator secret file.
- When the run ends and something you asked for could not be done (the archive does not answer, the Python is not settled,
  a project cannot be used), the two Codex hooks have not both run yet, the capture worker waits for you, or an archive that this command created stays unfinished or stopped until a step of yours, the
  status is INCOMPLETE with the list of what waits and why, exit code 3. Exit code 0 means done or nothing to do, 1 means
  stopped or refused.
- An unfinished run is continued only with its own release and Python. When the clone moved on meanwhile, setup names the
  recorded release (its commit, when the clone has it): check it out, finish the run, then return. Only when no
  transaction of that run is pending does it also offer to move the run record away.
- `~/.ai-factory-host` (0700) holds the exported release, the capture registration and its specification; setup refuses
  before its first write when the folder has another mode, is a link or holds anything else. Keep it: on a host with
  registered capture the rollback of an interrupted registration, and of the last **applied** update or registration, reads
  the release folder it was planned from. The next setup from another release replaces that folder, so roll back an applied
  update before you run setup again. When only that folder is lost, setup exports it again for an interrupted
  registration, from a clone of the same release.
- A stop in the middle of a write can leave `.kit-*` files. They are named in the notes; when they block a step, check
  and remove them by hand.
- After a kit command the report names listed projects whose managed block needs `kit.py project install`.
- Codex capture hooks that the kit did not register are left alone: their rows are EXTERNAL, no project gets the kit's own
  Codex hooks beside them, and nothing waits for that.
- NOT_TESTED: the capture worker under a real systemd or launchd, WSL2, a real drive mount and a real review of the hooks in Codex.

### The dashboard that `setup` creates

When the first card is ready, open [the local dashboard](http://127.0.0.1:8732). The dashboard uses its recorded Docker
engine. On creation it uses the archive's engine if recorded, otherwise the local engine you select with `--context NAME`.
The first build needs buildx and network access for missing dependencies. Docker builds the server and the host publisher.
A dashboard can run without an archive. If Docker needs your attention, other steps can finish and setup exits 3.
Use `--no-dashboard` to skip the dashboard step.
Projects added with that flag stay off an existing dashboard. To add a card, choose a unique id, run
`kit.py project install --root KIT --project PATH --dashboard-id ID --apply` and apply setup again.
Creating the dashboard anew restores previously disabled cards.

The first setup gives each eligible listed project a card. Later it adds cards for new installs and respects
`kit.py project install --root KIT --project PATH --no-dashboard --apply` on existing entries. Check the notes for
skipped roots and the 32-card limit. After a list or release change, preview and apply setup again. Removing the last
card removes the container. Setup uses `project install` to refresh each managed block that lacks its pointer.
A refused pointer has a retry command in the notes. Review the Stop reminder in Codex under `/hooks`.
Creation registers one reminder per available host. Refreshes respect `project dashboard --no-reminder --apply`.

The kit keeps `dashboard.json` and `dashboard-projects.json` in `<kit>/.ai-factory-state/`.
The server mounts the list, feed and available Git metadata read-only. It publishes port 8732 on loopback.
`~/.ai-factory-dashboard/` holds `dashboard-init.json`, the publisher in `bin/`, build state and the private `feed/`.
Keep a backup of the record and feed. To stop the dashboard, run `docker --context NAME stop factory-dashboard`.
Apply setup to start it again. For a permanent removal or a switch to another engine, use the recorded context
and the absolute kit root. Check that the container and network carry the record's `ai-factory.dashboard` label.

```sh
docker --context NAME rm -f factory-dashboard
docker --context NAME network rm factory-dashboard
python3 -I KIT/tools/kit.py project dashboard --root KIT --remove --apply
mv ~/.ai-factory-dashboard ~/.ai-factory-dashboard.saved
```

Choose an unused backup name. For the tagged server image, verify the run label and use
`docker --context NAME image rm factory-dashboard:setup-RUN` with the run id from the record. Keep the feed for recovery.
Use `--no-dashboard` on subsequent runs to keep it off.
To recreate it with the saved feed, choose the engine first (a recorded archive pins it), then run
`mkdir -m 700 ~/.ai-factory-dashboard` and
`mv ~/.ai-factory-dashboard.saved/feed ~/.ai-factory-dashboard/feed` before running setup. If the record is lost,
restore it from backup before setup. Without a backup, verify ownership by hand before the removal steps.
Tried on 2026-12-27 on macOS with one arm64 engine (Docker 27.5, containerd image store): create, repeat, changed list and
release, stopped and removed container, port in use, removal by hand and creation with the saved feed.
NOT_TESTED: native Linux, WSL2, amd64 and the review of the reminder in Codex.

### The archive that `setup` creates

Run setup from a repository checkout for `create` or `finish`. Setup exports `packages/storage` to a private
temporary directory and builds from its `runtime/storage` folder. The image tag and archive record follow the
storage manifest, so changing only the core keeps the server image. Starting a stopped archive and restoring
a backup use the saved image and record. Keep the checkout for future builds.

When the archive is MISSING, the preview lists `create`: a new, empty archive (the archive server, PostgreSQL and MongoDB) on a
Docker engine of this machine, then `configure`, which writes `archive.json`. It needs Docker with Compose and buildx, and the
network for the images and the Go modules; Go and Node are not needed on the host.

- Options: `--context NAME` chooses the engine when more than one answers; `--archive-port N` (1024-65535, default 8780) is the
  loopback port; `--new-archive` creates one although another Docker context holds an archive or could not be searched. It never
  applies when this kit has traces of an archive or the chosen engine holds an archive-like object. Once an archive is recorded,
  `setup` refuses a different context. Use `restore --context NAME` to restore a backup on another local engine.
- States: MISSING (`create`); WAITING_OWNER (no Docker, no engine, several engines, no Compose or buildx, an engine that is too
  old: the row names your step); CONFLICT (a possible archive elsewhere, a context that was not searched, a port in use, a damaged
  or contradictory record); PARTIAL (`finish`); STOPPED (`start`); PRESENT.
- `finish`: when the unfinished archive works already, it is only recorded. Otherwise its containers and volumes are deleted and it
  is created again, but only while no project and no grant was ever made in it, and only objects with the label of that run. The
  preview names its context and port; `--archive-port` gives the new one another port.
- `start` never creates a volume and never writes a secret. Once the archive worked, no command of the kit deletes its data.
- The data is in six Docker volumes named `ai-factory-storage-*`. `~/.ai-factory-archive` (0700) holds the record, the Compose
  file, the operator secret, the saved server image, and the capture and search credentials of your projects. Keep both.
- Stop it with `docker --context NAME compose -p ai-factory-storage -f ~/.ai-factory-archive/compose.json down`; the data stays, also with
  `-v`. The next `setup --apply` starts it again.
- Run `bootstrap_host.py backup` yourself. Setup schedules no backup.
  Each volume carries the label `ai-factory.archive=RUN` from `archive-init.json`.
- **Permanent deletion loses every captured conversation.** Remove projects first and stop the archive as above.
  Read `context`, `run` and `images.server.tag` from `~/.ai-factory-archive/archive-init.json`.
  Use that context for NAME. Check the six volume names in `compose.json` against the run label above.
  Use `docker --context NAME volume rm VOLUME` for each matching volume, state last.
  If the server image is no longer shared, check its id against `images.server.id` and use
  `docker --context NAME image rm TAG` with the recorded tag. Keep shared database images.
  Finally delete `~/.ai-factory-archive` and `<kit>/.ai-factory-state/archive.json`.
  Project backups still point to the archive. Setup will refuse a new archive in that kit folder.
- An unfinished archive (PARTIAL) that you do not want to finish where it is can be removed by hand too. In its Docker context, remove
  the containers, then the networks, then the volumes that carry the label `ai-factory.archive=RUN` (RUN as above), then
  `~/.ai-factory-archive`. Setup never connects a project to an unfinished archive, so its next run can create one elsewhere.
- A kit update leaves both managed and external archive servers as they are. The whole `setup` command was run on a real Docker engine
  in a virtual machine on macOS (arm64), without any worker; native Linux, WSL2 and amd64 were not tried yet.

### Take over an archive you built yourself

If setup reports EXTERNAL, you can use import and restore to manage your local
Compose archive with setup. Import stops the three original containers and copies their
data into a private restore set. It leaves the containers, mounts and files
in place. Restore builds a separate archive on the same port with six new
volumes. Both copies contain conversations and secrets.

Close all agent sessions. Hooks send turns even when workers are paused.
Stop workers and disable automatic starts, including at login. Keep them off
until you have checked the result. Start with all three original services
running and healthy. If any original container uses `restart: always`, change it
to `unless-stopped` before import so it stays stopped when Docker restarts.
The kit's `archive.json` must point to the original port.
The managed archive folder must be absent. Keep the old folder with the
operator secret and both credential folders (`capture_dir` and `search_dir` in `archive.json`).
Projects still use them.

Use the source checkout for SOURCE, your home for FACTORY_HOME, the installed
kit for KIT and the original Compose project name for PROJECT. Choose an absolute
path for DEST, a private directory (0700) outside Git, the kit and archive data.
Add `--context NAME` to both commands to select a local engine. Check the preview,
including free space, and set PREVIEW to its ID before applying.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" import --home "$FACTORY_HOME" --kit "$KIT" --compose-project "$PROJECT" --to "$DEST"
python3 -B "$SOURCE/tools/bootstrap_host.py" import --home "$FACTORY_HOME" --kit "$KIT" --compose-project "$PROJECT" --to "$DEST" --apply --preview-id "$PREVIEW" --exclusive-window
```

Leave the original containers stopped. Assign the printed directory to SET
and [restore it](#before-a-restore) with a fresh preview ID. An older kit refuses
a record with `server_flags`. Compare projects, grants and a few conversations
with your earlier records and check search before enabling workers and agents.

To go back, run `backup` first if you want to keep turns recorded since the
restore. Once you move the managed archive folder, you can no longer run
`backup` on the new archive. Run the printed Compose `down` command.
Move `~/.ai-factory-archive` aside and use the `.start.txt` file in DEST.
Start both databases, wait until they are ready, then start the original server.

For another attempt, use the record and Compose file from the folder you moved.
Follow step 2 in [Before a restore](#before-a-restore) to check and remove the six labelled
volumes. Run a fresh import once the originals are healthy.

We tried import, restore, going back, a second attempt and a backup and restore
on one arm64 engine on macOS with a small synthetic archive.
**NOT_TESTED** with production sizes, Linux, WSL2, amd64 or another engine.

### Back up the archive

Use the source checkout for SOURCE, your home for FACTORY_HOME and the installed
kit for KIT. You can back up an archive that setup created or that you restored.
Use a private directory (0700) outside Git, the kit and the archive for DEST.
Use the complete directory printed by backup for SET. Use absolute paths.
Close agents and pause workers for the whole operation. Run one preview at a time.
Read it, then repeat that command with its own preview ID.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" backup --home "$FACTORY_HOME" --kit "$KIT" --to "$DEST"
python3 -B "$SOURCE/tools/bootstrap_host.py" backup --home "$FACTORY_HOME" --kit "$KIT" --to "$DEST" --apply --preview-id "$PREVIEW" --exclusive-window
```

Backup stops the archive while copying. Turns wait in local queues. Each project
refuses new turns at 1,000 items or 32 MiB. Check the copy and restart results
separately. If restart failed, use setup to start the archive.
The set holds unencrypted conversations and secrets. It includes the six volumes,
private files and server image. Copy the credential folders listed in the
preview separately if they live outside the archive. Keep copies of the kit, projects,
queues and dashboard. Schedule and protect your own copies.

Backup checks each volume’s tar index and end blocks. It requires `control.meta` in
state, `PG_VERSION` in pgdata, `WiredTiger` in mongodata, `config.json` and
`operator.json` in server-config, and `app.pw` in each database setup volume.
These checks confirm file presence. They do not verify database integrity.

For a restarting or unhealthy container, run `docker --context NAME stop CONTAINER`
first. A stopped archive stays stopped. Check `clean_stop` in `set.json`.
Both databases must exit with code 0 for an observed clean stop.
If the stop was not observed, the databases may need crash recovery.
After a forced kill, check any `.partial` directory separately and use setup
to restart the archive. Each backup is a full copy. Retain and encrypt it yourself.

### Before a restore

Restore loses later conversations. Projects and grants added later are missing.
Grants revoked later work again. Check access before resuming work.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" restore --home "$FACTORY_HOME" --kit "$KIT" --from "$SET"
python3 -B "$SOURCE/tools/bootstrap_host.py" restore --home "$FACTORY_HOME" --kit "$KIT" --from "$SET" --apply --preview-id "$PREVIEW" --exclusive-window
```

Use the same kit path, port and CPU architecture. Add `--context NAME` to both
restore commands to choose a local engine. Leave room for all six volumes.
Docker VM space may be unknown. The database images may need a network pull
by digest. Set up the dashboard again after changing engines.

If a restore stops, preview it again. If its engine is gone or has a new ID,
restore chooses a local engine as on the first run. Use `--context NAME` to pick
one. If the old engine answers and still holds volumes, containers or networks
of this run, finish there or follow step 2 in [Before a restore](#before-a-restore).
Otherwise, check the preview. Apply starts over on the new engine with a new
restore ID. It leaves the old engine alone.

Tried on 2026-12-27 on macOS with one arm64 engine (Docker 27.5, containerd
image store). We tried backup, Ctrl-C and a kill during backup, restore with
and without the archive folder, kills while filling and once filled, and a
project added after the copy.

**NOT_TESTED**: another engine or image store, a backup of a stopped archive,
volumes of several GB, native Linux, WSL2 and amd64.

1. Use a trusted set. Preview verifies its checksums before reporting conflicts.
   Copy the current archive first, even if damaged. Backup also works while it
   is stopped if the files, volumes and images are present. If copying fails,
   keep the original data until you have a safe copy.
2. Keep the projects, `~/.ai-factory-archive` and the kit's `archive.json`.
   Check the context, run and six volume names in the record and Compose file.
   Check each volume with `docker --context NAME volume inspect VOLUME`.
   Match the exact name and `ai-factory.archive` label to the recorded run.
   Only after checking the copy, stop and remove the archive containers and
   networks with `docker --context NAME compose -p ai-factory-storage -f ~/.ai-factory-archive/compose.json down`.
   A killed backup can leave `ai-factory-storage-seed` attached to a volume.
   Applying a new backup removes it. Otherwise, run
   `docker --context NAME inspect ai-factory-storage-seed`. Check that its
   state is `created`, its `ai-factory.archive` label matches the run and it
   has no `ai-factory.restore` or Compose project label. Only then run
   `docker --context NAME rm CONTAINER_ID` with the ID you checked.
   Remove only the six matching volumes with `docker --context NAME volume rm VOLUME`,
   state last. Leave other owners' objects alone. Keep the archive folder
   and the project list throughout the restore.
3. Preview again. Restore keeps existing credentials. Check any missing ones.
   A missing folder is rebuilt from the set. In an existing folder, check
   the listed missing project credentials and reconnect those projects.
   After interruption, preview again. While filling, you can choose another
   set from the same run. Restore discards only unfinished volumes with both
   the run and restore labels. Once filled, the same set only starts the archive
   and checks health. To start over with any set from this run, first check
   your copy and remove all archive containers, networks and volumes as in
   step 2. Restore never deletes a filled volume.
4. Review access, including grants revoked since the copy. Run
   `kit.py project list --root KIT` and save each project's ID, name and capture
   settings before removal. If a listed project lacks its grant, run
   `kit.py project remove --root KIT --project PATH` first. Reconnect it and any
   later projects with `kit.py project install --root KIT --project PATH --id OLD_ID`.
   Add `--name OLD_NAME` if the name differs from the folder name. Reuse the
   original capture settings. A new ID leaves queued turns in the old queue.
   For each command, review the plan and repeat with `--apply`. See
   [project removal and installation](managed-capture.md#adding-or-removing-a-project-the-kits-project-list).
   Queued turns for missing grants become blocked.
   Use the hook with its configured project environment and `--retry-blocked`,
   then `--flush` (`claude-code-stop-hook.sh` or `codex-capture-hook.sh`).

## Exact legacy instruction migration in normal update

`tools/kit.py update --instruction-spec /absolute/private/spec.json` is an explicit
one-time registration, not a general text-replacement facility. It supports only
five reviewed legacy recipes: the known legacy global Agents/Claude entry bodies, two
known obsolete project transcript-size clauses, and an **existing empty** default
Codex `AGENTS.md`. Three seed recipes (`seed-agents-entry`, `seed-claude-entry`,
`seed-codex-entry`, each with an empty fragment) create the global entries for a
home that has none. A specification may contain up to five targets. No project hooks, grants, server settings or task records are
changed. The ordinary complete component selection and package verification still
apply. After registration, the same normal update command without the spec
reconciles the pinned targets. Unknown content is preserved and blocks migration.

The private schema is:

```json
{
  "schema": 1,
  "home": "/absolute/owner-home",
  "managed_root": "/absolute/managed-kit",
  "targets": [
    {"recipe": "legacy-project-size-1", "project": "/absolute/owner-home/project", "fragment": "EXACT reviewed legacy clause"},
    {"recipe": "empty-codex-entry", "project": null, "fragment": ""}
  ]
}
```

The example clause is a placeholder and will be rejected. Only the built-in
SHA-256 identities of reviewed fragments are accepted; replacement bytes are
created by the updater, never supplied by the spec. Keep the real spec private
(owner-only file). Global targets are fixed under the declared home; project
recipes target only the declared checkout's `CLAUDE.local.md`. No discovery scan,
symlink migration, unknown variant normalization, or automatic registration occurs.
The empty Codex recipe matches the **whole existing file**, not an empty substring.
Other recipes, except the seeds, still reject empty fragments. A seed target must be
absent (an existing empty Codex `AGENTS.md` is also accepted and keeps its mode); any
other existing file, even with the generated bytes, is foreign and blocks. The plan
checks that the nearest existing parent of each target it will write is writable
before any write; unchanged targets are exempt. Once
registered, a seed must stay the generated bytes on the inode the kit published.
A missing or edited seed blocks naming its recipe and short hashes, never its
contents; a seed on another inode blocks as changed ownership. Rollback returns an
absent target to absent and an empty one to empty. A nondefault `CODEX_HOME` or any global
`AGENTS.override.md`, including a dangling link, blocks the empty and seed Codex recipes.

Generated global entries explicitly require reading the installed canonical entry
before work, skills and delegation. They preserve the shared source-of-truth,
bounded subagent progress and launched/returned accounting rules. The Codex entry
also explicitly routes to the verified repository-root `AGENTS.local.md` when
present. Claude receives its supported `@` import as well; no assumption is made
that Codex parses Claude-style imports or discovers `~/.agents/AGENTS.md` itself.
Project managed blocks similarly include an explicit reading instruction alongside
Claude syntax. Static pointer verification is **not** evidence that an already-open
or new native session actually loaded those instructions.

The default update is a read-only plan. Review its exact target hashes and execute
only with `--execute --exclusive-window --plan-id <id>`. There is one shared-home
writer binding, root lineage, and a pending barrier: normal updates/rollbacks cannot
bypass an unfinished instruction transaction. Existing registered capture may be
included only when its plan changes **no host configuration** and no registration. Two capture
changes are admitted on their own: an interpreter rebuild (`--capture-rebuild`) and one first
registration ([conditions](managed-capture.md#first-registration-after-the-instructions-are-registered)).
Private receipts contain full original documents and must not be published.
Targets retain their original modes; receipt/state directories are private. Arbitrary
appended user instructions remain byte-for-byte intact; unknown/ambiguous policy
fragments block instead of being guessed or silently deleted.

This is a journaled **multi-resource operation, not an atomic group**. Preimages are
validated and durably saved before delegated installation. A partial failure reports
`BLOCKED` with its outer transaction ID and leaves a pending journal. Do not replay,
clear markers, or roll back a subordinate kit/capture transaction directly. Use the
**same reviewed package's updater** (retain the package for recovery):

```sh
python3 -I -B /absolute/reviewed-package/tools/kit.py rollback \
  --root /absolute/managed-kit --transaction <outer-id>
# After inspecting that fresh rollback plan:
python3 -I -B /absolute/reviewed-package/tools/kit.py rollback \
  --root /absolute/managed-kit --transaction <outer-id> \
  --execute --exclusive-window --plan-id <rollback-plan-id>
```

Rollback restores the exact captured preimage, including an empty Codex file only
when it was originally empty. An initially canonical file stays canonical. All
restore bytes, target states, latest lineage and delegated transaction ownership
are checked before restoration; foreign edits or uncertain child outcomes block.
The shared-home writer binding remains after rollback, preventing another managed
root from independently taking over the same instruction targets.

### When a managed instruction file was edited by hand

Rollback compares each whole instruction target with the two states it recorded (before and after the update); an
update re-classifies the target's managed fragments and also stops on content it cannot classify. A hand edit anywhere
in a target therefore blocks both. `kit.py rollback` then reports

    INSTRUCTION_TARGET_EDITED: ... target <n> recipe <recipe> sha256 <current> expected <hash>[ or <hash>]

with 12-hex hash prefixes and no path. `<n>` is the target's position in the transaction's instruction files, in the
same order as the update plan and the private receipt list them. To reconcile:

1. Copy your change somewhere outside the managed targets.
2. Put the target back to exactly the bytes the kit wrote: its sha256 must start with one of the expected prefixes
   (`shasum -a 256 <file>`). The private receipt holds both recorded documents.
3. Re-plan, review, then execute the rollback or update as usual.
4. Keep personal or project rules in the project's `AGENTS.local.md`, or change a managed target only through a
   reviewed instruction spec, not by editing it in place.

Never clear the pending barrier, edit a receipt or replay a subordinate transaction to get past this block.

### Why this transaction boundary

The shared-home binding is intentionally permanent: silently allowing a second
managed root to take over the same global instruction files would leave two
independent rollback histories able to overwrite one another. Root takeover needs
an explicit separately reviewed migration, not an automatic retry or owner-file
removal. A root-only lock was rejected because two roots can address the same home.

The outer journal is necessary because installing the canonical kit and updating
host pointers are separate resources. A direct edit followed by a kit update has
no common preimage or child ownership evidence; automatically replaying a failed
subordinate operation can also select a historical transaction with the same plan.
The chosen recovery binds new receipt identity, latest lineage, capture dependency
files and preimages, then uses each subordinate's existing guarded rollback. Exact
owned terminal pending cleanup is allowed only after full restored-state validation;
foreign edits remain blocking. Rollback CAS uses the validated plan's signatures,
never a freshly observed replacement baseline.

Legacy residue detection uses a fixed codepoint-length/SHA-256 commitment table for
reviewed obsolete fragments. The raw personal instruction prose remains in the
private registration. This is exact bounded matching, not general language detection,
regex rewriting, or an exception to the repository's source-language rules.
