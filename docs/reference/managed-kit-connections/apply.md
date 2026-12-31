Read this when you need to apply the setup plan, resume a run or interpret exit codes.

## Apply a setup preview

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

What `--apply` does:

- It detects, runs the first listed action that is still needed and detects again, until nothing is left. It keeps no
  state of its own, so after a stop anywhere a new preview and `--apply` of the same command continue. A step the preview
  did not list, or a module that is still not good after its action, stops the run with the reason. A second run changes
  nothing. The Codex step ends with an owner step (the review in Codex) and does not stop the run.
- Order: roll back an interrupted capture registration; continue an unfinished phase 1 run with its own inputs; restore
  an interrupted project write; the phase 1 steps that are due (kit, Python pin, entry files, skills, routing); create,
  finish or start [the archive](archive.md#the-archive-that-setup-creates) and connect the kit to it; install the new projects; register the global Claude Code capture hook; turn capture on for each named project; then
  [Codex capture](../../managed-capture.md#codex-capture) for each of them, when this home uses Codex; last, the capture worker, when anything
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
