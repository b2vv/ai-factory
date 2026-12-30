---
Status: Accepted
Date: 2026-12-14
---

# Security checks use commit blobs and a private local store

[ADR 0008](0008-scanner-as-one-go-program.md) replaces parts of this decision for the Go scanner. This text describes the Python scanner until it
is removed.

The scanner verifies a clean Git checkout and pins its HEAD. It inventories supported paths, reads raw commit blobs,
and generates its own input attestation and hash map. The scan helper mounts the resulting projection read-only and
checks it again when the engines finish. A supported path omitted by the scanner needs an exact owner-approved
exclusion with a reason.

External rule bytes and notices live in a private local store outside Git and the release package. The reviewed
manifest records their revision and hashes. The same private store holds sealed DB snapshots and a local pin.
A refresh needs two registries to agree on the OCI digest, an advancing UpdatedAt, and a DB no smaller than two
thirds of its predecessor. The active snapshot must be at most 24 hours old when used.

## Why

The commit identifies the scanned bytes even when a Git filter changes working files. One projection mount
keeps Docker arguments independent of the number of files. The local store separates reviewed external inputs from
package contents and keeps a rejected DB candidate from changing the accepted pin.

## Considered options

- Use working files and a caller-supplied attestation. Clean filters can present different bytes from the commit.
- Bind every selected file directly. Docker arguments and inspect metadata grow with the inventory.
- Package external rules or follow a mutable DB tag. Local rule custody and an explicit DB acceptance step provide
  separate controls over the two inputs.

## Consequences

- The owner approves the external upstream and exact commit before acquisition. The reviewed selection and notices
  are identified by hashes and acquired outside the package.
- C4b reports live in the current check's private output directory. Standalone runs have their own ignored output
  directories. The scanner writes its result after the reports and checkout checks.
- The design cannot detect hostile same-user races, checkout changes between probes that are reversed before a
  later probe, unknown embedded secrets, all transitive dependency issues, or identical compromised bytes served
  by both registries.

## Amendment 2026-12-15

Live kiri A1 found separate pushes with different `org.opencontainers.image.created` annotations and
matching DB content. The tag-2 registries now agree when both return a single OCI image manifest with the
same config digest and the same single layer digest, size, media type and optional title. Other manifest
annotations are ignored. Crane reads each response in a hardened bridge container with no host mounts.
The downloader uses the ghcr manifest digest computed from the exact captured bytes. The pin keeps that
digest and the config and layer digests. A fresh pin is reused when both content digests match. The
UpdatedAt, age and size gates continue to apply. Both registries can still serve identical compromised bytes.
