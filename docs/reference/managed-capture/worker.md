Read this to install the shared worker or diagnose SILENT and WAITING_OWNER. Check the [worker requirements and removal rules](../../managed-capture.md#the-capture-worker) before changing the service.

# Shared worker installation and diagnostics

`kit.py project worker --root <kit> --install [--home <home>]` prints a plan; add `--apply` to write. It installs one supervised
process, [capture_worker.py](../../../runtime/storage/deploy/capture-bridge/capture_worker.py), that every 30 seconds sends at most one queued turn per
project and provider: the Codex queues, and the Claude Code queues when `archive.json` records worker kind `none`. The LaunchAgents
per project (worker kind `launchd`) stay as they are and serve Claude Code.

- It is `~/.config/systemd/user/ai-factory-capture.service` on Linux and `~/Library/LaunchAgents/local.ai-factory.capture-worker.plist` on
  macOS, recorded in `<kit>/.ai-factory-state/workers.json` (0600, no secret). Its messages are in
  `journalctl --user -u ai-factory-capture`, or in `<kit>/.ai-factory-state/capture-worker.log` (which the kit does not rotate): no text and no secret.
  An attempt is a line each time; a blocked queue or a row that cannot be sent only when that changes.
- If the worker skips a row or refuses an installation path, check the [mapping and file rules](../../managed-capture.md#the-capture-worker). Repeat the same command after a stop or refusal.
- Sign of life: the worker touches the empty file `<kit>/.ai-factory-state/capture.worker` (0600) at the start of each cycle and before each
  row. When the supervisor holds the worker but this file is older than three minutes, and the installation too, `project list` says SILENT and `setup`
  WAITING_OWNER: it may end at every start, so nothing is started again and again. Read its messages, correct the cause, then repeat `--install --apply`.
  Right after a login or a sleep of the computer this can show for a moment. A fresh sign says that it runs, not that every queue is sent.
- NOT_TESTED: a real systemd (the unit's quoting, `Type=exec`, the answers of `systemctl --user`, lingering), a real launchd with this
  label, and WSL2. The tests use recording fakes for both.
