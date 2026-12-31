# Global Claude archive capture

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

## Normal update, not a separate hidden installation

Initial enrollment requires an explicit reviewed capture specification. Supply it to
the normal managed-kit update, retaining the complete selected component set. Review
the combined plan before execution under an exclusive configuration-writer window.
Once registration succeeds, later normal updates reconcile the pinned registration
without asking agents to repair each project by hand. Changing enrolled scope is a
new explicit specification change, not an incidental package update.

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

A registration that stopped at any point is undone with `kit.py rollback` of the outer instruction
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
first enrollment. The global hook command and the registration stay unchanged. Each
command below prints a plan; add `--apply` to write:

- `kit.py project migrate --root <kit> [--include-root <root>]` builds the list once from the
  registered rows and any project-local capture hooks of the named roots. It writes only the
  list and stops unless the list regenerates the current mapping byte-for-byte.
- `kit.py project archive --root <kit> --operator-secret-file <file> --capture-dir <dir>
  --search-dir <dir> --search-routes <kit>/runtime/storage/deploy/search-client/search-routes.json
  [--worker launchd --agents-dir <dir> --log-dir <dir> --python <python3>]` records, once per
  host, where archive access for new projects comes from: paths only (0600), never a secret.
  Without it, install behaves as below with `--capture-credential` or `--no-capture`.
  `--endpoint http://127.0.0.1:<port>` names an archive on another port than 8780; see
  [Archive endpoint](#archive-endpoint).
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
- `kit.py project list --root <kit>` prints entries and capabilities (capture, search alias),
  never route or credential paths. `unfinished_installs` names each install that began to ask the archive
  and is not in the list yet. `--dashboard-config` prints the dashboard's project list
  generated from the kit list (below).
- `kit.py project group --root <kit> --project <root> --group <name>` (or `--ungroup`) sets the
  entry's group. Membership is the field on each member, so it is mutual and transitive; only the
  list is written. Archive search does not apply groups yet.
- `kit.py project move-root --root <kit> --project <old root> --to <new root>` points an entry
  at its moved checkout (the kit never moves files). The entry, the generated mapping and
  dashboard rows and the new checkout's managed block change in one guarded write, or nothing
  changes and every blocker is named: the old root still exists, or the instruction registration
  or a hand-kept dashboard config names the old root.
- `kit.py update` (plan and execute) checks every listed project with the install dry-run and
  adds a `projects` report: OK, NEEDS_REPAIR with the changes and the `project install` command
  that repairs them, or PROBLEM with its reason. It repairs nothing.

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

`kit.py project worker --root <kit> --install [--home <home>]` prints a plan; add `--apply` to write. It installs one supervised
process, [capture_worker.py](../runtime/storage/deploy/capture-bridge/capture_worker.py), that every 30 seconds sends at most one queued turn per
project and provider: the Codex queues, and the Claude Code queues when `archive.json` records worker kind `none`. The LaunchAgents
per project (worker kind `launchd`) stay as they are and serve Claude Code.

- It is `~/.config/systemd/user/ai-factory-capture.service` on Linux and `~/Library/LaunchAgents/local.ai-factory.capture-worker.plist` on
  macOS, recorded in `<kit>/.ai-factory-state/workers.json` (0600, no secret). Its messages are in
  `journalctl --user -u ai-factory-capture`, or in `<kit>/.ai-factory-state/capture-worker.log` (which the kit does not rotate): no text and no secret.
  An attempt is a line each time; a blocked queue or a row that cannot be sent only when that changes.
- It reads the project list's mappings again in every cycle, so projects come and go without a restart, and it idles when nothing is
  captured. One project that fails does not stop the others: a row whose project folder or credential file is missing, moved or behind a
  symbolic link is skipped and named in the messages, and its queued turns wait on disk; a row with an unusable queue folder is also skipped
  alone. The capture hooks accept a mapping with a missing or moved folder or credential file; when one of the two is behind a symbolic link,
  they refuse the whole mapping until that row is repaired or its project removed. A mapping that is invalid as a whole stops all its rows. After a kit update it ends itself and the supervisor starts the new code.
- The files are written in one guarded write and the supervisor is called after it. After a stop or a refusal anywhere, repeat the same
  command. A file, unit or label with this name that the kit did not write, or a file changed since, is never touched.
- A symbolic link on the way to the unit, the plist or the state folder (dotfile managers make such links for `~/.config`) is refused with its
  path. For `setup` the row is then CONFLICT; behind a link to the unit or the plist only the worker waits, and the rest is done.
- Sign of life: the worker touches the empty file `<kit>/.ai-factory-state/capture.worker` (0600) at the start of each cycle and before each
  row. When the supervisor holds the worker but this file is older than three minutes, and the installation too, `project list` says SILENT and `setup`
  WAITING_OWNER: it may end at every start, so nothing is started again and again. Read its messages, correct the cause, then repeat `--install --apply`.
  Right after a login or a sleep of the computer this can show for a moment. A fresh sign says that it runs, not that every queue is sent.
- `--remove --apply` stops it and deletes its file, its record and its sign of life; queued turns stay on disk. For three minutes after that the Claude hooks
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
- NOT_TESTED: a real systemd (the unit's quoting, `Type=exec`, the answers of `systemctl --user`, lingering), a real launchd with this
  label, and WSL2. The tests use recording fakes for both.

### The dashboard's project list

For the dashboard managed by [setup](reference/managed-kit-connections/dashboard.md#the-dashboard-that-setup-creates), run setup again after install, remove or move-root so Docker sees the new inputs. New setup installs normally get an id automatically.
With an existing dashboard, a project added during `setup --no-dashboard` stays off.
Run `kit.py project install --root KIT --project PATH --dashboard-id ID --apply` and apply setup again to add it.
Use `project install --no-dashboard` to turn a card off. Recreating the dashboard restores disabled cards.

An entry may carry a `dashboard` capability `{id, name, workflow?, updateLabel?, aliases?}`. Every list
write also writes `<kit>/.ai-factory-state/dashboard-projects.json` (0600): the dashboard's
projects config for the entries that have it, in list order, with `root` = the entry root;
the file is absent when no entry has it. The kit checks the dashboard's own rules before
writing (id and alias shape and uniqueness, name ≤ 80, workflow ≤ 560 and updateLabel ≤ 40 UTF-8 bytes
without paths or URLs, ≤ 8 aliases, a clean absolute root, ≤ 32 projects); with Go present
the bytes are also checked by the dashboard validator. A generated file edited outside the
kit stops the write.

- `kit.py project install ... --dashboard-id <id> [--dashboard-name <name>] [--dashboard-workflow <note>] [--dashboard-update-label <label>]`
  sets the capability (the name defaults to the current one, then the entry name; the workflow
  note, shown on the project's card, and the Update stage label (default on the card:
  «Розгортання»; the kit's own project uses «Оновлення kit») are kept unless given, and an
  empty value removes them);
  `--no-dashboard` removes the capability; without either flag it is kept.
- `kit.py project dashboard-import --root <kit> --from <projects.json>` imports a hand-kept
  dashboard config once: each row is matched to a list entry by root; an unknown root or an
  entry that already has a different id stops with nothing written.
- To switch, run `kit.py project dashboard --projects <kit>/.ai-factory-state/dashboard-projects.json`
  and start the manual dashboard containers with `DASHBOARD_PROJECTS` set to that file. For the binary configuration,
  the `restart` field asks you to run setup again.

A write takes the kit lock, backs up every file it may change, writes the list last and
restores the backup on failure; an interrupted write is restored by the next write command.
It refuses while a kit update is unfinished and when the mapping was edited outside the
kit. A linked worktree is captured as its main checkout's project. After the list changes
the mapping, rolling back a capture or instruction transaction recorded before that change
is refused, because its recorded mapping no longer matches.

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
keeps a whole-file check.

### Registration specification

The private specification has `schema: 1`, `home`, `managed_root`,
`registration_root`, `mapping_path`, `python`, and `projects`. When the kit holds an
approved interpreter pin, `python` may be omitted and the pinned path is used; an
explicit value must equal it (see Interpreter approval in
[managed kit connections](managed-kit-connections.md)). Each project row names
`root`, `project` (UUID), `source_instance`, `credential_file`, `queue_dir`, and
`status_file`. The optional `retire` list names exact `path`, `command`, and
`hook_sha256` values. Obtain these from an authorized local inventory, not from a
portable example containing invented identities. The mapping and registration store
must be private; credentials remain in their original approved files.

Initial read-only plan (append every previously selected `--component`):

```sh
python3 -B "$PACKAGE/tools/kit.py" update --package "$PACKAGE" --root "$KIT" \
  --capture-spec "$PRIVATE_SPEC" --component core --component capture-bridge
```

The two components shown are a minimal example, **not** permission to remove the
other components in an existing kit. Execute the exact reviewed plan with
`--execute --exclusive-window --plan-id '<combined-plan-id>'` and the same inputs.
On subsequent updates omit `--capture-spec`: the existing pinned registration is
reconciled automatically. Retain the returned integrated transaction ID and exact
package for guarded rollback. No rollback or retry should be inferred from a generic
error; inspect the reported phase and its linked receipts first.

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
