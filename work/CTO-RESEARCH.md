# CTO research — pre-implementation briefing

**Date:** 2026-11-30 · **Base commit:** f9603cf · **Local state:** clean (gitignored owner workspace only, not part of
the release). Freshness gate: compare `git log --oneline f9603cf..HEAD` and `git status --short`.
Rebuilt from e7cdc70 after 21 commits that touched skills, the storage capacity path, the dashboard and the tests.

This file is a cache of primary sources. When it disagrees with a cited source, the source governs; rewrite this file.

## 1. One-screen verdict

AI Factory is a portable toolkit for working with AI coding agents (Claude Code, Codex): skills, a task workflow and
local helper tools, distributed as a verified release package and installed once per machine as a *managed kit*
that projects connect to (README.md "How projects connect"). Release 0.9.0, status
`ALPHA_EXPERIMENTAL_UNTAGGED_CODEX_EVENT_SUBSET`, 16 components, 946 manifest files (release-manifest.json).
The core workflow needs only Python 3.9+; the conversation archive (Go storage server, MongoDB + PostgreSQL),
capture hooks and dashboard are optional components (README.md "Scope and requirements").
No live P0: the task queue is empty after the checkout-test fix (f9603cf; see section 6).

**Architectural fact #1 — the checkout is not what agents run.** Agents and connected projects use the *installed
kit* at its stable root, never this repository. A source change reaches them only through: commit → `git archive` →
`tools/export_release.py` → `tools/verify_release.py` → `kit.py update --package P --root K` with the **complete**
component list (a partial list is a removal) → re-plan NOOP (docs/managed-kit-connections.md; README.md "Update the kit
once"). Corollary: the installer refuses any tree that is not a clean package (every file listed, no symlinks;
tools/kit.py:120-134 `payload`). Tests that read the whole tree therefore run on a *package view* of manifest-listed
files when they run in a checkout: the runner builds one (tools/run_tests.py `main`) and the in-place whole-package
tests call `package_root` (tools/package_view.py:41). A raw-checkout export still refuses `runtime/dashboard/node_modules`
symlinks by design; deliver from `git archive`.

## 2. Product

| Question | Answer | Source |
|---|---|---|
| What is it | Skills + task workflow + local helpers for agent-driven development; does not supply a model or build apps | README.md:1-11 |
| Who uses it | One owner running several projects on one machine through one kit | README.md "Keep several projects on one toolkit" |
| Delivery | Release package (manifest + checksums) installed by `tools/kit.py install/update/rollback` into a managed root | docs/managed-kit-connections.md; tools/kit.py |
| Project connection | Managed block in the project's gitignored `AGENTS.local.md` (+ `CLAUDE.local.md` import), one project list in the kit | tools/connect-project.py; tools/projects.py |
| Skills | 82 SKILL.md files in a grouped tree (plan/deliver/arch/git/crg/ship/utils/pt + top-level), including the adversarial review set (adversarial, colosseum, debate, court) and the `ask-factory` router that names every kit skill | `find skills -name SKILL.md`; tests/collection/test_ask_factory_router.py |
| Project status | Agents publish task status and an open-task queue to a local dashboard; a Stop hook reminds once per new HEAD; an optional share container exposes a login-protected status view through an operator-chosen HTTPS tunnel | rules/agent-entry.md §7; tools/dashboard_reminder.py:2; runtime/dashboard/docker-local.sh:5 |
| Optional archive | Storage server keeps original records in MongoDB; PostgreSQL is a derived search index; capture and search use separate project-scoped access | README.md "Optional archive"; packages/storage/runtime/storage/TAKEOVER-CONTRACT.md |
| Platform | POSIX/macOS documented; Windows unsupported | release-manifest.json `platform` |

## 3. Codebase and seams

| Area | What lives there | Source |
|---|---|---|
| `tools/` | Installer and kit operations: kit.py (install/update/rollback dispatch), projects.py (one project list), connect-project/capture, instruction_update/capture_update (registrations), project_archive/project_dashboard/dashboard_reminder, package_view, export/verify, run_tests.py — ~6.4k lines Python, stdlib only | `wc -l tools/*.py` |
| `skills/`, `rules/`, `ai-factory/` | Skill bodies, cross-project rules, workflow docs; delivered as kit components, discovered globally through skill symlinks | README.md; tools/connect-skills.sh |
| `packages/storage/runtime/storage` | Go archive server: wal, ingest, budget ledger, control, archive, search, summary, api … (~20k non-test lines) | `ls packages/storage/runtime/storage/internal` |
| `runtime/dashboard` | Go server + React UI bundled with esbuild; reads a private feed and a generated projects file; a record older than 48 h or behind HEAD shows as Stale with its last known stages | runtime/dashboard/package.json; feed.go:24, :278; tools/project_dashboard.py |
| `runtime/web-to-md`, `packages/scanners` | HTML→Markdown helper (Go); optional scanners (a separate package) | runtime/README.md |

Seams and what crosses them:

| Seam | Crossing | Source |
|---|---|---|
| source repo → installed kit | only a verified package via `kit.py update` | docs/managed-kit-connections.md |
| kit → home | `~/.agents/.ai-factory-instructions/owner.json` (one kit per home), instruction targets, hook commands, skills links | tools/instruction_update.py `check_home`; tools/connect-capture.py |
| kit → project | managed block (kit path, entry rules, routes, work/ layout, dashboard pointer) | tools/connect-project.py `build_block` |
| registration records | capture/instruction records bind host files by sha256 and the kit by `kit_identity`; drift blocks | tools/connect-capture.py `current`; tools/instruction_update.py `fingerprint` |
| agent → storage server | loopback HTTP, per-project grants; capture writes the WAL, the budget ledger reserves before writes | packages/storage/runtime/storage/internal/api/api.go; internal/budget/ledger.go |
| capture admission → capacity | admission reads a cached capacity measurement refreshed off the request path; a failed or too old measurement still refuses capture (fail-closed) | packages/storage/runtime/storage/internal/budgetenv/environment.go:305-404; api.go:112 |
| project → archive | joining the archive grants capture consent for both providers (claude-code, codex-hook-v2) | tools/project_archive.py:22, :168 |

## 4. Infrastructure and delivery

| Question | Answer | Source |
|---|---|---|
| CI | None in the repository (no `.github/`); all checks are local | `ls .github` |
| Test entry | `python3 -B tools/run_tests.py --changed main` or `--module NAME`: only the suites of the changed or named modules (tests/modules.json), Python on a package view, Go and node on the checkout; there is no full run | tools/run_tests.py; AGENTS.md "Tests before landing" |
| Release integrity | `tools/verify_collection.py` (provenance/source-map hashes), `tools/verify_release.py` (package), manifest + checksums must match bytes | AGENTS.md; tools/verify_*.py |
| Storage image | Digest-pinned OCI build (`deploy/oci/build-and-verify.sh`); integration (`deploy/test/run-integration.sh`) and process e2e (`deploy/test/e2e-process.sh`) need Docker | packages/storage/runtime/storage/deploy/oci/Dockerfile:1-12 |
| Kit live state | `kit.py update` prints a per-project report (OK / NEEDS_REPAIR / PROBLEM) | tools/kit.py `project_report`; tools/projects.py `check_projects` |
| Publication | Plain `git push` of `main` to a public repository after a privacy scan; tag `release-0.9.0` exists | `git tag`; local push practice ⚠️ unverified as a written repository rule |

## 5. Dependencies

| Module | Key dependencies | Source |
|---|---|---|
| tools/ (Python) | stdlib only; Python ≥3.9; `/usr/bin/git` for project roots | release-manifest.json `platform`; tools/projects.py `git` |
| packages/storage/runtime/storage | go 1.27.0; pgx/v5 5.9.2, mongo-driver 1.17.7, x/text 0.41.0, compress 1.20.2 | packages/storage/runtime/storage/go.mod |
| runtime/web-to-md | go 1.27.0; html-to-markdown/v2 2.5.2, x/net 0.62.0 | runtime/web-to-md/go.mod |
| runtime/dashboard | go 1.27.4; react/react-dom 19.2.7, react-markdown 10.1.0, esbuild 0.28.2 | runtime/dashboard/go.mod; package.json |

## 6. Risks

| Risk | State | Source |
|---|---|---|
| Storage beta | Default-off; independent review recorded, automatic WAL reclaim | packages/storage/runtime/storage/TAKEOVER-CONTRACT.md:4; packages/storage/release-manifest.json `storage_acceptance` |
| Host acceptance | PARTIAL: Claude Code native discovery and invocation shown on one host (2026-11-30); Codex native invocation and a clean machine NOT_TESTED | release-manifest.json `host_acceptance` |
| Checkout vs package tests | Resolved for tests (runner package view 9e82752; in-place whole-package tests f9603cf). A raw-checkout export or verify still refuses node_modules symlinks, by design | section 1; tools/package_view.py:41 |
| Load-sensitive tests | A capture queue run once stopped with no summary; not reproduced in 6 loaded runs | tests/modules.json `alone` |
| Outage recovery scope | Legacy path: the next capture recovers after a backend outage (T29). Metadata path: a source outage recovers on the next capture; a budget sampler outage between Reserve and the control reserve phase leaves an unreserved intent that the background drain worker releases (every 2-30 s), so capture recovers without a restart | commit 2775134; packages/storage/runtime/storage/internal/api/metadata_outage_test.go; internal/control/archive_transaction.go:344; cmd/factory/main.go:425 |
| Native handoff | Removed (owner decision 2026-12-25), with its Docker variant: sessions continue from task records and the handoff skill's file under `.scratch/handoff/`. An update that deletes it stops while a hook still runs it | docs/managed-kit-connections.md "The removed native handoff"; tools/kit.py `refuse_handoff_hooks` |
| Kit move | Removed (owner decision 2026-12-24): a kit is not moved; clone the repository and install a new one. Kits moved by an older release stay valid; one left mid-move is refused until that release recovers it | docs/managed-kit-connections.md; tools/instruction_update.py `parent_receipt`; tools/kit.py `main` |
| Capacity under sustained slowness | Admission uses the last good measurement for a bounded time; under sustained measurement timeouts it refuses capture again (conservative, accepted) | packages/storage/runtime/storage/internal/budgetenv/environment.go:305-404 |
| Untested live behaviour of new skills | The adversarial review skills have never run a live multi-agent session; the new visual-viewport facts have no automated real-browser test (simulator checks only) | skills/colosseum/SKILL.md; skills/ui-measurements/references/contract.md; task records kept outside the repository |
| Dashboard freshness depends on agents | Publishing is an agent instruction plus a Stop reminder; projects that commit without publishing show Stale cards | rules/agent-entry.md §7; tools/dashboard_reminder.py |
| Translation provenance | Full source-bound verification of translated skills needs an external, hash-authenticated history baseline; a package hash check alone is not semantic equivalence (`REQUIRED_EXTERNAL_REVIEW` is an enduring requirement) | PROVENANCE.md:104 |

Unverified claims: 1 (labelled ⚠️).
