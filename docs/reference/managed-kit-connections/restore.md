# Archive restore and recovery

Read this when you need to restore a backup or recover an interrupted restore.

## Before a restore

Read all the steps below before running the apply command. Use [Back up the archive](backup.md) for the copy in step 1.

Use the source checkout for SOURCE, your home for FACTORY_HOME and the installed
kit for KIT. Use the complete directory printed by backup for SET. Use absolute paths.
Close agents and pause workers for the whole operation. Run one preview at a time.
Read it, then repeat that command with its own preview ID.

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
project added after the copy. On the same host, a backup of a stopped archive
completed. The archive stayed stopped and `clean_stop` was "not observed".

**NOT_TESTED**: another engine or image store,
volumes of several GB, native Linux, WSL2 and amd64.

1. Use a trusted set. Preview verifies its checksums before reporting conflicts.
   Copy the current archive first, even if damaged. Backup also works while it
   is stopped if the files, volumes and images are present. If copying fails,
   keep the original data until you have a safe copy.
   Set DEST to a private directory (0700) outside Git, the kit and the archive.
   Preview `python3 -B "$SOURCE/tools/bootstrap_host.py" backup --home "$FACTORY_HOME" --kit "$KIT" --to "$DEST"`
   and review it before repeating it with `--apply --preview-id "$PREVIEW" --exclusive-window` using the backup preview ID.
   Check the copy and restart results separately.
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
   [project removal and installation](../../managed-capture.md#adding-or-removing-a-project-the-kits-project-list).
   Queued turns for missing grants become blocked.
   Use the hook with its configured project environment and `--retry-blocked`,
   then `--flush` (`claude-code-stop-hook.sh` or `codex-capture-hook.sh`).
