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
[interpreter check](../managed-kit-connections.md#interpreter-approval) accepts it.
Use a path owned by you or root, including its parent folders, with no group or
public write access and no access control lists.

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

Run each block in the same terminal. A new shell needs the folder settings again.

Ask for the trusted Git URL and approved commit. Start Bash with `bash`. Enter the URL,
then the commit, each on its own line. Keep the source clone clean.

```sh
FACTORY_HOME="$HOME"
SOURCE="$FACTORY_HOME/factory-source"
KIT="$FACTORY_HOME/ai-factory-kit"
read -rp "Source URL: " SOURCE_URL
read -rp "Approved commit: " REVISION
git clone "$SOURCE_URL" "$SOURCE"
```

Check out that revision and compare the printed commit with the approved one.

```sh
git -C "$SOURCE" checkout --detach "$REVISION"
git -C "$SOURCE" rev-parse HEAD
```

Clone your project with Git using your own access. Choose its main Git checkout with a commit. Enter its absolute folder
path. Use a separate, new folder for the kit. Keep these variables in this shell.

```sh
read -rp "Main checkout: " PROJECT
git -C "$PROJECT" rev-parse --show-toplevel HEAD
set -- --home "$FACTORY_HOME" --kit "$KIT" --project "$PROJECT"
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

Close **all Claude Code and Codex sessions** in this home, including the one
helping you. Keep other writers out until setup ends. In your separate terminal,
run the next block and paste just the preview id when it waits for input.

```sh
read -rp "Preview id: " PREVIEW
python3 -B "$SOURCE/tools/bootstrap_host.py" setup "$@" --apply --exclusive-window --preview-id "$PREVIEW"
```

Exit 0 means done or nothing to do. Exit 1 means refused or stopped. Exit 3
means part of the work still waits. Read the last lines, even when the command
created files.

If you use Codex, open `/hooks`. Review and trust both **AI Factory Codex capture**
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

**The probe writes permanent records.** It can also send an older queued turn.
It leaves a queue receipt and Claude adds a line to the project status file.
Run it once for each project you want to test.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" check --home "$FACTORY_HOME" --kit "$KIT" --probe --project "$PROJECT"
```

Look for VERIFIED on each active provider. Search found the test turn in the
right project. A probe cannot prove Codex trust. See the
[probe results](../managed-kit-connections.md#send-a-synthetic-record).

Open the [dashboard](http://127.0.0.1:8732). Look for your project's card.
In a fresh agent session ask it to show the local instructions, the shared kit
path, the archive search route and the dashboard publishing command. Ask it to
find the test turn using project search. Follow the
[dashboard rules](../dashboard-status.md) to publish task progress.

## Several projects

For two checkouts, enter the second path and set these arguments before preview.

```sh
read -rp "Second checkout: " SECOND
set -- --home "$FACTORY_HOME" --kit "$KIT" --project "$PROJECT" --project "$SECOND"
```

To add one later, enter just its main checkout path.

```sh
read -rp "Main checkout: " PROJECT
set -- --home "$FACTORY_HOME" --kit "$KIT" --project "$PROJECT"
```

To turn on capture for a listed project with archive access, enter its name or path.

```sh
read -rp "Listed project: " LISTED
set -- --home "$FACTORY_HOME" --kit "$KIT" --capture "$LISTED"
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
| New archive port busy | Free the port or choose a free one with `--archive-port` (1024–65535). |
| Possible archive in another context | Inspect it first. To reuse it, connect it using the printed archive configuration step. Use `--new-archive` only to deliberately start a separate empty one on another engine. |
| Your own entry files | Back them up and move them aside or use the [reviewed migration](../managed-kit-connections.md#exact-legacy-instruction-migration-in-normal-update). |
| Your own capture hook | For EXTERNAL, keep your hook or remove it from the project to switch. For a conflict at home, remove the named hook from the reported settings file and preview again. |
| STOPPED on an archive created by setup | Review the start action and apply it to restart with the existing volumes. |

See the [setup table](../managed-kit-connections.md#what-is-present-what-is-missing-and-installing-it-setup)
for interrupted writes and other states.

## Update later

Use a clean clone of the newer approved release. Set `SOURCE` to that clone
and keep the same home and kit. Repeat preview, apply and checks. A kit
update leaves archive data in place. Keep the old clone and
`~/.ai-factory-host` for rollback before another setup replaces the export.

## Backup and undo

Setup makes **no archive backup**. Stop the three containers and copy the
[six volumes, private archive folder and three images](../managed-kit-connections.md#the-archive-that-setup-creates).
Keep the [dashboard record and feed](../managed-kit-connections.md#the-dashboard-that-setup-creates) too.

There is no single uninstall command. Close the agents and check the queues
before removing access. Keep the archive running through project removal.

1. [Remove the dashboard](../managed-kit-connections.md#the-dashboard-that-setup-creates).
   Removing the container and network keeps the saved feed.
2. [Remove each project](../managed-capture.md#adding-or-removing-a-project-the-kits-project-list).
   **This revokes managed grants and deletes their local credentials.** Review the
   plan below for each checkout. Repeat it with `--apply` to remove that project.

   ```sh
   python3 -I -B "$KIT/tools/kit.py" project remove --root "$KIT" --project "$PROJECT"
   ```

3. [Remove the shared worker](../managed-capture.md#the-capture-worker).
   Preview the removal below. Add `--apply` if the plan matches.

   ```sh
   python3 -I -B "$KIT/tools/kit.py" project worker --root "$KIT" --remove
   ```

   Queued turns stay on disk. Undo the [global capture registration](../managed-capture.md#first-registration-after-the-instructions-are-registered)
   while its receipt and export are available. Use [package rollback](ai-assisted-onboarding.md#7-update-backups-rollback-and-uninstall-boundaries)
   for managed files. Review remaining links, entry files and host records by hand.
4. Stop the archive to keep its data. **Permanent deletion loses all conversations.**
   There is no archive erase command. Only as a separate last step, use the
   [manual removal instructions](../managed-kit-connections.md#the-archive-that-setup-creates).

## Tried and untried

The rehearsal used an empty home on macOS arm64, Docker in a virtual machine
and a stand-in for launchd. Still untried are the real launchd worker from
setup, systemd, WSL2, native Linux, amd64 and trusting hooks in Codex.
