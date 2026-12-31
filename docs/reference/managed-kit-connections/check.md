# Installed home checks

Read this when you need to run check and interpret the results without sending turns.

## Check an installed home (`check`)

Run this from the clone or package you want to compare with the installed kit.

```sh
python3 -B tools/bootstrap_host.py check --home /absolute/home --kit /absolute/kit
```

Use `--json` for structured output. Use `--context NAME` to select an engine.
With another `--home`, launchctl and systemd still report the login user's services.

The default check reads the setup table and plans repairs for managed project blocks.
It writes no files and sends no turns. It reads archive health and checks grants.
For up to ten search projects it checks each pair in both directions.
For larger lists it checks each project against the next one, wrapping at the end.
Each cross-project search grant should get HTTP 403. HTTP 200 means another
project has access. Other replies leave the check open.

Running the check from a newer clone can show OUTDATED because the installed files differ.
The text starts with the counts, then shows problems and waiting steps with their next actions.
It groups matching project results. JSON keeps each row. If the archive is unreachable, comparisons
that need it wait. A damaged project settings file affects that project alone.

CONFIGURED means the settings passed. EXTERNAL means the service
works outside the kit and the kit has not checked its hooks. OFF means disabled.
For search, OFF can also mean that setup manages no search grants and the
check did not examine other routes.
Agents awaiting owner action and a dashboard without a record or configuration
are optional. A warning about a leftover dashboard still matters before installation.

Queue counts cover the recorded archive endpoint for every enabled capture route, including
manually enrolled projects. Other queues appear as one count. A queue that fails the hook’s
ownership, permissions or link checks is a problem. An item blocked from delivery
needs attention. So does a pending item older than ten minutes without a recent
worker signal, or an hour with one. After sleep a signal may be stale.
Check again in a minute. A manual Codex worker leaves no signal.
A busy queue needs another look. The next hook or worker can recover a crash journal.

For `--probe`, read [Send a synthetic record](probe.md) before sending a turn.
