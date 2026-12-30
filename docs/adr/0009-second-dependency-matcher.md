---
Status: Proposed
Date: 2026-12-30
---

# Use OSV-Scanner alongside Trivy

Trivy lists the packages in each lock file. OSV-Scanner checks those same versions against local
OSV archives. The host downloads the archives over HTTPS and mounts them read-only. Both matchers
run without network access. A clean dependency scan requires both databases and both answers.
If an engine fails, continue with the available engines and report each failure in the terminal
and in the private result. A failed check always returns ERROR or BLOCKED.

## Why

The matchers found different advisories in the same package lists. Keeping Trivy preserves its
package coverage checks. Matching the same input makes it possible to explain the additional findings.

## Considered options

- Keep Trivy alone. It misses advisories found in the OSV trial.
- Replace Trivy. This loses the existing package inventory and checks.
- Let OSV-Scanner download archives. This gives its container network access.
- Continue silently with one engine. An outage could then produce a clean report with fewer checks.

## Consequences

The host needs storage for archives and must verify each download. The public bucket sees which
ecosystems the host requests. If Trivy fails, the host sends the versions required by its own lock file
readers to OSV-Scanner. All resulting groups then appear as only in OSV. If OSV-Scanner fails,
the report retains Trivy’s findings. Package coverage can differ when Trivy is unavailable.
