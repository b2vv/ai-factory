---
Status: Accepted
Date: 2026-12-12
---

# Map project rule roles

Map the project's `adr` and `rules` directories at connection time using
repository-relative paths confined to the repository. Agents read the mapped
sources before work and ask the owner when a needed role is unmapped.

Known path-validation limitations include dangling symlink ancestors and
directory names containing special characters.
