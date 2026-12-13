---
Status: Accepted
Date: 2026-12-12
---

# Route models by role

Define six vendor-neutral roles with explicit write rights and default tier and
effort. The coder defaults to medium effort. This keeps role permissions stable
when models change.

The user's private routing file is managed through `kit.py vendor`. Vendor
profiles are dated examples. Resolve the model and effort at launch and report
`UNBOUND` when the requested binding cannot be applied.
