# Local archive lifecycle

Read this when you need to create, finish, start or remove the local archive.

## The archive that `setup` creates

For setup, review the [preview](setup.md) from the clone, close all Claude Code and Codex sessions in this home, then repeat the command with `--apply --exclusive-window --preview-id ID` using that preview’s ID.

See [setup states](setup.md) for conflicts and [apply steps](apply.md) for recovery.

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
- Use `update-archive` separately to change the managed server. A kit update leaves external servers alone. The whole `setup` command was run on a real Docker engine
  in a virtual machine on macOS (arm64), without any worker; native Linux, WSL2 and amd64 were not tried yet.


## Update the archive server

Run this from the source checkout for an archive that setup created or restore rebuilt.
Set SOURCE to that checkout, FACTORY_HOME to your home, KIT to the installed kit and SET
to the full [backup directory](backup.md). Use absolute paths. The archive must already
have held a project. Use a set from this run and release with an observed clean stop
in the last 24 hours. Keep both databases running.

Close agents and pause workers. Connect no projects until the command finishes.
A new project can prevent the old server from starting. The server goes offline briefly.
Each project queue refuses new turns at 1,000 items or 32 MiB.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" update-archive --home "$FACTORY_HOME" --kit "$KIT" --backup "$SET"
python3 -B "$SOURCE/tools/bootstrap_host.py" update-archive --home "$FACTORY_HOME" --kit "$KIT" --backup "$SET" --apply --preview-id "$PREVIEW" --exclusive-window
```

The command works only between releases whose update and return were tried, today from
storage 0.12.0 to 0.13.0. For another pair it says that the pair is not approved.

The last run prints one result:

- `UPDATED`: the archive runs the new server.
- `NOOP`: it already ran this release.
- `BLOCKED` with "The old server is back": the update failed and the archive works as before.
- `BLOCKED` with the state HEALTHY and another reason: the archive works. Preview again to see which server runs.
- `BLOCKED` with the state UPDATING: the archive needs the return below. `RETURNED` ends it.

Read the preview and set PREVIEW to its ID before the second command. Skip that command
for NOOP. Only the server changes. If the switch fails, the command tries to bring the old
server back. If the record says UPDATING, keep agents and workers paused. Do not run
`compose down`. The return needs both original database containers. If one has stopped,
run the `docker --context NAME start CONTAINER` command in the error message. Preview the return.
Use its new ID even if the earlier preview approved the update.

```sh
python3 -B "$SOURCE/tools/bootstrap_host.py" update-archive --home "$FACTORY_HOME" --kit "$KIT"
python3 -B "$SOURCE/tools/bootstrap_host.py" update-archive --home "$FACTORY_HOME" --kit "$KIT" --apply --preview-id "$PREVIEW" --exclusive-window
```

If the return keeps failing, preserve the archive folder and volumes before you
[restore the set](restore.md) to an empty target. Restore also gives you the old
release after a successful update. It loses turns saved after the backup.
