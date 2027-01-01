# Agenda — next move

**Date:** 2027-01-01 · **Based on briefing:** work/CTO-RESEARCH.md, source base c3089c8 (risks and the changes since b36098f
refreshed, the rest not read again). Rebuilt, not appended: when the briefing is rewritten, re-check the move below.

## Sources visited (candidate count)

| Source | Candidates | Note |
|---|---|---|
| Open tasks (task index outside the repository; GitHub issues) | 3 | T45, T51, T52; 0 open issues, 0 open pull requests |
| Recorded debt and leftovers in task records | 8 | no `tech-debt/` directory |
| Briefing "Risks" | 2 | release text, stale cards; the others are covered above or accepted |
| Unchecked boxes | 0 | tracked boxes are reusable checklists |
| Skipped tests, disabled gates, TODO anchors | 0 | skips are environment guards; no TODO/FIXME in code |
| Live state read today | 1 | B9, one log line |
| Unresolved product choices | 4 | listed under "Owner decisions" |

Candidates without a source: 0. A candidate found in two sources is counted once, in the first.

## Candidates

| # | Candidate | Source | Unblocks | Reversibility |
|---|---|---|---|---|
| B1 | Restore the newest backup set of the live archive into a separate trial archive and compare it | task records T56, T61 ("restore of this set not tried") | B2, trust in every backup, B3 | cheap: the live archive is only read; the trial copy holds private data and secrets and must be removed afterwards |
| B2 | Remove the stopped old archive containers and volumes | task record T56 | nothing; frees disk | irreversible; not before 2027-01-06, after B1, owner's word; both old folder trees stay |
| B3 | Rehearse the setup on the second machine | task record T52; new-machine guide "Tried and untried" | the main open part of T52; evidence for WSL2 and amd64 | the first step only reads; that machine already has a kit and an archive, so each later step needs the owner |
| B4 | A storage maintenance release: x/crypto, a version for the changed test files, a wrong sentence about recent mode | task records T50, T61, T64 | 21 fewer entries in this repository's scan | cheap in code; the live server changes only by a separate upgrade |
| B5 | A command that updates a running archive server | task record T61 (done once by a script outside the product) | server updates on any machine, B4 in use | moderate: data path; needs its own plan |
| B6 | Clear exits and messages: `review_package.py assess` exits 0 for BLOCKED and FAIL, `check` does not name the search guide, `kit.py rollback` prints no project rows | task records T61, T62 | the first one: that command as evidence under rules/assurance.md "Check the verdict" | cheap; the review helper is frozen by hash and needs a deliberate update |
| B7 | Steadier bootstrap tests (two parallel parts may take the same port; suspected, not proven) | task records T50, T61 | quicker landing of every setup change | cheap |
| B8 | Clean-up on the owner's machine: about 60 finished worktrees, 24 GB of trial folders, old scanner data | task records T50 to T65 | disk, a readable worktree list | irreversible for folders; each needs a look and the owner's word; the folder with the way back of the server update stays |
| B9 | One failed capacity measurement in the live server log ("unresolved or corrupt accounting"), recovered in half a second, none in the 12 hours after | live log of 2027-01-01 | certainty that it was harmless | read only |
| B10 | Shared ledger for the drain intent and schema writers | task record T45 | a shorter list of storage limits | expensive: data path and start-up |
| B11 | Check lists: two projects whose format check fails | task record T51 | usable check lists there | cheap; their trees had work in progress |
| B12 | Manifest text and version describe the November release | briefing §6 "Release text lags" | an honest package description, a tag to install from | text cheap; a published tag is hard to take back |
| B13 | Stale dashboard cards, 4 of 8 | briefing §6 | a trustworthy overview | cheap; refreshed only by work in those projects |
| B14 | Scanner on Linux and amd64 | task record T50 | evidence for the second platform | cheap; best together with B3 |

Not now: B10 (nothing waits for it, expensive to undo), B13 (solved by work in those projects).

Filtered out as already answered: a verification package (T64: a trial did not support it; its record names when to reopen it);
shorter mutation evidence (T65: made reports longer); receipts limit, recovery tests and wording leftovers of the first setup
phase (no practical effect).

## Owner decisions

| Question | Options and cost | Recommendation |
|---|---|---|
| D1. Where do the archive copies live? | (a) encrypted external disk: buy or connect one; (b) this disk: no protection against its failure | (a); until then (b). Three unencrypted sets lie on the same disk as the archive; after B1 the two older ones can go |
| D2. What happens to the 122 old undelivered turns in the folder of the former archive? | (a) look at them and deliver what the archive lacks; (b) leave them; (c) delete | (a) as a small read-only look first: nobody has checked whether the archive already holds them |
| D3. Publish a new release (B12)? | (a) correct the text only; (b) text, version and tag; (c) wait | (a) now, (b) after B3 |
| D4. Vulnerable libraries reported in connected projects (scan of 2026-12-31, use not checked)? | (a) update them in each project as its own task; (b) triage first; (c) leave | (a) for the two high-severity advisories of a WebSocket library, (b) for the rest |

## Next move

**B1 — restore the newest backup of the live archive into a separate trial archive and compare every record.**
Three sets exist and their checksums are right, but none of them was ever restored. The restore command worked on a set made on
the day of the switch and on synthetic archives. From 6 January the stopped old archive may be deleted, and that step cannot be
undone; before it, one of these sets should be proven to come back. It needs the owner's word, a few gigabytes, and the
removal of the trial copy at the end.

Why not the others:
- **B3** is the largest open step, but the second machine had no power when last asked (29 December).
- **B6** is small and useful, but nothing waits for it. It is the natural second move.
- **B5** matters when a second archive needs an update; until B3 there is only one, and it is up to date.

Goes to: a short operations checklist (trial names, owner's OK, restore, comparison, removal).

## Done since the last agenda

- First live backup, two more sets since → former A1, T56.
- Search reaches the newest turns and finds names inside paths, also on the live server → former A5, T61 (ab542d1, 6262c87).
- Faults of setup, check and workers → former A7, T60 (8f7db3e).
- Assurance principles, closing check, staged bug audit → T62, T63 (625783e).
- A missing record alone no longer holds a review → T65 (83ac89d).
- A property check passes only on a real verdict; archive tests for restore limits and a cut journal → T64 (c3089c8).
