Read this when you need to start, repair or remove the local dashboard.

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

See [setup states](setup.md) for conflicts and [apply steps](apply.md) for recovery.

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
