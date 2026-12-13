# Documentation corpus scan

Use this report-only branch before a release, after a rule-document change, when
an index changes, or when two documents begin describing one topic. Use the
[review handoff](../../../../ai-factory/review-handoff.md) to choose the helper,
root, scopes and indexes for a review.

Read the changed documents, their nearest topical neighbours and the applicable
decisions. Establish a file list and record removed or renamed paths from the diff.
For a release or index scan, follow the selected navigation paths across the corpus.

- **Duplication without a single owner.** Compare how each passage defines the rule
  and where updates belong. Cite the copies and the owner if one is established.
- **Contradictions.** Read the affected code and cite the relevant entry points and
  decisions. Describe the user-visible result of following each passage.
- **Terminology drift.** Check a term across documents that govern the same context.
  Read the applicable glossary and [context map](../../../arch/domain-modeling/GLOSSARY-FORMAT.md)
  where used. Judge context and meaning in review.
- **Broken cross-links and unreferenced documents.** Run the selected kit's
  `tools/doc_checks.py` or use matching mechanical evidence. Inspect its findings
  in the navigation context. The helper checks for unreferenced documents only
  when given at least one `--index`. Broken-link and exact repeated-prose checks
  run with or without an index.
- **Scope qualifications.** Check where all, most and this narrow or widen a claim.
  Compare with the covered paths, conditions and users in code and decisions.

For contradictions, code establishes current behaviour. Cite the accepted decision
separately and preserve its authority. Report a conflict with that decision to
its owner as implementation drift or unresolved policy.

Record the changed documents, neighbours, command and exit code, plus each semantic
finding with evidence, weight and owner where applicable. Record a semantic verdict
even when the mechanical check is clean. Missing required inputs, unavailable
checks or unverified claims stay UNRESOLVED with a reason.
