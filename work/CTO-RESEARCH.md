# CTO research — pre-implementation briefing

**Date:** 2026-12-31 · **Base commit:** b36098f (the state described; this text is committed after it) · **Local state:** clean before the rewrite. Freshness gate: compare
`git log --oneline b36098f..HEAD` and `git status --short`. Rebuilt from f9603cf after 235 commits.

This file is a cache of primary sources. When it disagrees with a cited source, the source governs; rewrite this file.

## 1. One-screen verdict

AI Factory is a portable toolkit for working with AI coding agents (Claude Code, Codex): skills, a task workflow and
local helpers, installed once per machine as a *managed kit* that projects connect to (README.md). The core is release
0.9.0, status `ALPHA_EXPERIMENTAL_UNTAGGED_CODEX_EVENT_SUBSET`, 11 components with files, 545 manifest files
(release-manifest.json). The archive server (0.11.0, beta, default off) and the security scanner (2.1.0) are separate
packages in the same repository (packages/*/release-manifest.json; docs/adr/0007-separately-released-packages.md).
The task index holds no open P0; the nearest risk is the missing recent copy of the live archive (section 6).

**Architectural fact #1 — the checkout is not what agents run.** Agents and connected projects use the *installed kit* at
its stable root. A source change reaches them only through: commit → `tools/export_release.py` →
`tools/verify_release.py` → `kit.py update` with the **complete** component list (a partial list is a removal) →
re-plan NOOP (docs/reference/managed-kit-connections/update.md). Packages are updated separately, and a kit update does
not change a running archive server.

**What changed since the last briefing.** One command prepares a machine (`bootstrap_host.py setup`), checks it
(`check`) and backs up or restores its archive. Storage and scanner left the core release. The scanner is one Go
program with two dependency matchers. Native handoff and kit move are gone. Only the tests of changed modules run.
Long documents point to `reference/` folders.

## 2. Product

| Question | Answer | Source |
|---|---|---|
| What is it | Skills, task workflow and local helpers; does not supply a model or build apps | README.md:1-11 |
| Who uses it | Today one owner running several projects through one kit per machine | README.md "What it helps you do"; docs/managed-kit-connections.md |
| First setup | Preview, then apply; owner steps are listed; a second machine follows one guide | docs/guides/new-machine.md; Makefile |
| Skills | 72 `SKILL.md` files, one router that names them | `find skills -name SKILL.md`; skills/plan/ask-factory/SKILL.md |
| Project connection | Managed block in the project's ignored `AGENTS.local.md`, one project list in the kit | tools/connect-project.py; tools/projects.py |
| Project status | Agents publish a card and open tasks to a local dashboard; a Stop hook reminds once per commit | docs/dashboard-status.md; tools/dashboard_reminder.py |
| Optional archive | MongoDB keeps original records, PostgreSQL is a derived index; capture and search have separate grants | packages/storage/runtime/storage/TAKEOVER-CONTRACT.md |
| Platform | Setup tool Python 3.9+; the installed kit needs a trusted 3.13+ for capture and publishing; no native Windows | README.md:147-150; release-manifest.json `platform` |

## 3. Codebase and seams

| Area | What lives there | Source |
|---|---|---|
| `tools/` | Installer, setup, check, archive creation/backup/import, project list, registrations, project check runner, release checks; about 20k lines of Python, stdlib only | `wc -l tools/*.py` |
| `skills/`, `rules/`, `ai-factory/`, `prompts/` | Skill bodies, cross-project rules, workflow contracts, critic and coder prompts | README.md |
| `packages/storage` | Go archive server and its operators | packages/storage/README.md |
| `packages/scanners` | `factory-scan` (Go, stdlib) and its launcher; Semgrep, Trivy and OSV-Scanner run in pinned containers | packages/scanners/README.md; docs/adr/0008-scanner-as-one-go-program.md, 0009 |
| `runtime/dashboard`, `runtime/web-to-md` | Status dashboard (Go + React), web page to Markdown helper (Go) | runtime/README.md |

| Seam | Crossing | Source |
|---|---|---|
| repository → kit, repository → package | verified release only; each package has its own manifest and version | docs/adr/0007-separately-released-packages.md |
| kit → home | one kit per home; instruction files, hooks, skill links | docs/managed-kit-connections.md |
| kit → project | managed block, project list entry | tools/connect-project.py `build_block` |
| agent → archive | hook → local queue → the hook itself or a worker → loopback HTTP with a per-project grant | docs/managed-capture.md |
| setup → archive | record and secrets under the home; six volumes labelled as created by setup | docs/reference/managed-kit-connections/archive.md |

## 4. Infrastructure and delivery

| Question | Answer | Source |
|---|---|---|
| CI | None in the repository; all checks are local | no `.github/` |
| Tests | `run_tests.py --changed main`: suites of the changed modules plus a few that always run, no full run. A change that touched setup tools and their tests ran 1,220 tests in 17 minutes on 2026-12-31; documents alone take about half a minute | AGENTS.md "Tests before landing"; tests/modules.json; task record T57 |
| Release integrity | manifest and checksums must match bytes; provenance hashes for adapted text | tools/verify_release.py; tools/verify_collection.py |
| Publication | plain push of `main` to a public repository after a privacy scan; newest tag `release-0.9.0` is 306 commits old | `git tag`; `git log release-0.9.0..HEAD` |
| Decisions | nine ADRs, a replaced one is archived | docs/adr/README.md |

## 5. Dependencies

| Module | Key dependencies | Source |
|---|---|---|
| tools/ | Python stdlib, Git; Docker and Compose only for archive, dashboard, scanner | README.md "Scope and requirements" |
| packages/storage | go 1.27.0; pgx 5.9.2, mongo-driver 1.17.7, x/text 0.41.0; x/crypto 0.27.0 (indirect, outdated) | packages/storage/runtime/storage/go.mod |
| packages/scanners | go 1.27.4, no external Go modules; three pinned scanner images | packages/scanners/runtime/factory-scan/go.mod; packages/scanners/README.md |
| runtime/dashboard | go 1.27.4; react 19.2.7, react-markdown 10.1.0, esbuild 0.28.2 | runtime/dashboard/go.mod; package.json |

## 6. Risks

| Risk | State | Source |
|---|---|---|
| No recorded copy of the live archive since its switch | The archive of the owner's machine moved to setup management on 2026-12-30. The copies of 29 and 30 December predate later turns, lie on the same disk and are unencrypted; the `backup` command has not run on this archive | task records T52, T56; docs/reference/managed-kit-connections/backup.md |
| Second machine | macOS arm64 only. Real launchd from setup, systemd, WSL2, native Linux and amd64 are untried | docs/guides/new-machine.md "Tried and untried" |
| Storage beta | No power-loss evidence; schema writers run before ledger admission, and one legacy drain intent has no recovery after a successful publication | packages/storage/release-manifest.json `storage_acceptance.known_limits`; task record T45 |
| Host acceptance | PARTIAL: Codex native skill invocation and a clean machine NOT_TESTED | release-manifest.json `host_acceptance` |
| Release text lags | By policy the version rises only at a release, so 0.9.0 is still that of November. The review text mixes alpha blockers with the beta verdict; `platform` says Python 3.9+ while the installed kit needs 3.13+ | release-manifest.json; docs/release-0.9.0.md:14-16 |
| `check` understates search | It calls search "off" for projects connected before setup managed the archive, although their routes work | tools/host_detect.py:1222-1244; task record T56 |
| Search can miss new turns | A search reads at most 20 pages or 15 seconds and then says it is incomplete | runtime/storage/deploy/search-client/README.md:83 |
| Dashboard depends on agents | 5 of 8 cards were stale on 2026-12-31 | dashboard `/api/status`; rules/agent-entry.md §7 |
| Rules are prose | Nothing forces an agent to follow a rule. A reusable routing set exists; behaviour tests of the contracts were one-off trials | evals/skill-routing/README.md; task record T57 |
| Translation provenance | Full source-bound proof needs an external baseline (`REQUIRED_EXTERNAL_REVIEW`, an enduring requirement) | PROVENANCE.md:129 |

Task records are kept outside the repository. Facts about the owner's machine were read on 2026-12-31 without changing it.
