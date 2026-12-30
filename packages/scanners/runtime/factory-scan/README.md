# factory-scan

Trial, not installed. This Go module uses the existing private scanner settings and sealed rules.
Preload the pinned images for the Docker host. Use a private SCANNER_HOME outside Git and ignore
`.ai-factory/` in the project.

    factory-scan scan --project DIR [--commit REV] [--timeout 1500s]
    factory-scan update-db [--timeout 600s]

A scan reads commit blobs. Check the coverage line and the private result.json for omissions.
Exit codes are 0 CLEAN, 1 FINDINGS, 2 ERROR and 3 BLOCKED. Only the DB updater has network access.
