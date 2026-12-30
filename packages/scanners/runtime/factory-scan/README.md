# factory-scan

Use the [package launcher](../../README.md) for every command. It checks the build before execution.
Run `factory-scan install` to prepare settings, images, rules and databases. To check the private rule
selection alone run `factory-scan rules`. It needs Git for the first download.

    factory-scan scan --project DIR [--commit REV] [--timeout 1500s]
    factory-scan update-db [--if-needed] [--timeout 600s]

A scan reads commit blobs. It writes schema 2 results under `.ai-factory/scans/<id>/` or the private check directory. Check the coverage line and the private result.json for omissions.
Exit codes are 0 CLEAN, 1 FINDINGS, 2 ERROR and 3 BLOCKED. During a scan only the DB updater can use the network.

Semgrep reads source files, including .mjs and .cjs. Trivy reads yarn.lock, package-lock.json, go.mod,
Cargo.lock and requirements.txt when they contain required packages. The scanner checks each required name and version against the report. Trivy's DB must be at most
24 hours old. After a Trivy download error, check the last 4 KiB of service stderr in
`SCANNER_HOME/update-error.txt`.

## Dependency checks

OSV-Scanner checks the same package versions as Trivy against npm, Go, crates.io and PyPI.
Each required ecosystem must pass a known advisory check. A missing control or invalid engine
answer gives ERROR (2). A required database that cannot be refreshed gives BLOCKED (3).
A project with no supported lock files makes no database request and needs neither dependency image.

The host downloads each needed archive over HTTPS from
`https://osv-vulnerabilities.storage.googleapis.com/<ecosystem>/all.zip`.
Only the ecosystem appears in the request path. The four downloads total about 283 MB.
The host needs 1.5 GB free for each refresh. A successful check lasts 24 hours, provided
the source is at most seven days old. A failed download can recur on the next run.
`update-db` forces all five stores and prints the status, date and size for each.
`--if-needed` skips usable stores. A failure in one store leaves successful updates available.
Install also pulls the pinned OSV-Scanner image (about 100 MB).

Read `result.json` alongside the two engine reports.

- The total starts with Trivy's rows. “Only in OSV” counts groups with no matching ID or alias
  for that package version in that lock file. Groups marked entirely unmaintained appear in
  the report without increasing the total.
- `related` lists additional IDs and notes for overlapping groups. Notes can flag a Go advisory
  absent from the answer for this version or the last known affected version. They do not reduce the count.
- `malicious` lists distinct package versions with a MAL identifier, including overlaps.
  The line reports that count separately. `osv.json` keeps the full answer.
- `osv` records each archive's source date and check time. OSV-Scanner can silently skip an
  unreadable advisory. The controls check each ecosystem as a whole.

To go back, restore 2.0.0 and run its `factory-scan install`. That version ignores
`SCANNER_HOME/osv`. You can remove it while the scanner is idle.
