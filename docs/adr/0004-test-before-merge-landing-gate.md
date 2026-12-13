---
Status: Proposed
Date: 2026-12-13
---

# Test before merge is the landing gate

Code reaches the default branch only after the project's tests pass, enforced by
the project's local agent rules or a pre-merge hook. A task's archive entry is
written only after the tested code is in the default branch.

The archive checker does not parse commit SHAs from task records. The landed commit
identity comes from git, recorded at landing (`git rev-parse HEAD` right after
the merge, squash or final rebase), not from the branch tip at close.
