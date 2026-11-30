# Agenda — next move

**Date:** 2026-11-30 · **Based on briefing:** work/CTO-RESEARCH.md at f9603cf. Rebuilt, not appended: when the
briefing is rewritten, re-check the move below.

## Sources visited (candidate count)

| Source | Candidates | Note |
|---|---|---|
| Open tasks (the task index, kept outside the repository; GitHub issues) | 0 | every index row DONE or CANCELLED after T39; 0 open issues |
| Recorded debt and leftovers in task records and ops notes | 6 | no `tech-debt/` directory; leftovers from closed task records and ops notes (kept outside the repository) |
| Briefing "Risks" | 4 | storage alpha, host acceptance, load-sensitive tests, outage recovery scope; the rest are accepted or covered by a leftover |
| Unchecked boxes | 0 | the only tracked `- [ ]` items are reusable completion checklists (adapters/, ai-factory/onboarding.md), not promised work |
| Skipped tests, disabled gates, TODO anchors | 0 | new skips are environment guards by design (no shell, no checkout, root-readable mode 000); no TODO/FIXME in tools/ or runtime code |
| Unresolved product choices | 3 | listed under "Owner decisions" |

Candidates without a source: 0. Candidates in two sources are counted once (first source above).

## Candidates

| # | Candidate | Source | Unblocks | Reversibility |
|---|---|---|---|---|
| C1 | Storage alpha: automatic WAL reclaim and whole-storage acceptance | runtime/storage/TAKEOVER-CONTRACT.md:4; release-manifest.json `alpha_acceptance` | storage leaving alpha | expensive (data path, retention) |
| C2 | Host acceptance | release-manifest.json `host_acceptance` | an honest claim about global skills | done 2026-11-30: PARTIAL recorded (Claude Code fresh sessions: Skill-tool load and slash-command run); Codex and a clean machine remain NOT_TESTED |
| C4 | Load-sensitive session-size-docker tests | briefing §6 "Load-sensitive tests" | a clean full-suite signal | done 2026-11-30 (owner: "Збільшуй таймінги"): runtime scripts accept AF16_BUDGET_SECONDS (7-60, default 7); the suite runs with 12 s (test timeouts follow the budget) and pins 7 s only in the deadline tests; the success bound follows the budget (budget + 3 s). Loaded runs: one with 11.9 s success led to that bound; one fully green. The capture queue silent stop did not reproduce (6 of 6 runs under load) |
| C5 | Metadata (archive-source-v2) capture path after a backend outage | briefing §6 "Outage recovery scope"; a closed task record (T29, "Not covered") | confidence that capture recovers on the path in use | checked 2026-11-30: recovers without a restart (source outage on the next capture; sampler outage after one background drain cycle, 2-30 s); regression test added |
| C7 | Old-version compatibility never exercised (old server / old operator) | runtime/storage/internal/control/archive_old_server_test.go:22; summary_consent_test.go:230; summary_projection_cancel_test.go:172 | safe storage upgrades with mixed versions | cheap to run if the old binaries are built; medium setup |
| C8 | Skill-routing review-diff case | evals/skill-routing/README.md:3 | a clean routing result | done 2026-11-30: 3 of 3 PASS with an 8-turn cap (results/2026-11-30.json) |
| C12 | Run the adversarial review skills in their own format (bouts in both orders, cost line, report header); a hand-made colosseum-style run with one judge took place on 2026-11-29, not through the skill | a closed task record (T38: "live multi-agent run NOT_TESTED"); T41 side-session notes | trust in their cost line and verdict format | cheap to undo; costs model runs |
| C13 | No automated real-browser test of the visual-viewport and focused-element facts | a closed task record (T41 review note 1) | regression safety of the keyboard-open check | done 2026-11-30: real-browser test of the visual box, inside/outside on scroll and the focused element (no keyboard in headless) |
| C14 | Dashboard stage names and grid summary | ops note, dashboard stages audit items 5 and 6 | a readable overview | done in code 2026-11-30 (D4 (a)): Push/Update translated; each grid card shows six stage pills by state; containers not rebuilt |
| C15 | Agents publish status: on 2026-11-30, 5 of 7 cards are current (1 of 7 on 26.11); two are Stale because their projects committed after the last publish. Small-work records (rule §6) in other projects not checked | dashboard /api/status 2026-11-30; ops note "Do agents publish?" (27.11) | a trustworthy dashboard across projects | answered 2026-11-30: task records were updated on 2026-11-30 in all six other projects (coarse: files touched, not a per-task audit) |
| C16 | Remove the stopped rollback containers of the dashboard and share (kept since 26.11) | ops note (dashboard share, 26.11) | nothing; tidiness | open; note 2026-11-30: the share container had no restart policy and stayed down after a Docker restart; now unless-stopped (launcher fixed) |

Filtered out (done since the last agenda): first live archive install for a new project → done 26.11 (ops note,
project connect); Codex hook trust → global hooks trusted 27.11, Codex queues deliver in every project; C3 → 9e82752 + f9603cf (T39); C6 → 116c34a; archive capacity outage →
fdac482 (T37, queues drained 30.11); Codex capture consent at archive join → 9f1dab1; share host and engine choice →
61a82fb, 95d96f9, share.env edited 30.11; missing project mount on the main dashboard → recreated 26.11; stale cards keep stages → afbbb01.

## Owner decisions

| Question | Options and cost | Recommendation |
|---|---|---|
| D1. Invest in taking storage out of alpha (C1)? | (a) start reclaim + acceptance now: large, data-path risk; (b) keep alpha, default off, revisit when archive volume grows | (b): nothing waits on it and it is the most expensive to undo |
| D4. Dashboard overview (C14)? | (a) translate Push/Update and show a one-line stage summary on each grid card; (b) translate only; (c) leave as is | (a): both are small UI changes, and the stale-card audit showed the grid is where the owner looks first |
| D5. Remove the stopped rollback containers (C16)? | (a) remove now; (b) keep until the next dashboard image change, then remove the older pair | (b): they cost only disk, and they are the only fast rollback |

**Owner order (2026-11-30):** all cheap moves first (C5, C4, C13, C2, C15, C14 as D4 (a)), then C12, then C16; verified each candidate against its current state the same day (C8 and C11 merged, C5 and C15 answered)
(remove the rollback containers; weigh two server instances behind a balancer against its overhead).

## Next move

**C5 — check the metadata (archive-source-v2) capture path for the outage gap.**
The T37 outage stopped every capture for a day; C5 asks whether the path in use recovers on its own after a database
outage the way the legacy path now does. Reading the ingest code and running the existing e2e on the Docker host is cheap and
changes nothing; a code fix, if needed, follows the T29 pattern.

Why not the others:
- **C4** makes full runs quieter, but each failing test passes alone, and C5's evidence comes from the Go and e2e
  suites, not from the Python suites C4 touches; it is the natural second move.
- **C15** is read-only and cheap, but its answer needs a few days of agents working after T36; check it later this week.
- **C12** and **C8** cost model runs and nothing waits on their answer; run C12 on the next real choice that needs it.

Goes to: a small task record (below the spec-flow threshold); if a fix is needed, TDD on the ingest recovery, the
e2e on the Docker host, then the storage image deploy with the owner's OK.

## Done since the last agenda
- done: C6 → 116c34a (capture and handoff pin only own hooks + permissions; kit b7d9300e).
- done: C3 → 9e82752 (runner package view; TMPDIR resolved) and f9603cf (in-place whole-package tests, T39). D3 → fbd9747, cdea7a9.
