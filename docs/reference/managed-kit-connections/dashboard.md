# Local dashboard maintenance

Read this when you need to start, repair or remove the local dashboard.

## The dashboard that `setup` creates

Check the dashboard action in the [setup preview](setup.md) from your checkout. Close every Claude Code and Codex session in this home, including the one running setup. Repeat setup with `--apply --exclusive-window --preview-id ID` using the reviewed ID.

See [setup states](setup.md) for conflicts and [apply steps](apply.md) for recovery.

When the first card is ready, open [the local dashboard](http://127.0.0.1:8732). The dashboard uses its recorded Docker
engine. On creation it uses the archive's engine if recorded, otherwise the local engine you select with `--context NAME`.
The first build needs buildx and network access for missing dependencies. Docker builds the server and the host publisher.
A dashboard can run without an archive. If Docker needs your attention, other steps can finish and setup exits 3.
Use `--no-dashboard` to skip the dashboard step.
Projects added during `setup --no-dashboard` stay off an existing dashboard.
When setup first configures the dashboard, it adds a card for each eligible listed project.
Later, setup adds cards for new projects it installs. For a direct install with `kit.py project install`,
omit `--dashboard-id` and the project stays off the configured dashboard, even if the list was empty.
To add a card, choose a unique ID, run
`kit.py project install --root KIT --project PATH --dashboard-id ID --apply` and apply setup again.
Use `kit.py project install --root KIT --project PATH --no-dashboard --apply` to turn a card off.
Creating the dashboard anew restores previously disabled cards.

Check the notes for skipped roots and the 32-card limit. After a list or release change, preview and apply setup again. Removing the last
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
