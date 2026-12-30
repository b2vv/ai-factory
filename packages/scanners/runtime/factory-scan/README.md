# factory-scan

Use the [package launcher](../../README.md) for every command. It checks the build before execution.
Run `factory-scan install` to prepare settings, images, rules and DB. To check the private rule
selection alone run `factory-scan rules`. It needs Git for the first download.

    factory-scan scan --project DIR [--commit REV] [--timeout 1500s]
    factory-scan update-db [--if-needed] [--timeout 600s]

A scan reads commit blobs. It writes schema 2 results under `.ai-factory/scans/<id>/` or the private check directory. Check the coverage line and the private result.json for omissions.
Exit codes are 0 CLEAN, 1 FINDINGS, 2 ERROR and 3 BLOCKED. During a scan only the DB updater can use the network.

Semgrep reads source files, including .mjs and .cjs. Trivy reads yarn.lock, package-lock.json, go.mod,
Cargo.lock and requirements.txt when they contain required packages. The scanner checks each required name and version against the report. The DB must be at most
24 hours old. If a download fails, check the last 4 KiB of service stderr in
`SCANNER_HOME/update-error.txt`. The updater prints the accepted DB timestamp and size on success. A usable DB skips download with `--if-needed`.
