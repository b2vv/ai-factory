---
Status: Accepted
Date: 2026-12-12
---

# Use .scratch for temporary files

Every connected project uses gitignored subfolders under `.scratch/` for temporary
handoffs, agent working files, reports and feature tickets. The connector adds
`/.scratch/` and reports `NEEDS_REPAIR` on update when its textual check fails.
Git's effective ignore behavior is outside that check.

At feature close, promote lasting decisions to maintained documentation and copy
the journal, plan and review to the tracked task archive. The archive preserves
the task record for a fresh clone. Remove the feature's scratch folder after
verifying publication.
