---
Status: Accepted
Date: 2026-12-30
---

# The security scanner is one Go program with simpler rules

A host program, `factory-scan`, reads a commit of a project, runs Semgrep and Trivy in isolated containers through Docker Compose, and judges
their JSON. It replaces the Python and shell scanner. It keeps from [ADR 0006](archive/0006-scanner-inputs-and-private-store.md): commit bytes, rules pinned by hash in a private local store, images pinned by digest,
no network during a scan, private reports. It replaces these parts of ADR 0006:

- One registry for the vulnerability DB. An update is accepted only when it is newer, at least two thirds of the previous size, and finds a known CVE in a fixture.
- One DB folder with a `complete` marker, written only after those checks, in place of sealed snapshots and a pin.
- A checkout with uncommitted changes may be scanned; the result names the commit and says so.
- No file is refused by name. A file that looks like it holds a credential becomes a finding and is not given to the engines. Exclusions with a reason stay for files that an engine cannot read.
- Incomplete coverage may be CLEAN, and every run prints what was not covered. No coverage at all is BLOCKED.

## Why

The old checks mostly guarded the boundaries between Python, shell, a helper container and the CLI. Two-registry agreement caused the first real update to be blocked. Three of nine connected projects
fitted the old input rules. Native images give the same results about twice as fast.

## Considered options

- Harden the present scanner further: more code at the same boundaries.
- A smaller Python program: no build step, but another language next to the Go server and dashboard. The owner chose Go.
- The Docker Engine API: a large dependency for a program that only needs `compose run` and JSON on stdout.

## Consequences

- One compromised registry can hide a vulnerability that the known-CVE check does not cover.
- The exit code alone does not show partial coverage; readers must look at the coverage line.
- The binary is built on the host in Docker, and must match the installed package version.
