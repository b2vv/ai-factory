# Agenda — next move

**Date:** 2027-01-02 · **Based on briefing:** work/CTO-RESEARCH.md, base d58c62d. Rebuilt, not appended: when the briefing is
rewritten, re-check the move below.

## Sources visited (candidate count)

| Source | Candidates | Note |
|---|---|---|
| Open tasks (task index outside the repository; GitHub issues) | 3 | T45, T52, T56; 0 open issues, 0 open pull requests |
| Recorded debt and leftovers in task records | 6 | C1, C4, C5, C6, C7, C8 |
| Briefing "Risks" | 2 | C9 release text, C10 dashboard cards; the others are covered above or accepted |
| Unchecked boxes | 0 | tracked boxes are reusable checklists |
| Skipped tests, disabled gates, TODO anchors | 0 | skips are environment guards; no TODO/FIXME in code |
| Live state read today | 0 | server log of the last hours is clean |
| Unresolved product choices | 4 | listed under "Owner decisions" |

Candidates without a source: 0. A candidate found in two sources is counted once, in the first.

## Candidates

| # | Candidate | Source | Unblocks | Reversibility |
|---|---|---|---|---|
| C1 | A kit command that updates the archive server setup manages, and turns on record times for older projects | task records T61, T68, T69: three server updates and one data upgrade by scripts outside the product | every later storage release, C2 when the second machine's archive is old | moderate: it stops a live service; the server part has a way back, the data upgrade only a restore |
| C2 | Rehearse the setup on the second machine | task record T52; new-machine guide "Tried and untried" | closes T52; evidence for WSL2 and amd64 | the first step only reads; that machine has a kit and an archive, so each later step needs the owner |
| C3 | Remove the stopped old archive containers and volumes | task record T56 | closes T56 on this machine; frees disk | irreversible; not before 2027-01-06, on the owner's word; both old folder trees stay. Its condition, a proven restore, is met (T66) |
| C4 | The module run says that changed storage code needs the tests on real databases, and can run them on request | task records T68, T69 | no fault reaches a landing because somebody forgot the second run | cheap |
| C5 | Storage clean-up release: x/crypto, out-of-date `known_limits` | task record T50; briefing §6 | fewer entries in this repository's scan | cheap in code; the reported parts of x/crypto are not built into the server, so nothing is urgent |
| C6 | Steadier bootstrap tests (two parallel parts may take the same port; suspected, not proven) | task records T50, T61 | quicker landing of setup changes; the last runs passed | cheap |
| C7 | Clean-up on the owner's machine: 72 extra worktrees, 25 GB of trial folders, about 15 old server images, old scanner data | task records T50 to T69 | disk, a readable worktree list | irreversible; each folder needs a look and the owner's word; the folder with the way back of the last server update stays |
| C8 | Ordinary capture sends the time of the conversation, so late turns take their place | task record T68 | correct order after an outage | moderate: capture client and server; only turns delivered late are affected |
| C9 | Manifest text and version describe the November release | briefing §6 "Release text lags" | an honest package description, a tag to install from | text cheap; a published tag is hard to take back |
| C10 | Stale dashboard cards, 4 of 8 | briefing §6 | a trustworthy overview | cheap; refreshed only by work in those projects |
| C11 | Shared ledger for the drain intent and schema writers | task record T45 | a shorter list of storage limits | expensive: data path and start-up |

Not now: C10 (solved by work in those projects), C11 (nothing waits for it, expensive to undo).

Filtered out as already answered: restore of a backup set (T66), exits of three commands (T67), the 122 undelivered turns (T68),
check lists of two projects (T51, closed by the owner), the single log line about a capacity measurement (not seen again),
a verification package (T64, its record names when to reopen it).

## Owner decisions

| Question | Options and cost | Recommendation |
|---|---|---|
| D1. Where do the archive copies live? | (a) encrypted external disk: buy or connect one; (b) this disk: no protection against its failure | (a). It is the only open risk of losing data that code cannot remove |
| D2. Which of the eight sets stay? | (a) the newest two; (b) all, about 10 GB, each with every conversation and secret | (a), after the newest set is verified again |
| D3. Publish a new release (C9)? | (a) correct the text only; (b) text, version and tag; (c) wait | (a) now, (b) after C2 |
| D4. Vulnerable libraries reported in connected projects (scan of 2026-12-31, use not checked)? | (a) update them in each project as its own task; (b) triage first; (c) leave | (a) for the two high-severity advisories of a WebSocket library, (b) for the rest |

## Next move

**C1 — one kit command that updates the archive server.**

1. What exists: a script used for the last three live updates, with a fresh-backup check, a switch in about 8 seconds and an
   automatic return to the old server; setup, backup and restore already know the archive it has to change.
2. Smallest change: that path as one preview-then-apply command for an archive made or adopted by setup. Turning on record times
   for older projects follows as a second step, only if the second machine turns out to need it.
3. Why less is not enough: the script is bound to one pair of versions, so each update means editing and reviewing it again. The
   data upgrade of T69 took four review rounds for a script used once.

Why not the others:
- **C2** is the largest open step, but it needs the second machine, which had no power when last asked (29 December). If it is
  available, C2 goes first: its first step only reads and shows whether C1 is needed there.
- **C3** has to wait until 6 January.
- **C4** is the cheapest and a natural second move; nothing waits for it.

Goes to: a short plan with its own critique, because the command stops a live service.

## Done since the last agenda

- The newest backup set restored into a trial archive and compared → former B1, T66.
- Clear exits of three commands → former B6, T67 (d5cf0b2).
- Recent search by conversation time; the 122 old turns are in the archive at their own dates → former D2, T68 (07e38e0).
- A proposal opens with the smallest option → T70 (e4c7d97).
- Record times for every archive project, also on the live archive → T69 (d58c62d).
- Check lists in all nine projects, two format failures left to those projects → former B11, T51 closed.
