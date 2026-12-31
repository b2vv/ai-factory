# Set up a new machine

Start with one Git project. You will get shared skills and instructions, a local
conversation archive, capture and search for that project, and a dashboard card.
Only downloads need outside access during setup. The archive and dashboard use loopback. Your agent still uses its own service. You choose which
projects to capture, review hooks, sign in yourself and arrange backups.

With an agent, use the [onboarding prompt](ai-assisted-onboarding.md#new-machine).
You will run the write step yourself.

## Before you start

Install [Git](https://git-scm.com/downloads) for the source and projects.
The setup tool runs on [Python](https://www.python.org/downloads/) 3.9+ and
names missing tools. For the kit and hooks install Python 3.13+ where the
[interpreter check](../reference/managed-kit-connections/python.md#interpreter-approval) accepts it.
Use a path owned by you or root, including its parent folders, with no group or
public write access and no access control lists. On macOS the check allows
admin group writes under standard Homebrew paths.

Start [Docker](https://docs.docker.com/get-started/get-docker/) with
[Compose](https://docs.docker.com/compose/install/) and
[buildx](https://docs.docker.com/build/install/) for the archive and dashboard.
Install and sign into [Claude Code](https://code.claude.com/docs/en/setup),
[Codex](https://developers.openai.com/codex/cli/) or both for terminal sessions.
Use the normal agent home so the hooks reach the right settings.

**Mac.** Use your login account and local folders. Check that Git, Python and
Docker are on your terminal path. Allow downloads for the first build.

**WSL2.** Run the tools and agents inside Linux. Keep the home, clone, kit
and projects on the Linux filesystem, away from Windows mounts such as
`/mnt/c`. Hooks miss agents running on the Windows side. For the worker,
merge these lines into `/etc/wsl.conf` if systemd is off.

```ini
[boot]
systemd=true
```

Save your work. Run this in Windows PowerShell and reopen Linux.

```powershell
wsl --shutdown
```

To keep the worker running after the last logout while Linux is up, run this
in Linux.

```sh
loginctl enable-linger
```

## Get the source

Run each block in the same terminal. In a new terminal, start `bash` again
and restore the folder variables and project arguments before continuing.

Ask for the trusted Git URL and approved commit. Start Bash with `bash`. Enter the URL,
then the commit, each on its own line. Keep the source clone clean.

```sh
{
  FACTORY_HOME="$HOME"
  SOURCE="$FACTORY_HOME/factory-source"
  KIT="$FACTORY_HOME/ai-factory-kit"
  read -rp "Source URL: " SOURCE_URL
  read -rp "Approved commit: " REVISION
  git clone "$SOURCE_URL" "$SOURCE"
}
```

Check out that revision and compare the printed commit with the approved one.

```sh
git -C "$SOURCE" checkout --detach "$REVISION"
git -C "$SOURCE" rev-parse HEAD
```

Clone your project with Git using your own access. Choose its main Git checkout with a commit. Enter its absolute folder
path. Use a separate, new folder for the kit. Keep these variables in this shell.

```sh
{
  read -rp "Main checkout: " PROJECT
  git -C "$PROJECT" rev-parse --show-toplevel HEAD
  set -- --home "$FACTORY_HOME" --kit "$KIT" --project "$PROJECT"
}
```

## Preview and install

For more than one checkout, set the [project arguments](#several-projects) now.
Use only projects whose conversations you want in the archive.

Run the preview. It reads local state and lists what it would change.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" setup "$@"
```

Read the reason and action in every row. Expect MISSING for new parts and
PRESENT for installed ones. Check the release, project, Docker context, ports
and numbered actions. Look for the kit, archive, project, capture, worker and
dashboard. Resolve any CONFLICT or WAITING_OWNER that blocks them.
Ignore the optional agents row unless you received a private agents folder.

Close **all Claude Code and Codex sessions** in this home, including the one
helping you. Keep other writers out until setup ends. In your separate terminal,
run the next block and paste just the preview id when it waits for input.

```sh
{
  read -rp "Preview id: " PREVIEW
  python3 -B "$SOURCE/tools/bootstrap_host.py" setup "$@" --apply --exclusive-window --preview-id "$PREVIEW"
}
```

Exit 0 means done or nothing to do. Exit 1 means refused or stopped. Exit 3
means part of the work still waits. Read the last lines, even when the command
created files.

In the project, check `git status --ignored`. Review the new `.gitignore` rules
and `work/` files for commit. Keep `AGENTS.local.md`, `CLAUDE.local.md` and
`.scratch/` local.

If you use Codex, start `codex` in the project and type `/hooks`.
Review and trust both **AI Factory Codex capture**
hooks (UserPromptSubmit and Stop) and review the dashboard Stop reminder.
Start a fresh session of each installed agent in the project. Send a
short, non-sensitive prompt and let the turn finish. When Codex is installed, both capture hooks must run
before setup can report PRESENT. Close the sessions and repeat the preview.
Expect **Actions** followed by **none**. Check for steps still waiting on you.

## Verify

Check the managed instructions, archive access, queues and worker.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" check --home "$FACTORY_HOME" --kit "$KIT"
```

CONFIGURED means set up, OPTIONAL can be skipped. Both checks exit 0 when
ready, 1 on a problem or 3 for WAITING, even with VERIFIED probes.

**The probe writes permanent records.** It can also send an older queued turn.
It leaves a queue receipt and Claude adds a line to the project status file.
Run it once for each project you want to test.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" check --home "$FACTORY_HOME" --kit "$KIT" --probe --project "$PROJECT"
```

Look for VERIFIED on each active provider. Search found the test turn in the
right project. A probe cannot prove Codex trust. See the
[probe results](../reference/managed-kit-connections/probe.md#send-a-synthetic-record).

Open the [dashboard](http://127.0.0.1:8732). Look for your project's card.
Until you publish, all six stages say Невідомо (unknown).
In a fresh agent session ask it to show the local instructions, the shared kit
path, the archive search route and the dashboard publishing command. Ask it to
search the project for `synthetic` to find the test turn. Follow the
[dashboard rules](../dashboard-status.md) to publish task progress.

## Several projects

For two checkouts, enter the second path and set these arguments before preview.

```sh
{
  read -rp "Second checkout: " SECOND
  set -- --home "$FACTORY_HOME" --kit "$KIT" --project "$PROJECT" --project "$SECOND"
}
```

To add one later, enter just its main checkout path. Setup remembers the
archive port and Docker context.

```sh
{
  read -rp "Main checkout: " PROJECT
  set -- --home "$FACTORY_HOME" --kit "$KIT" --project "$PROJECT"
}
```

To turn on capture for a listed project with archive access, enter its name or path.

```sh
{
  read -rp "Listed project: " LISTED
  set -- --home "$FACTORY_HOME" --kit "$KIT" --capture "$LISTED"
}
```

Repeat preview, apply and verification after each change. Naming a project
requests capture. For one listed without archive access, first follow the
[remove and reinstall steps](../managed-capture.md#adding-or-removing-a-project-the-kits-project-list).

## When setup stops

Read the reason. Fix it and repeat the same preview. Use the new id for apply.
Keep any added options in both commands, for example with `set -- "$@" --context "$ENGINE"`
after setting `ENGINE` to the chosen name.

| Row or reason | Next step |
| --- | --- |
| Python refused or missing | Install 3.13+ at a trusted path. Pass its absolute path with `--python`. |
| No Docker engine answers | Install or start Docker and preview again. |
| Several engines answer | Choose one local engine with `--context`. |
| Docker context not searched | Start that engine and preview again. If you know it holds no archive of yours, you can add `--new-archive`. |
| New archive port busy | Free the port or choose a free one with `--archive-port` (1024–65535). |
| EXTERNAL archive | To manage a local Compose archive with setup, [take over the archive](../reference/managed-kit-connections/import.md#take-over-an-archive-you-built-yourself). |
| Possible archive in another context | Inspect it first. To reuse it, connect it using the printed archive configuration step. Use `--new-archive` only to deliberately start a separate empty one on another engine. |
| Your own entry files | Back them up and move them aside or use the [reviewed migration](../reference/managed-kit-connections/migration.md#exact-legacy-instruction-migration-in-normal-update). |
| Your own capture hook | For EXTERNAL, keep your hook or remove it from the project to switch. For a conflict at home, remove the named hook from the reported settings file and preview again. |
| STOPPED on an archive created by setup | Review the start action and apply it to restart with the existing volumes. |

See the [setup table](../reference/managed-kit-connections/setup.md#what-is-present-what-is-missing-and-installing-it-setup)
for interrupted writes and other states.

## Update later

Use a clean clone of the newer approved release. Set `SOURCE` to that clone
and keep the same home and kit. Repeat preview, apply and checks. A kit
update leaves archive data in place. If you may need to undo several updates,
keep each approved clone and save a private copy of `~/.ai-factory-host/release`
before the next setup replaces it. Keep the host records and kit receipts too.

## Backup and undo

Use a private directory (0700) outside Git, the kit and the archive for DEST.
Use the complete directory printed by backup for SET. Use absolute paths.
Close agents and pause workers for the whole operation. Run one preview at a time.
Read it, then repeat that command with its own preview ID.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" backup --home "$FACTORY_HOME" --kit "$KIT" --to "$DEST"
python3 -B "$SOURCE/tools/bootstrap_host.py" backup --home "$FACTORY_HOME" --kit "$KIT" --to "$DEST" --apply --preview-id "$PREVIEW" --exclusive-window
```

The archive is off during the copy and starts again by itself. The set holds secrets and
every conversation in plain text. Keep it in private storage. See
[Back up the archive](../reference/managed-kit-connections/backup.md#back-up-the-archive) for what is in it and what to do after a failure.

Read [Before a restore](../reference/managed-kit-connections/restore.md#before-a-restore)
before removing anything. Preview restore even when the old archive still exists.

Everything recorded after the backup is lost, and access you revoked since then works again.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" restore --home "$FACTORY_HOME" --kit "$KIT" --from "$SET"
python3 -B "$SOURCE/tools/bootstrap_host.py" restore --home "$FACTORY_HOME" --kit "$KIT" --from "$SET" --apply --preview-id "$PREVIEW" --exclusive-window
```

If a restore stops, preview it again and apply it. The [same section](../reference/managed-kit-connections/restore.md#before-a-restore)
says what a restore needs, how to choose another engine and what was tried.

There is no single uninstall command. Close the agents and check the queues
before removing access. Keep the archive running through project removal.

1. [Remove the dashboard](../reference/managed-kit-connections/dashboard.md#the-dashboard-that-setup-creates).
   Use `context` and `run` from `~/.ai-factory-dashboard/dashboard-init.json`
   for NAME and RUN. Use the kit path for KIT.
   Removing the container and network keeps the saved feed.
2. [Remove each project](../managed-capture.md#adding-or-removing-a-project-the-kits-project-list).
   **This revokes managed grants and deletes their local credentials.** Review the
   plan below for each checkout. Repeat it with `--apply` to remove that project.
   Ignore the dashboard restart line after step 1. `work/`, `.gitignore` and
   `.scratch/` stay.

   ```sh
   python3 -I -B "$KIT/tools/kit.py" project remove --root "$KIT" --project "$PROJECT"
   ```

3. [Remove the shared worker](../managed-capture.md#the-capture-worker).
   Preview the removal below. Add `--apply` if the plan matches.

   ```sh
   python3 -I -B "$KIT/tools/kit.py" project worker --root "$KIT" --remove
   ```

   Queued turns stay on disk.
4. **Undo updates newest first.** Use `$SOURCE/tools/kit.py` from the new
   approved clone even when the installed kit is older. For each update,
   preview and roll back the current instruction id as shown below. Read
   the current id again after each rollback. Stop at the original installation
   before using the fresh install sequence. Full machine undo remains unproven.

   If rollback reports `CAPTURE_PACKAGE_CHANGED` or the export folder is
   missing, read `base_result.transaction` in the instruction receipt.
   Open `$KIT/.ai-factory-state/capture-updates/<transaction>.json` for that
   child id. If the id is missing, stop and reconcile the receipts.
   Keep all writers stopped. Move any newer export aside and put the original
   verified export for that update back at the exact `plan.package` path.
   Preview rollback for the same outer id again. The preview verifies the export.
   `plan.release_sha256` is the digest of the re-encoded manifest, not the checksum
   of the file on disk. Keep the export in place through execution. Restore the
   displaced folder afterwards.

   If rollback reports `DELEGATION_UNCERTAIN`, keep the pending markers.
   Compare the outer receipt and its recorded child ids with the receipts
   on disk and check the kit files and capture settings before proceeding.

   For this fresh install, keep the source, export and receipts. Keep agents
   and other writers closed. Read the transaction ids in undo order.

```sh
python3 -B - "$KIT" <<'PY'
import json, sys
from pathlib import Path
state = Path(sys.argv[1]) / ".ai-factory-state"
current = json.loads((state / "instruction-current.json").read_text())
print("Capture:", current["id"])
print("Instructions:", current["parent"])
print("Package:", json.loads((state / "installed.json").read_text())["latest"])
PY
```

If Instructions says `None`, Capture holds the instructions id. Use only
Capture and Package. Look up Capture and Instructions in `$KIT/.ai-factory-state/instruction-updates/`,
and Package in `$KIT/.ai-factory-state/receipts/`, each named `ID.json`.
Use these outer ids only. Each handles its own child transactions.
Preview **one id at a time**. The [capture plan](../managed-capture.md#first-registration-after-the-instructions-are-registered)
omits `~/.claude/settings.json` even though it restores that file.

```sh
{
  read -rp "Transaction id: " ID
  python3 -B "$SOURCE/tools/kit.py" rollback --root "$KIT" --transaction "$ID"
}
```

If PLANNED matches, paste its `plan_id` below. Wait for ROLLED_BACK before
previewing the next id. Stop on refusal. Listed capture projects, changed
settings or instructions, missing backups and out-of-order ids can block undo.

```sh
{
  read -rp "Plan id: " PLAN
  python3 -B "$SOURCE/tools/kit.py" rollback --root "$KIT" --transaction "$ID" --execute --exclusive-window --plan-id "$PLAN"
}
```

This restores the global hook settings and entry files and removes managed
package files. Review dangling links in `~/.agents/skills`, `~/.claude/skills`,
`~/.ai-factory-host` and the kit folder with its state by hand.

5. Stop the archive to keep its data. **Permanent deletion loses all conversations.**
   Setup cannot create another archive in this kit folder afterwards.
   There is no archive erase command. Only as a separate last step, use the
   [manual removal instructions](../reference/managed-kit-connections/archive.md#the-archive-that-setup-creates).

## Tried and untried

An agent followed an earlier draft with one project, added another later and
worked out the rollback order. A fixture test checks that order. The agent
used an empty home on macOS arm64, Docker in
a virtual machine and a stand-in for launchd. It tried stopping and restarting
the archive. It skipped agent sessions, Codex trust, volume copying, restore,
permanent deletion, Update later, two projects at once and `--capture` for a
listed project. Real launchd from setup, systemd, WSL2, native Linux and amd64
are still untried.
