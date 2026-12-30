# factory-scan

Trial, not installed. This Go module uses the existing private scanner settings and sealed rules.
Preload the pinned images for the Docker host. Use a private SCANNER_HOME outside Git and ignore
`.ai-factory/` in the project.

    factory-scan scan --project DIR [--commit REV] [--timeout 1500s]
    factory-scan update-db [--timeout 600s]

A scan reads commit blobs. Check the coverage line and the private result.json for omissions.
Exit codes are 0 CLEAN, 1 FINDINGS, 2 ERROR and 3 BLOCKED. Only the DB updater has network access.

Semgrep reads source files, including .mjs and .cjs. Trivy reads yarn.lock, package-lock.json, go.mod,
Cargo.lock and requirements.txt when they contain required packages. The scanner checks each required name and version against the report. The DB must be at most
24 hours old. If a download fails, check the last 4 KiB of service stderr in
`SCANNER_HOME/update-error.txt`. The updater prints the accepted DB timestamp and size on success.
