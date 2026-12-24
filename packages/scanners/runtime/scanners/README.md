# Factory security scanner

C4c scans a clean Git HEAD with Semgrep CE and Trivy on the explicitly pinned kiri Unix socket.
The package includes two original direct-`eval` rules and the scanner code. External rule selection,
the real kiri run and project activation require separate review. [Historical acceptance](runtime-acceptance.json)
and [Semgrep fixture evidence](ce-runtime-evidence.json) cover earlier scoped synthetic runs.

## Run a check

Use Python 3.9+, Git with `cat-file --batch-command`, Docker and the reviewed local Compose executable.
Run as a nonroot user. Use canonical absolute paths, including the resolved temp directory path on macOS.
Set `SCANNER_HOME` to a private directory outside any Git checkout, the kit and its package folder, or use the default
`~/.ai-factory/scanner`. The owner prepares that directory with mode 0700 and a private `settings.json`.

```json
{
  "socket": "/path/to/kiri.sock",
  "compose": "/path/to/docker-compose",
  "compose_sha256": "<64 lowercase hexadecimal characters>"
}
```

With `SCANNER_HOME` set to the chosen directory, initialize the dedicated store once with `python3 -I -B update_db.py init-store --store "$SCANNER_HOME/store" --execute`.
Image setup uses the digest pins independently of the scan. The current Docker context and account credentials are
excluded from runtime orchestration. Pull the Semgrep, Trivy and helper images by their recorded digests before
use. On the owner-configured kiri context, pull the crane ARM64 child separately before a DB refresh:

```sh
docker --context kiri pull --platform linux/arm64 gcr.io/go-containerregistry/crane@sha256:8ded7b0344751259e3b43b7bdf2b655ba1d2d270cf25b1a0ee8f6f466d13e340
```

Crane's provenance and license review are owner-pending. The scanner starts only pre-pulled images.

```sh
python3 -I -B security_scan.py scan --project /path/to/project
python3 -I -B security_scan.py update-db
python3 -I -B security_scan.py rules-fetch
python3 -I -B security_scan.py rules-fetch --verify
```

A project locally ignores `/.ai-factory/`. With C4b, the runner supplies the active check's private
`.ai-factory/runs/<run-id>/checks/<check-name>/` directory. Standalone uses `.ai-factory/scans/<run-id>/`.
The check supports JS/TS/Python sources and Yarn pairs with nonempty direct devDependencies.
The wrapper inventories supported HEAD entries, rejects dirty or hidden-index state and Git submodules, and
generates the attestation from raw Git blobs. It stages up to 10,000 files, 10 MiB per file and 100 MiB total.
For owner-confirmed exclusions, use the ignored and untracked `.ai-factory/scan-exclude.json`:

```json
{"schema": 1, "paths": {"path/to/refused.py": "Owner-approved reason"}}
```

Output directories are mode 0700 and report/result files mode 0600. Reports may contain source excerpts.
The scanner keeps report content out of process logs and publishes `result.json` after copies and output-boundary
checks. Before publishing CLEAN or FINDINGS it also rechecks the pinned checkout and exclusions after local cleanup.
Publication uses an atomic rename that fails if the destination exists when the host and filesystem support it.
The fallback links the result into place and removes the temporary name. Consumers must require a regular,
single-link `result.json` because an interrupted fallback can leave two names for the same file.
The result records the commit, map digests, DB source and snapshot, and exclusions and refusals. CLEAN=0,
FINDINGS=1, ERROR=2 and BLOCKED=3. A report above 10 MiB blocks, and malformed JSON errors. A clean or findings
result requires the helper's verified classification and confirmed container cleanup. The C4b check budget defaults
to 1,800 s. A scan that first refreshes a stale DB can take up to about 2,200 s. Run the security check under C4b
with `--timeout 2400` or refresh the DB with `update-db` before the check.
The shell has a 1500 s operation deadline, a 15 s cleanup budget and exact container intents.
Retain uncertain work and reconcile the exact names in `container-intents`. After confirming cleanup,
move the resolved run within the private store out of `work/` before retry.
For an interrupted DB update, hold the exclusive update lock during recovery. Match the token and exact
container intent in `store/.update-lease/owner.json` to the retained run, using its recorded Docker label and
CID when available. Confirm removal or absence of that exact container on the configured daemon. Record
the owner and cleanup evidence before moving the verified lease directory and resolved run to private recovery
storage within the scanner home. Keep the cache and pin in place. If ownership or removal cannot be established,
retain the lease for operator reconciliation. Never release it based on age or by moving the run alone.

## Private inputs and directory guard

The wrapper derives fixed input roots from the private run and verified home. A shared pre-write guard opens
destinations by directory handle, rejects linked or checkout-backed paths and exclusively creates the next leaf.
`scan.sh` calls it before creating its run, and the helper mounts one read-only projection and the reviewed
external rule root. The helper rehashes the exact projection and rule files before and after engine execution.
Semgrep, Trivy scan and preparation/finalization helpers use network none. The updater uses a bridge and receives
only its private cache as a writable bind. The host runs the reviewed Compose executable and read-only engine
inspection against the configured socket.

The reviewed manifest's `rules.files` keeps `baseline.yaml` and selects external YAML under
`semgrep-rules/`, with that prefix removed for lookup in `SCANNER_HOME/rules/<full-commit>/` and kept in
staging. The rules limit stays 2,000 files. The shipped manifest selects the reviewed external rules. A scan
returns BLOCKED until `rules-fetch --verify` seals that selection in the private store. External bytes and
notices remain outside the public repository and release.

After resolving the upstream URL and full commit, record them under `rules_acquisition` as `url` and `revision`.
The command displays the pair and requires the same pair under `owner_confirmed` before fetching.
The first local acquisition checks out the approved commit detached for review. A full clone fetches the
approved commit separately only if it is missing locally. Review the JS/TS/Python YAML and
applicable terms and notices, bind the revision, upstream, terms, path hashes and separate `notices` hashes in the
manifest, and reference that selection digest from security provenance. With this reviewed manifest,
`rules-fetch --verify` checks the same pinned revision from a fresh acquisition, verifies the mapped bytes,
seals the mapped files (0444) and discards the clone. Existing valid selections are reused. Notices stay out of
Semgrep configs.

## DB freshness and limits

### Amendment 2026-12-15

Live kiri A1 found matching DB bytes in separate pushes with different `org.opencontainers.image.created`
annotations. The two tag-2 registries now agree on the config digest and the one DB layer's digest, size,
media type and optional title. Both responses must be single OCI image manifests. OCI indexes, Docker
manifest lists and other manifest types are refused. Other manifest annotations are ignored.

Crane reads each manifest through the configured kiri socket in a separate hardened bridge container
with bounded byte capture and no host mounts. The host checks the exact container identity and command
before start and verifies its terminal state and removal. An uncertain reader retains the lease and work
for reconciliation. Once both reads are confirmed, the host hashes the exact ghcr manifest bytes and
hands that immutable ghcr reference to the existing Trivy downloader. A fresh pin skips the download
when both recorded content digests match. The pin also records the manifest digest used to download.
Legacy pins refresh before scan use. Identical compromised bytes at both registries evade agreement checks.

### Original policy before the amendment

Refresh takes an exclusive lock and requires anonymous HTTPS resolution of tag `2` at
`mirror.gcr.io/aquasec/trivy-db` and `ghcr.io/aquasecurity/trivy-db` to yield the same digest.
Resolution requires HTTP 200 and a supported OCI or Docker image manifest with a matching byte digest.
Bearer authentication is restricted to the reviewed HTTPS token endpoints, service audiences and repository
pull scope. OCI indexes and Docker manifest lists are refused pending review of child selection.
The helper downloads by digest, validates the exact cache closure and independently seals a candidate.
The wrapper compares the candidate's actual `db/trivy.db` size and UpdatedAt with the previous accepted snapshot,
including expired predecessors. A size drop greater than one third or a non-advancing UpdatedAt refuses the
candidate. When both registries agree with the validated fresh pin's source digest, the update skips the
download and keeps the original timestamp. An atomic pin update
follows the owner-bound terminal result and confirmed cleanup. Failed refresh leaves the previous pin intact.
After a verified nonzero downloader exit and confirmed removal, the helper records the CID, owner and exit
code in the terminal receipt and releases the lease for retry. Uncertain removal retains the lease.
Scan refreshes on demand when the accepted DB is absent or older than 24 hours. UpdatedAt in the future blocks.
RFC 3339 fractions are compared through nanoseconds, and snapshot hashes bind the original metadata bytes.
NextUpdate is excluded from freshness policy. Identical compromised bytes at both registries evade agreement checks.

The scanner's scope is bounded by selected rules, supported formats and the accepted DB. Git probes cannot
observe changes reverted between observations. Directory handles and hashes do not contain a hostile same-user
process. Pattern checks cannot detect unknown embedded secrets, and Trivy's direct dependency coverage check
cannot establish complete transitive detection. The reserve is 10 GiB and per-artifact soft bounds remain 2 GiB.
Semgrep's command allows selected source files up to the projection limit of 10 MiB.

## Offline verification

```sh
python3 -B -m unittest discover -s tests/scanners -v
```

Fixtures use temporary homes, local Git repositories and synthetic registry, container and report data. They
exercise the host contracts without engine parsing, live registry reachability, Docker isolation on kiri, or
product rollout. Scoped output from the real engines and installation evidence are separate acceptance steps.
Before a first live update, inspect the created helper on the target daemon. Confirm the bootstrap's literal
inspect values, including CapAdd, LogConfig and scratch options, before exercising the lease.
