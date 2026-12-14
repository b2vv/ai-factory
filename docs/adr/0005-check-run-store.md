---
Status: Proposed
Date: 2026-12-14
---

# Check runs live in a local per-project store with a single in-flight barrier

The kit check runner (`tools/check_run.py`) reads a project's declared check commands from a gitignored
`.ai-factory/checks.json` and keeps its runs in `.ai-factory/runs/<UTC>-<random>/` in the same project. One lock file
(`runs/.lock`, never unlinked) serialises runs. Before each command the runner creates one exclusive in-flight marker
(`runs/.inflight`) holding the run id, check name and process group; it is removed only after the group is confirmed
gone or the spawn is confirmed failed. Any later call refuses while the marker exists, even if the earlier run
published a record. Recovery is explicit (`--resolve-inflight`, under the same lock, only when the probe reports the
group gone); the runner never signals a recorded process group.

## Why

The check list and the runs stay in the project: no kit registry schema, writer or rollback. A run is evidence only
while its producer is known; a worker that survives a crash could otherwise write a report into a later run. A single
marker is simpler than scanning old runs and trusting recycled process-group ids.

## Considered options

- Kit registry for lists and runs: rejected (schema, writer and rollback costs).
- Scanning every unpublished run directory for live groups: replaced by the single marker.
- Automatic recovery that signals a recorded group: rejected (a recycled id could hit an unrelated process).

## Consequences

- Moving or deleting `.ai-factory/runs/` while a marker exists can strand a live producer; the person resolves it.
- Rolling the runner out to a project adds the local exclusion (`.git/info/exclude`) and the check list, each confirmed
  by the owner.
- Stated limits remain: with `core.trustctime=false` a same-size rewrite that restores the mtime is not seen, and a
  process that leaves the group is not tracked.
