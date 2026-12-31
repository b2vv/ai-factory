# Architecture decision records

- [0001 · Use .scratch for temporary files](0001-scratch-for-temporary-files.md)
- [0002 · Route models by role](0002-model-routing-by-role.md)
- [0003 · Map project rule roles](0003-project-rule-roles.md)
- [0004 · Test before merge is the landing gate](0004-test-before-merge-landing-gate.md)
- [0005 · Check runs live in a local per-project store](0005-check-run-store.md)
- [0006 · Superseded by 0008 · Security checks use commit blobs and a private local store](archive/0006-scanner-inputs-and-private-store.md)
- [0007 · One repository holds separately released packages](0007-separately-released-packages.md)
- [0008 · The security scanner is one Go program with simpler rules](0008-scanner-as-one-go-program.md)
- [0009 · Use OSV-Scanner alongside Trivy](0009-second-dependency-matcher.md)

When a new decision supersedes an ADR in this repository, move the old ADR to
`archive/` and link to it from the new decision. Keep the archived number in this index.
In the archived file change only its status, the link to the new decision and relative links.
Count active and archived ADRs and Proposed drafts in task records when choosing the next number above the
highest one. Check for duplicate numbers across all three groups after each merge.
