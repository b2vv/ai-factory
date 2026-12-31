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
- A kit update leaves both managed and external archive servers as they are. The whole `setup` command was run on a real Docker engine
  in a virtual machine on macOS (arm64), without any worker; native Linux, WSL2 and amd64 were not tried yet.
