Read before writing the handoff or ending the session.

# What belongs in the existing record?

| Field | Sufficient content |
|---|---|
| Goal and scope | What must change, file/behavior boundaries, what is outside the task |
| Authoritative sources | Exact paths to instructions, plan, ADRs and selected skills; record owners |
| Tree state | Repository/checkout/branch, commit SHA, staged/unstaged/untracked state in scope; what has been done and by whom |
| Decisions | What was accepted and by whom, rejected alternatives and rationale; open questions separately |
| Checks | Command/scenario, revision or dirty state, result and evidence path; what was not run |
| Blockers | Specific reason, impact, required access/decision; no secrets |
| Next step | One specific action, executor and completion criterion |

## What does the recipient need?

The recipient first reads these artifacts and checks tree currency, rather than repeating all reconnaissance. A new reviewer receives the contract and evidence without the author's chat history; raw findings remain accessible. Parallel executors have separate journals and write boundaries. After a failure, read the journal first; no response is not success. When scope/decisions change, update the contract through its owner; when code changes after PASS, repeat affected checks.
