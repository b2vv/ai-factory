# CTO research — pre-implementation briefing

**Date:** 2027-01-02 · **Base commit:** d58c62d. 8 commits had passed since c3089c8; they touched storage,
the search client, three kit commands and one rule. Figures, versions, risks and the touched areas were checked at this commit;
rows about untouched areas are carried over. No uncommitted changes.
Freshness gate: compare `git log --oneline d58c62d..HEAD` and `git status --short`.

This file is a cache of primary sources. When it disagrees with a cited source, the source governs; rewrite this file.

## 1. One-screen verdict

AI Factory is a portable toolkit for working with AI coding agents (Claude Code, Codex): skills, a task workflow and
local helpers, installed once per machine as a *managed kit* that projects connect to (README.md). The core is release
0.9.0, status `ALPHA_EXPERIMENTAL_UNTAGGED_CODEX_EVENT_SUBSET`, 11 components with files, 552 manifest files
(release-manifest.json). The archive server (0.13.0, beta, default off) and the security scanner (2.1.0) are separate
packages in the same repository (packages/*/release-manifest.json; docs/adr/0007-separately-released-packages.md).
The task index holds no open P0; the nearest risk is that the live archive and all its copies share one disk (section 6).

**Architectural fact #1 — the checkout is not what agents run.** Agents and connected projects use the *installed kit* at
its stable root. A source change reaches them only through: commit → `tools/export_release.py` →
`tools/verify_release.py` → `kit.py update` with the **complete** component list (a partial list is a removal) →
re-plan NOOP (docs/reference/managed-kit-connections/update.md). Packages are updated separately, and a kit update does
not change a running archive server.

**What changed since the last briefing (c3089c8).** Three kit commands name their fault and exit accordingly (#67). Recent
search orders by the time of the conversation, or of acceptance when that is unknown (#68). A proposal opens with what exists,
the smallest change and why less is not enough (#70). A new archive project keeps record times from its first capture, and the
offline upgrade for older projects is fast enough to use (#69). A backup set of the live archive was restored and compared.

## 2. Product

| Question | Answer | Source |
|---|---|---|
| What is it | Skills, task workflow and local helpers; does not supply a model or build apps | README.md:1-11 |
| Who uses it | Today one owner running several projects through one kit per machine | README.md "What it helps you do"; docs/managed-kit-connections.md |
| First setup | Preview, then apply; owner steps are listed; a second machine follows one guide | docs/guides/new-machine.md; Makefile |
| Skills | 73 `SKILL.md` files, one router that names them | `find skills -name SKILL.md`; skills/plan/ask-factory/SKILL.md |
| Project connection | Managed block in the project's ignored `AGENTS.local.md`, one project list in the kit | tools/connect-project.py; tools/projects.py |
| Project status | Agents publish a card and open tasks to a local dashboard; a Stop hook reminds once per commit | docs/dashboard-status.md; tools/dashboard_reminder.py |
| Optional archive | MongoDB keeps original records, PostgreSQL is a derived index; capture and search have separate grants; record times start with the project | packages/storage/runtime/storage/TAKEOVER-CONTRACT.md "Archive metadata activation" |
| Platform | Setup tool Python 3.9+; the installed kit needs a trusted 3.13+ for capture and publishing; no native Windows | README.md:147-151; release-manifest.json `platform` |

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
| setup → archive | record and secrets under the home; six volumes labelled as created by setup. No command updates a running server or runs the offline upgrade program, which the server image does not contain | docs/reference/managed-kit-connections/archive.md:48; packages/storage/runtime/storage/deploy/oci/Dockerfile |

## 4. Infrastructure and delivery

| Question | Answer | Source |
|---|---|---|
| CI | None in the repository; all checks are local | no `.github/` |
| Tests | `run_tests.py --changed main`: suites of the changed modules plus a few that always run, no full run. A change of storage and the project tools ran 1,709 tests in 18 minutes on 2027-01-02 | AGENTS.md "Tests before landing"; tests/modules.json; task record T69 |
| Tests on real databases | Separate: `go test -tags integration` against PostgreSQL and MongoDB, about 10 minutes. The module run does not start them and its output does not say so; one real fault of #68 showed only there | packages/storage/runtime/storage/deploy/test/run-integration.sh; tools/run_tests.py:216; task records T68, T69 |
| Release integrity | manifest and checksums must match bytes; provenance hashes for adapted text | tools/verify_release.py; tools/verify_collection.py |
| Publication | plain push of `main` to a public repository after a privacy scan; newest tag `release-0.9.0` is 350 commits old | `git tag`; `git log release-0.9.0..HEAD` |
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
| Archive and copies on one disk | A set of 2027-01-01 was restored into a trial archive and was equal in both databases. Eight sets now lie unencrypted on the disk that also holds the archive | task records T66, T69; docs/reference/managed-kit-connections/backup.md |
| Server updates by hand | Three updates of the live server and one upgrade of its data ran by scripts outside the product, each with its own review | task records T61, T68, T69 |
| Second machine | macOS arm64 only. Real launchd from setup, systemd, WSL2, native Linux and amd64 are untried | docs/guides/new-machine.md "Tried and untried" |
| Storage beta | No power-loss evidence. `known_limits` still names two live upgrades and no later build, which is out of date; schema writers run before ledger admission, and one legacy drain intent has no recovery after a successful publication | packages/storage/release-manifest.json `storage_acceptance.known_limits`; task record T45 |
| Host acceptance | PARTIAL: Codex native skill invocation and a clean machine NOT_TESTED | release-manifest.json `host_acceptance` |
| Release text lags | By policy the version rises only at a release, so 0.9.0 is still that of November. The review text mixes alpha blockers with the beta verdict; `platform` says Python 3.9+ while the installed kit needs 3.13+ | release-manifest.json; docs/release-0.9.0.md:14-16 |
| Dashboard depends on agents | 4 of 8 cards were stale on 2027-01-02 | dashboard `/api/status`; rules/agent-entry.md §7 |
| Rules are prose | Nothing forces an agent to follow a rule. A reusable routing set exists; behaviour tests of the contracts were one-off trials | evals/skill-routing/README.md; task record T57 |
| Translation provenance | Full source-bound proof needs an external baseline (`REQUIRED_EXTERNAL_REVIEW`, an enduring requirement) | PROVENANCE.md:129 |

Task records are kept outside the repository. Facts about the owner's machine in section 6 were read on 2027-01-02 without changing it.
