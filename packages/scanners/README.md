# Security scanner package 2.1.0

The scanner reads a Git commit and runs Semgrep CE on JavaScript, TypeScript and Python and both Trivy and OSV-Scanner on locked dependencies.
It writes a private report with findings and coverage gaps. See [coverage](runtime/factory-scan/README.md) and [provenance](PROVENANCE.md).

## Start here

First [install the scanner package](#install-or-upgrade-the-package).

Use a regular account on Apple Silicon macOS or Linux amd64/arm64 with native Python 3.9+, Git,
Docker and standalone Docker Compose. From the installed scanner package run

```sh
P="$PWD"
factory-scan() { python3 -I -B "$P/factory-scan" "$@"; }
factory-scan install
```

On first use this prints the full command to repeat. Check the local Docker socket and the
Compose executable in that command. Add `--docker` with the absolute Docker executable path
if Docker is outside PATH. The scanner saves these paths in a private `settings.json` and
reuses it on later installs. To change a path, move that file aside first.

`SCANNER_HOME` defaults to `~/.ai-factory/scanner`. Choose a private directory outside Git,
the kit and its packages. An empty value selects the default.

Install checks pinned images, builds the native binary offline inside the pinned builder,
downloads and verifies the selected rules for internal use, then prepares the vulnerability DB.
Docker can pull about 440 MB for Semgrep, 60 MB for Trivy, 100 MB for OSV-Scanner and 300 MB for Go.
Trivy downloads its database from `ghcr.io/aquasecurity/trivy-db:2`. The host downloads the OSV archives it needs
during installation and scans. The four archives total about 283 MB and come from
`https://osv-vulnerabilities.storage.googleapis.com/<ecosystem>/all.zip`.
The host respects `HTTPS_PROXY`. The OSV request reveals the ecosystem and the client's network
address. Package names, versions, project paths and source files stay local.

Install checks five stores, including Trivy’s database and four OSV archives. If one archive is unavailable
on first install, the command exits with 3 and keeps the completed steps. Repeat `factory-scan install`
when the archive is available.

Semgrep checks source files first. A scan with lock files needs Trivy’s database and the OSV archives
for those files. Each matcher with a local image refreshes its stale or missing stores once.
With daily scans, expect a full download of each used archive about once a day.
A source-only scan needs just Semgrep. If a required database remains unusable, the scan reports BLOCKED (3). The other engines still run. Each failure
appears below the summary and in `result.json` under `engines`. A missing prerequisite returns 3,
a crash or invalid answer returns 2, and 3 takes precedence. Counts cover successful checks only.
Run `factory-scan update-db` to refresh all five stores. Each matcher needs its image for a download.
Use `--if-needed` to reuse current databases. When both matchers succeed, the vulnerability total
adds “only in OSV” to Trivy’s rows. If only OSV-Scanner succeeds, the summary labels the count “from OSV”.

If an archive shrinks by more than a third or its pointer is damaged, check the source before
deleting the named JSON file to accept the next download as a new baseline.
See [report fields and cache recovery](runtime/factory-scan/README.md).

Run `factory-scan install` after any package change. Until then, changed source files block scans.
In a project check use absolute paths for Python,
the launcher and the project. Ignore `.ai-factory/` in Git. Review the selected commit and the
omissions in the private report even on exit 0 (CLEAN). Findings return 1, runtime errors 2
and blocked checks 3. Other languages, unsupported locks and excluded paths leave gaps.

A busy host can silently miss a finding. One commit produced 1,243 against 1,244 on repeat runs.
Minified bundles can take a long time and may be only partly read. Document an approved exclusion
in `.ai-factory/scan-exclude.json` with the exact repository path and a reason. Review the excluded
paths and check the generated code separately. An example for a reviewed bundle is
`{"schema":1,"paths":{"dist/app.min.js":"Generated from reviewed src/app.js"}}` in that ignored file.

Run `factory-scan scan --project /absolute/path/to/project --commit HEAD` to check a commit.
From the checkout you can also use `make scanner-install`, `make scan PROJECT=/absolute/path/to/project`
and `make update-db` after setting `KIT` in `.env`. Use the launcher directly for scanner exit codes.

## Install or upgrade the package

From the Factory checkout set `KIT` to the installed kit root and `EXPORT` to a fresh export path.
For an upgrade replace `kit.py install` with `kit.py update`. Read the plan and set
`PLAN_ID` to its identifier before applying it. Keep the resulting transaction ID for rollback.

```sh
P="$KIT-packages/scanners"
python3 -B tools/export_release.py --root "$PWD" --package scanners --destination "$EXPORT"
python3 -I -B tools/kit.py plan --root "$P" --package "$EXPORT"
python3 -I -B tools/kit.py install --root "$P" --package "$EXPORT" \
  --execute --exclusive-window --plan-id "$PLAN_ID"
```

Run the launcher from the installed package as shown above. For a kit with the old scanners
component, install the package first, redirect project checks, then update the kit without that component.

## Recovery and old data

Stop invocations and restore any previous check commands. Preview the most recent update. Set `TX` to its transaction ID
and `ROLLBACK_PLAN_ID` to the ID from the preview. Apply it in an exclusive window.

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
  { test ! -d ./store || chmod -R u+w ./store; } &&
  rm -ri ./store ./db-pin.json ./resolved ./work ./update.lock )
```


To return from 2.1.0 to 2.0.0, restore that package and run its `factory-scan install` to replace the binary.
Both versions use the same settings. Version 2.0.0 ignores `SCANNER_HOME/osv`. You may delete that
folder once all scans and updates have stopped.
