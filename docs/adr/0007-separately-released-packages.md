---
Status: Accepted
Date: 2026-12-28
---

# One repository holds separately released packages

The core stays at the repository root. An optional part moves to `packages/<name>/` with its own manifest, version,
tests and docs. Packages do not load code from each other at run time.

- `packages/scanners`: the kit's transaction engine installs it into its own root, next to the kit. It carries an
  exported copy of the one source file it shares with the core.
- `packages/storage`: the archive server. No package root: setup builds the server image from a repository checkout.
  The capture and search clients are separate components with their own responsibility, tests and contract with the
  server. They ship in the core release, because the core tools install, register, update and check them on every host.
- The dashboard stays in the core.

An installer root belongs to one required component, and a package for another one is refused there. Every module, also
inside the core, has its own tests; a change runs the tests of the modules it touches, and there is no full run.

A further part moves only when the owner decides so and it has its own release rhythm or a large share of the files,
and few code links to the core.

## Why

One package made every small change pay for the scanner, storage and dashboard, and gave every kit release a new
archive server image. A package boundary gives separate versions, rollbacks and tests without several repositories and
release processes for one maintainer.

## Considered options

- Separate repositories. Stronger separation, but several release processes and cross-repository changes.
- One release with selected component versions. No new root, but rollback stays one line for all parts.
- A versioned core API loaded at run time. Less copied code, but a compatibility matrix and a lookup of the kit.
- A package for the capture and search clients. A clearer boundary, but 12 of their 18 commits in 60 days changed
  `tools/` too, so most changes would need two releases that must match on every host. Reconsider when the core tools
  reach them only through a stable contract.
- Moving the dashboard too. It has 35 files, and about half of its changes come together with `tools/`.

## Consequences

- The core release went from 1,001 to 637 files when storage moved. A core change keeps the archive server image.
- The split did not shorten the slowest tests. They belong to setup and needed their own change.
- A fix in the shared file needs a new scanner release. Storage uses tested contracts instead of a copy.
- A host updates the kit and the scanner separately. Setup needs a repository checkout to create an archive.
- A break between two modules is caught only by a contract test listed in both.
