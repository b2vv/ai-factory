# Agenda — next move

**Date:** 2026-12-31 · **Based on briefing:** work/CTO-RESEARCH.md of 2026-12-31, source base b36098f. Rebuilt, not appended: when the
briefing is rewritten, re-check the move below.

## Sources visited (candidate count)

| Source | Candidates | Note |
|---|---|---|
| Open tasks (task index outside the repository; GitHub issues) | 3 | T45, T51, T52; 0 open issues |
| Recorded debt and leftovers in task records | 9 | no `tech-debt/` directory |
| Briefing "Risks" | 2 | release text, stale cards; the others are covered above or accepted |
| Unchecked boxes | 0 | tracked boxes are reusable checklists |
| Skipped tests, disabled gates, TODO anchors | 0 | skips are environment guards; no TODO/FIXME in code |
| Unresolved product choices | 4 | listed under "Owner decisions" |

Candidates without a source: 0. A candidate found in two sources is counted once, in the first.

## Candidates

| # | Candidate | Source | Unblocks | Reversibility |
|---|---|---|---|---|
| A1 | First `backup` of the live archive with the kit's command, set checked | briefing §6; task record T56 | A2, any later server upgrade | cheap: agents closed, workers paused, a short stop; the set is unencrypted and holds secrets |
| A2 | Remove the stopped old archive containers and volumes | task record T56 | nothing; frees disk | irreversible; not before 2027-01-06, after A1, owner's word; both old folder trees stay |
| A3 | Rehearse the setup on the second machine | task record T52; new-machine guide "Tried and untried" | the main open part of T52; evidence for WSL2 and amd64 (not for a clean machine) | first step only reads; that machine already has a kit and an archive, so each later step needs the owner |
| A4 | Shared ledger for the drain intent and schema writers | task record T45 | a shorter list of storage limits | expensive: data path and start-up; needs the owner's go-ahead |
| A5 | Search finds the newest turns of a large project, or says plainly what it skipped | task record T56; search-client README | trust in "nothing found" | cheap to moderate; read path only |
| A6 | Update x/crypto in the storage package | task record T50 (21 advisories; the server does not build the affected packages) | 21 fewer entries in this repository's scan | cheap in code; the live server changes only by a separate upgrade |
| A7 | Setup, check and worker faults, in two parts: recovery first (undo of capture after an update, receipts of an interrupted capture registration, a worker crash loop hidden by a second worker, unrotated worker logs), then answers (search called "off", X1-X4, V6, W1, unclear messages) | task record T52, debt lines; tools/host_detect.py:1222-1244 | a dependable A3 | cheap to moderate |
| A8 | Faster and steadier bootstrap tests (one kill test failed once; the port cause is not proven) | task records T50, T52 | quicker landing of every setup change | cheap |
| A9 | Remaining test and recovery items of the first setup phase (E2d, E3b, E4b) | task record T52 | nothing now; E2d needs about 4,095 receipts to occur | cheap |
| A10 | Check lists: two projects whose format check fails; this repository's list still names the bare test command that the runner now refuses | task record T51 | usable check lists | cheap; two of the trees had work in progress |
| A11 | Manifest text and version describe the November release | briefing §6 "Release text lags" | an honest package description, a tag to install from | text cheap; a published tag is hard to take back |
| A12 | Stale dashboard cards | briefing §6 | a trustworthy overview | cheap; refreshed only by work in those projects |
| A13 | Wording and routing leftovers (M1, M2, N3) | task record T52, 28 December | nothing | cheap |

| A14 | Scanner on Linux and amd64; old scanner data (3.7 GB) and images | task record T50 | evidence for the second platform; disk | the trial is cheap; removal needs the owner's word |

Not now: A4 (nothing waits for it, expensive to undo), A9 and A13 (no practical effect).

Filtered out as already answered: capture queues after the November outage (0 pending, 0 blocked in all projects on
2026-12-31); shortening the remaining documents and skills (closed with T57); old-version storage compatibility (declined by
the owner) and kit move (removed, 1b89047).

## Owner decisions

| Question | Options and cost | Recommendation |
|---|---|---|
| D1. Where does the archive copy live? | (a) encrypted external disk: buy or connect one; (b) this disk: no protection against its failure; (c) none | (a); until it is there (b), because a copy on the same disk still protects against a mistake or a bad upgrade. The existing unencrypted sets need the same place |
| D2. Delete the old scanner data and images (A14)? | (a) delete, 3.7 GB back; (b) keep | (a): scanner 2.1.0 does not read them |
| D3. Publish a new release (A11)? | (a) correct the text only; (b) text, version and tag; (c) wait | (a) now, (b) after A3, when Linux and a clean machine have evidence |
| D4. Vulnerable libraries reported in connected projects (scan of 2026-12-31, use not checked)? | (a) update them in each project as its own task; (b) triage first; (c) leave | (a) for the two high-severity advisories of a WebSocket library, (b) for the rest |

## Next move

**A1 — make the first backup of the live archive with the kit's own command and check the set.**
No copy is recorded since the switch on 30 December, and the command has been tried on a trial host, not on this archive.
One run closes both gaps and should come before anything old is deleted or the server is upgraded. It needs the owner's
word and a place for the set (D1). The check of the set proves the files are there, not that a restore works.

Why not the others:
- **A3** is the largest open step, but the second machine had no power when last asked (29 December); its result also gets better after A7.
- **A7** touches only the repository until it is released and is the natural second move while A1 or A3 waits.
- **A5** helps every day, but a search that is cut short already says so.

Goes to: a short operations checklist (preview, owner's OK, copy, check of the set, archive and queues healthy again).

## Done since the last agenda

- Storage left alpha; backup, restore and rollback → T43, T44 (bd70e85).
- Kit gaps from the December research, coder and critic rules → T48 (0500b2a, 0224702).
- One command sets up, checks and backs up a machine → T52 phases 1 and 2 (aaa0576, 951801e).
- Storage and scanner are packages; ADR 0007 → T54 (c7f2a1f). Faster installer → T55 (0757768).
- The live archive is managed by setup → T56 (96b679f).
- Scanner in Go, then a second matcher; ADR 0008, 0009 → T50 (5f54d80), T58 (2d5dec9).
- 13 documents and one skill shortened, ADR archive → T57 (b36098f).
