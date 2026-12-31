# Global Claude archive capture

Use this guide to register archive capture, change project access or recover from an interrupted write.

Key words: Stop, Claude, Codex, archive endpoint, grants, SETTINGS_EDITED, rollback, capture worker, dashboard.

The managed kit supplies one shared dispatcher and bridge. A command-hook
registration is separate from installing those files. An explicitly approved
private mapping enrolls exact physical Git roots, each with its own existing
capture-only credential, source identity, queue directory and private status file.
No credential values or machine paths belong in this repository's portable package.

A global Claude `Stop` hook routes by the event's canonical working directory and
verified Git root. It does not treat arbitrary child directories or nested repositories
as enrolled by prefix. Unknown projects are ignored before opening their transcript
or any credential. Git failures, symlink ambiguity, duplicate identities and malformed
mappings fail closed. The server still checks grant scope and consent on every send;
a local mapping cannot grant server access or restore revoked consent.

## Checks before a write

A project list write (a `kit.py project` command that changes the list, with `--apply`) takes the kit lock, backs up every file it may change, writes the project list last and
restores the backup on failure; an interrupted write is restored by the next write command.
It refuses while a kit update is unfinished and when the mapping was edited outside the
kit. A linked worktree is captured as its main checkout's project. After the list changes
the mapping, rolling back a capture or instruction transaction recorded before that change
is refused, because its recorded mapping no longer matches.

This does not apply to an interrupted first registration: undo it as in
[SETTINGS_EDITED and registration rollback](#settings_edited-and-registration-rollback). For any other interrupted
registration, inspect the reported phase and its linked receipts first.

The update must verify package integrity before loading its connector and bind its
plan to the exact specification, installed state and host-file before/desired hashes.
A package install alone without an authorized registration never activates capture.
Use the CLI help for the exact plan, execute and recovery options shipped with the
version being installed; never substitute an unreviewed sequence of manual edits.

`~/.claude/settings.json` is shared with other tools and the owner. The
registration pins only its own `Stop` hook and the `permissions` section there: other
edits are not drift, a changed or missing own hook is `registered hook drift`, and a
changed `permissions` section is `registered permissions drift`. When nothing of its own
changes, the owner's exact bytes and formatting are kept. Every other registered file
keeps a whole-file check. Rollback is stricter: it compares the whole file, see [SETTINGS_EDITED](#settings_edited-and-registration-rollback).

| When you need to | Read |
|---|---|
| Prepare a private specification and review the update plan | [Registration specification](reference/managed-capture/registration.md) |
| Migrate a list, configure archive access, inspect, group or move projects | [Project list commands](reference/managed-capture/projects.md) |
| Install the shared worker or investigate a stalled queue | [Worker installation and diagnostics](reference/managed-capture/worker.md) |
| Configure cards or import a dashboard list | [Dashboard configuration](reference/managed-capture/dashboard.md) |

## Normal update, not a separate hidden installation

Initial enrollment requires an explicit reviewed capture specification. Supply it to
the normal managed-kit update, retaining the complete selected component set. Review
the combined plan before execution under an exclusive configuration-writer window.
Once registration succeeds, later normal updates reconcile the pinned registration
without asking agents to repair each project by hand. Changing enrolled scope is a
new explicit specification change, not an incidental package update.

If the global instructions are already registered, first meet the [first registration conditions](#first-registration-after-the-instructions-are-registered). Then follow the [specification and plan steps](reference/managed-capture/registration.md).
Keep the mapping and receipts private. Execute only the reviewed plan with the same inputs and all selected components.
Keep the transaction ID and package for rollback. Check the phase and receipts before retrying or rolling back after a generic error.

### First registration after the instructions are registered

Once the global instructions are registered (for example by phase 1 of the bootstrap), an update
refuses any change of the capture configuration with `CAPTURE_CHANGE_REFUSED`, except an interpreter
rebuild and one **first** registration. The order is: update the kit's components as its own step,
`project install --no-capture` for each project, the first registration, then
`project capture --enable` for each project to capture.

`kit.py update --capture-spec <file>` with the installed package and its complete component set is a
first registration when all of these hold:

- the kit payload and the instruction targets do not change;
- there is no capture registration, and every earlier capture receipt is rolled back;
- the project list exists, has no captured project and no interrupted write;
- the specification names the same home, has `"projects": []` and no `retire`;
- the only host file that changes is `~/.claude/settings.json`, by the one owned `Stop` hook, and no
  hook in it runs a capture dispatcher yet, also not one with another mapping (`CAPTURE_HOOK_EXISTS`).

The mapping file appears with the first captured project; until then the hook ignores every turn, and
`--capture-rebuild` is refused (`CAPTURE_REBUILD_NEEDS_A_PROJECT`): enable one project first, or roll
the registration back. While a registration is unfinished, further updates are refused.

### SETTINGS_EDITED and registration rollback

A first registration (section above) that stopped at any point is undone with `kit.py rollback` of the outer instruction
transaction, and can then be run again, as long as nobody edited `settings.json` in between. Rollback
compares the whole file, also for a finished registration: after any other edit it is refused with
`SETTINGS_EDITED`. Keep that edit aside, put the file back to the bytes the transaction left, roll
back, then make the edit again. The private receipts hold those bytes: of the capture registration
(`<registration_root>/.ai-factory-state/receipts`), `plan.changes` has the file with the hook and
`backups` the file before it, both base64. A mapping file changed by hand blocks the rollback too.

Rolling back a finished first registration is refused while a listed project is captured
(`CAPTURED_PROJECTS_BLOCK_ROLLBACK`): remove those projects first. Removing one revokes its grants, so
the archive must answer; while it is down there is no way to roll the registration back.

## Archive endpoint

`<kit>/.ai-factory-state/archive.json` is the only source of the archive endpoint. The Claude
dispatcher and the Codex catcher read it on every delivery; only `http://127.0.0.1:<port>` is
accepted. Without the file both use `http://127.0.0.1:8780`. A file that cannot be read or is not
valid stops delivery with the status error `invalid archive configuration`; it never falls back.

- Delivery queues are keyed by endpoint. `kit.py project archive` refuses another endpoint while
  waiting or blocked rows would stay behind, and says how many and for which endpoint. Rows already
  keyed to the new endpoint do not count: the change is what gets them sent. The kit names an
  endpoint only for the Claude and Codex queues of routes it records; other rows are reported as
  "another endpoint, or a route the kit does not know" (for example a Codex mapping with its own
  source name, or a removed project).
- `--leave-undelivered <count>` changes the endpoint anyway. The count must be exactly the refused
  one, and it is checked again under the lock. Every row stays on disk; it can be sent only while its
  own endpoint is the recorded one.
- `kit.py project list` reports undelivered rows known to be keyed to an endpoint other than the one
  in use as `undelivered_elsewhere`. Rows whose endpoint the kit cannot tell are counted under
  `undelivered_unidentified`; they may simply be waiting for the endpoint in use.
- Not checked: project-local hooks, a custom `AF_CODEX_QUEUE_DIR`, a custom queue directory of a
  project added with `project install` and removed since, and a turn that a hook queues at the moment
  of the change.
- After a change, rerun `project install` for each project with archive access (it updates the
  search route and the worker file) and restart that project's capture worker. The one worker of the kit
  (below) reads the endpoint again in every cycle and needs no restart.
- A release older than this rule posts to port 8780 only. While capture is on and another port is
  recorded, `kit.py rollback` to such a release is refused with `ARCHIVE_ENDPOINT_BLOCKS_ROLLBACK`
  and the ways out. Recovery of an unfinished transaction is never refused for this reason. Only
  `rollback` is guarded: `kit.py update` to such an older package is not refused, and capture then
  posts to port 8780 again. The guard also cannot see a host that has only Codex hooks that the kit
  did not register.

## Adding or removing a project: the kit's project list

Once the kit has a project list (`<kit>/.ai-factory-state/projects.json`), the list owns
the mapping and the registered specification's `projects` rows are only the historical
first enrollment. The global hook command and the registration stay unchanged.

Use the [project list commands](reference/managed-capture/projects.md) for migration and archive configuration.
Migration requires a byte-for-byte mapping match. Record only paths to secrets. Before changing ports, check the [archive endpoint](#archive-endpoint) for stranded queues.

Each command below prints a plan; add `--apply` to write:

- `kit.py project install --root <kit> --project <root> [--id <uuid>]` with the archive
  configured connects the project and issues its archive access under the operator's
  authority: mints the archive project (an existing one only with an explicit `--id`), turns
  on claude-code capture consent, issues a capture-only and a search-only agent grant
  (`p-<id>-capture`, `p-<id>-search`), writes their credential files 0600 in the configured
  directories, adds the search route alias (the project name) and a search contract
  (`<kit>/.ai-factory-state/search-contracts/<id>.md`, pointed to from the managed block),
  the mapping row and, on macOS, a LaunchAgent worker which it starts. A failure after a
  grant was issued revokes it and restores every file. A rerun issues nothing: it checks each
  recorded grant with its own files (`/v1/whoami`) and the worker; a missing worker is started,
  a refused grant or a missing file stops with its name (remove and install again).
  An install that stops or fails after it began to ask the archive is finished by the same command
  with the same options. Before its first change on the archive it records the project id, name, root,
  archive endpoint and the grants it will ask for in `<kit>/.ai-factory-state/project-enrolments.json`
  (0600, no secret). The repeat uses that id, so no second archive project appears, and first revokes the
  earlier grants, whose secrets are lost. The record is cleared in the same guarded write that adds the
  project to the list. A repeat with another `--id` or `--name`, another capture choice or another recorded
  archive endpoint is refused and names the command that drops the unfinished install:
  `kit.py project remove --root <kit> --id <id> --apply`.
  `--no-capture` issues only the search grant. `--capture-credential <file>` instead uses an
  existing credential and issues nothing; the kit then does not manage that project's grants.
- `kit.py project capture --root <kit> --project <root> --enable` turns capture on for one listed
  project that was installed with `--no-capture` and has kit-managed archive access. The plan prints
  a `plan_id`; write with `--apply --plan-id <id>`. It turns on capture consent, issues the
  capture-only grant, writes its credential file, the mapping row and, with launchd workers, the
  worker, which it starts. The project id, name, group, search grant and every other capability stay.
  After a failure or an interruption run the same command again: it finishes the same project, and a
  grant whose secret was lost is replaced. `install` never turns capture on for a listed project with
  kit-managed access. There is no disable form: remove the project and install it again with
  `--no-capture`. That install needs again everything the entry held: `--id` with the old id (without
  it the project gets a new, empty archive project), `--name` if it is not the folder name, the
  `--obsidian-*`, `--dashboard-*`, `--work-dir` and `--rules-path` options, and then `project group`.
- `kit.py project codex --root <kit> --project <root> --enable` captures Codex for one listed project whose Claude
  capture the kit manages; `--disable` stops it, and `--disable --all` stops it for every project. See
  [Codex capture](#codex-capture).
- Without a worker each captured turn sends one queued item, possibly an older one, so a backlog left by an outage does not
  shrink by itself. With `--worker none` (the default outside macOS) no project gets a worker of its own:
  `kit.py project worker --install` installs [one for the kit](#the-capture-worker).
- `kit.py project remove --root <kit> --project <root>` removes the managed block, the entry
  and the mapping row. For kit-managed archive access it first revokes each recorded grant
  (stopping before any change if one fails), stops the worker and deletes the plist, route
  alias, search contract and credential files; archive data and consent are kept. Otherwise
  archive data, grants and credential files are kept. For an unfinished install (above) it revokes the
  grants that install may have issued and drops its record; the archive project, if it was created, stays.
  It also revokes the capture grant of a `project capture --enable` that stopped before the project list
  recorded it. When `project-enrolments.json` cannot be used, a listed project can still be removed: the
  file stays and the answer says that grants of the installs it names may still be live.

For list output, group changes, checkout moves and update reports, see [project list commands](reference/managed-capture/projects.md).
A move stops if the old root exists or the instruction registration or a manual dashboard config still names it.

### Codex capture

`kit.py project codex --project <root> --enable` prints a plan with a `plan_id`; write with `--apply --plan-id <id>`. The
first project adds two groups to `~/.codex/hooks.json` (UserPromptSubmit and Stop, label "AI Factory Codex capture"); every
project gets a row in `<kit>/.ai-factory-state/codex-capture.json` (0600, paths only), which is both the record and the
mapping of the [catcher](../runtime/storage/deploy/codex-capture/README.md). It uses the capture credential that the project
already has and turns the Codex consent on again; no new grant is issued. After a stop anywhere the same command finishes.

- **Review.** Codex runs a new or changed hook only after you trust it: open `/hooks` in Codex and trust both hooks with
  our label. The kit never writes trust and cannot read it. `kit.py project list` names the hooks that have not run yet with
  the present command (`hooks_not_run_yet`): that both have run is the only proof, and it does not say that they are
  trusted now.
- Codex keys trust by file, event and position. The kit therefore appends its groups after yours and never moves another
  group: a removed group that is not the last of its event becomes an empty one (`{"hooks": []}`). The dashboard reminder
  follows the same rule in this file.
- A Codex capture hook that the kit did not register (user-level or in the project) is never changed, and then the kit
  registers none: every turn would be captured twice.
- Every command that writes the project list regenerates the rows in the same guarded write. `project remove` drops the
  row, and the last one takes the hooks and the file away. When the hooks file cannot be edited, the project is removed and
  its grants are revoked all the same; the answer names the hooks that stay (they capture nothing) and the command that
  removes them later.
- After `kit.py python set` with another interpreter, `project list` and `kit.py update` say so; repeat `--enable` to write
  the hooks again, and then review them again.
- Close every Codex session before you enable capture again after `--disable`: an old session still runs the same command,
  and its events would count as proof for hooks in a new place that you have not reviewed.
- `--disable` does not delete turns that are already queued: they stay in `capture-queue` beside the capture credential.
- Each event sends one queued item; the rest is sent by [the capture worker](#the-capture-worker).
- While the hooks are registered, `kit.py` refuses with `CODEX_CAPTURE_BLOCKS_THIS_CHANGE` an update, a component choice or
  a rollback that would leave a catcher that does not select by Git root, or none. An older release run with its own
  `kit.py` has no such guard: turn Codex capture off first with `kit.py project codex --disable --all`.
- NOT_TESTED: a real Codex session and its trust review, and whether Codex accepts an empty group.

### The capture worker

Before installing, follow [worker installation and diagnostics](reference/managed-capture/worker.md).
Review the plan before adding `--apply`. For SILENT or WAITING_OWNER, check the messages and correct the cause before reinstalling.

- The worker reads the project list's mappings again in every cycle, so projects come and go without a restart, and it idles when nothing is
  captured. One project that fails does not stop the others: a row whose project folder or credential file is missing, moved or behind a
  symbolic link is skipped and named in the messages, and its queued turns wait on disk; a row with an unusable queue folder is also skipped
  alone. The capture hooks accept a mapping with a missing or moved folder or credential file; when one of the two is behind a symbolic link,
  they refuse the whole mapping until that row is repaired or its project removed. A mapping that is invalid as a whole stops all its rows. After a kit update it ends itself and the supervisor starts the new code.
- The service file and its record are written in one guarded write and the supervisor is called after it. After a stop or a refusal anywhere, repeat the same
  command. A file, unit or label with this name that the kit did not write, or a file changed since, is never touched.
- A symbolic link on the way to the unit, the plist or the state folder (dotfile managers make such links for `~/.config`) is refused with its
  path. For `setup` the row is then CONFLICT; behind a link to the unit or the plist only the worker waits, and the rest is done.
- `kit.py project worker --root <kit> --remove --apply` stops it and deletes its file, its record and its sign of life; queued turns stay on disk. For three minutes after that the Claude hooks
  may still leave the sending to it. Removing the last project does not remove the worker.
- Linux: systemd must run (in WSL2 `[boot]` and `systemd=true` in `/etc/wsl.conf`, then `wsl --shutdown` in Windows), and only the login home of
  this user can have the worker. Without `loginctl enable-linger` it stops when your last session ends; the answer says so.
  An interpreter with a quote, a backslash or `$` in its path is refused.
- A worker that you supervise yourself may stay: an item is leased for 60 seconds, so two workers do not send the same one, and the archive
  keeps a repeated one once. When you supervise `capture_worker.py --kit <kit>`, its sign of life makes the row of `setup` EXTERNAL, also with
  Codex captured, and `kit.py project worker` is not needed. A bridge `--worker` for one project serves only its Claude Code queue.
- After `kit.py python set` with another interpreter, `project list`, `kit.py update` and `setup` say so; repeat `--install --apply`.
- While it is installed, `kit.py` refuses with `CAPTURE_WORKER_BLOCKS_THIS_CHANGE` an update, a component choice or a rollback without
  `capture_worker.py`. An older release run with its own `kit.py` has no such guard: remove the worker first.

### The dashboard's project list

Before adding, removing or importing cards, follow [dashboard configuration](reference/managed-capture/dashboard.md).
An external edit to the generated file blocks the write. Recreating the dashboard restores disabled cards.
After install, remove or move-root, rerun setup for a setup-managed dashboard so Docker sees the new inputs.

## Safe migration from project hooks

Inventory the exact old command and full hook definition digest for each registration
to retire. A filename or the word `capture` is not proof of ownership. Preserve
unrelated hooks, matchers, permissions and project work. Include accidentally installed
parent-directory hooks explicitly rather than assuming they are inherited.

Publish the global registration before retiring the identified local hooks. During
any overlap, both routes must preserve the same endpoint, project, source, principal,
queue directory and immutable transcript record IDs. The durable queue, not an
assumption about host ordering, deduplicates repeated events. Do not stop active
sessions. Host settings reload and native invocation require separate observation.

The transaction is atomic per file, not atomic across all host/project files. Record
private backups and before/after signatures before mutation. An interruption is a
blocked reconciliation task, not permission to replay. An exclusive writer window
is required: a digest check plus rename is not true compare-and-swap against unrelated
writers. The registration receipt binds whole settings-file signatures: even an
unrelated later settings edit can block reconciliation or rollback. This is an
explicit review/reconciliation requirement, not permission to overwrite that edit
or a claim of automatic merging. Rollback must restore the local hooks before removing the global hook, and
must refuse unknown edits. Retain queued records and delivery receipts on rollback.

## Delivery and acceptance

The hook uses the existing bounded private durable queue. A timeout is ambiguous;
workers retry identical frozen payloads, and a successful hook exit is not evidence
of delivery. Project-scoped supervisors remain necessary for retry without new user turns
and for login recovery; `project install` creates one only for kit-managed archive access, and
`project worker` creates the one of the kit. Do not put credentials in supervisor arguments
or logs. A new dispatcher does not backfill previously missed conversations.

Verify separately: package signatures, global registration, exact mappings, retired
managed duplicates, private status paths, running scoped workers, queue counts, native
Claude events and a complete paginated search. A zero-hit page with a cursor does not
establish absence. Use clearly labeled synthetic turns and report them as retained test
records. Tests of restartable workers do not establish Mac reboot behavior. Model
choice is separate from command-hook registration: the host invokes the command.
