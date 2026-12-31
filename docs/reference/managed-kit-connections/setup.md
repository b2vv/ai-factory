Read this when you need to preview setup and interpret the module table.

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
- The [dashboard](dashboard.md#the-dashboard-that-setup-creates) waits for the first project. With projects it can be MISSING,
  PARTIAL, STOPPED, OUTDATED or PRESENT. WAITING_OWNER names the missing Docker step. CONFLICT names an ownership or
  configuration problem. A configured dashboard of your own keeps its existing row and commands. `--no-dashboard`
  gives OFF for this run. A handoff row appears only when hooks still run the scripts of the
  [removed native handoff](handoff.md#the-removed-native-handoff); nothing runs until you remove them. An unreadable kit folder makes every row CONFLICT.
- A folder given with `--project` that is already listed under another spelling is the listed project. A new one that
  its own hooks already capture is EXTERNAL; when the project list or the folder cannot be used, its rows are CONFLICT.
- A project install that stopped after its first archive change (`project-enrolments.json` in the kit state) is PARTIAL.
  Naming its folder with `--project` repeats the same install; one that was not named is only shown.
- Codex capture is OFF, with the reason, when Codex was not found for the home (no `codex` command and nothing of Codex in
  `~/.codex`), when the kit does not manage the project's Claude capture, or when you did not name the project. PRESENT means that both
  hooks have run with their present command. Before that the row is WAITING_OWNER: open `/hooks` in Codex and trust the
  two hooks labelled "AI Factory Codex capture". Whether Codex trusts them now is not readable. When `CODEX_HOME` names
  another folder, the row says that Codex reads its hooks there.
- `capture worker` is the [one worker](../../managed-capture.md#the-capture-worker) that sends queued turns when no new turn comes. It is
  wanted when Codex is captured through the kit, or when `archive.json` records worker kind `none` and a captured project has no
  worker that gave a sign of life in the last three minutes. Otherwise it is OFF, or EXTERNAL when a worker you supervise
  yourself serves every queue; a `capture_worker.py` of this kit does, also for Codex. WAITING_OWNER: the supervisor holds the worker, but
  it gave no sign of life for three minutes, so its messages must be read; or systemd does not run (in WSL2 the row names the two lines for `/etc/wsl.conf`) or its user
  manager does not answer. CONFLICT: a file, unit or label of its name that the kit did not write, a symbolic link on the way to its files, or, on Linux, a `--home` that is
  not the login home of this user. OUTDATED: its Python is no longer the pinned one.
- Not checked, because it would start a process or needs a record that does not exist: whether the capture workers of
  projects you did not name, Codex hook trust, a project's managed block, and hooks inside projects that are neither listed nor given with `--project`.

For the action order and recovery steps, read [Apply the setup plan](apply.md).
