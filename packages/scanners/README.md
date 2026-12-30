# Security scanner package 2.0.0

The scanner reads Git commit blobs and runs Semgrep CE and Trivy in Docker. See
[coverage and report details](runtime/factory-scan/README.md) and [provenance](PROVENANCE.md).
The package has a separate ledger and root. Installing the files leaves activation to the owner.

## Install, update, roll back

Run these from a checkout of the AI Factory repository. `KIT` is the root of the installed kit.

```sh
python3 -B tools/export_release.py --root "$PWD" --package scanners --destination "$EXPORT"
python3 -I -B tools/kit.py plan --root "$KIT-packages/scanners" --package "$EXPORT"
python3 -I -B tools/kit.py install --root "$KIT-packages/scanners" --package "$EXPORT" \
  --execute --exclusive-window --plan-id "$PLAN_ID"
```

Update with `update` in the same way, and roll back with `rollback --transaction`. A rollback of the first install
leaves no scanner. Install the package at `<kit>-packages/scanners`: from that place it finds the kit and refuses to
write into it. `SCANNER_HOME` lies outside both roots; install, update and rollback never touch it.

A kit from before this package had a `scanners` component. Install the package first, then update the kit without that
component. Until the kit update both copies can exist together; point project checks at the package path.

## Prepare the scanner

Run the launcher from the package installed by the kit. Use native Python 3.9 or newer on Apple Silicon macOS or Linux amd64/arm64 as a regular user.
Provide Git, a local Docker socket, Docker CLI and standalone Docker Compose. Use an absolute
private directory outside Git, the kit and its packages. An empty SCANNER_HOME selects
`~/.ai-factory/scanner`. The first install creates settings.json with mode 0600. Later installs
reuse the bytes, including an optional absolute docker path. Supply absolute paths on first use.

```sh
P="$KIT-packages/scanners"
factory-scan() { python3 -I -B "$P/factory-scan" "$@"; }
factory-scan install --socket "$SOCKET" --compose "$COMPOSE" --docker "$DOCKER"
factory-scan rules
factory-scan update-db --if-needed
factory-scan scan --project "$PROJECT" --commit HEAD
```

For an upgrade, export into a new folder, repeat the plan with `update` and apply that plan.
Keep the transaction identifier for recovery. An existing settings file lets you repeat
`factory-scan install` without arguments. The repository also offers `make scan KIT="$KIT"
PROJECT="$PROJECT"` and `make update-db KIT="$KIT"`. Use the launcher directly for scanner exit codes.

Install checks pinned images, builds the native binary offline inside the pinned builder,
downloads and verifies the selected rules for internal use, then prepares the vulnerability DB.
It can pull about 440 MB for Semgrep, 60 MB for Trivy and 300 MB for Go. Use `factory-scan update-db`
to force a download. When the upstream DB is over 24 hours old the updater may refuse it for
a short time. Repeat `factory-scan install` after the next publication.

After each package update treat every scan as BLOCKED until you run `factory-scan install`.
The launcher checks the actual source, target and executable hashes at each invocation.
A failed setup can reuse completed steps. In a project check use absolute paths for Python,
the launcher and the project. Ignore `.ai-factory/` in Git. Review the selected commit and the
omissions in the private report even on exit 0 (CLEAN). Findings return 1, runtime errors 2
and blocked checks 3. Semgrep covers selected JS, TS and Python sources. Trivy checks supported
locked dependencies. Other languages, unsupported locks and excluded paths leave gaps.

A busy host can silently miss a finding. One commit produced 1,243 against 1,244 on repeat runs.
Minified bundles can take a long time and may be only partly read. Document an approved exclusion
in `.ai-factory/scan-exclude.json` with the exact repository path and a reason. Review the excluded
paths and check the generated code separately. An example for a reviewed bundle is
`{"schema":1,"paths":{"dist/app.min.js":"Generated from reviewed src/app.js"}}` in that ignored file.

## Recovery and old data

Stop invocations and restore any previous check commands. Preview the most recent update
and use its rollback plan in an exclusive window.

```sh
python3 -I -B tools/kit.py rollback --root "$P" --transaction "$TX"
python3 -I -B tools/kit.py rollback --root "$P" --transaction "$TX" --execute --exclusive-window --plan-id "$ROLLBACK_PLAN_ID"
```

Rollback restores the immediate predecessor. The old scanner still needs its images, settings,
rules and a fresh pin. Keep these and the old cache through acceptance. The new scanner uses
`bin/`, `rules/`, `db/` and `runs/` in the private home. After retiring rollback, stop both
scanners, resolve outstanding containers and leases, inspect the backup and confirm the home.
Only the owner should run this optional interactive cleanup after reviewing all five entries.

```sh
( cd -P "${SCANNER_HOME:?set the verified absolute scanner home}" &&
  test "$PWD" != / && test -f ./settings.json && test -d ./bin &&
  rm -ri ./store ./db-pin.json ./resolved ./work ./update.lock )
```
