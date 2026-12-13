---
name: doc-validation
description: "Validate documentation against current code. Use when checking an existing document for accuracy or scanning a documentation corpus for drift."
---

# Documentation validation

Read the [corpus scan reference](references/corpus-scan.md) only when you select
the report-only corpus branch, including when a rule-document review requires
it. Use that reference for the full corpus instructions.
The corpus helper checks for unreferenced documents only when given an explicit
`--index`.

## One document against code

Provide the document path and code root. Choose **report-only** (default) or
**apply** before checking. Report-only leaves the inputs untouched.

Pin the document and code snapshot. Once both inputs are identified, run the lanes
in parallel, using independent readers when available. If delegating, follow the
[agent progress rules](../../../rules/agent-entry.md).

- **Dead references.** Resolve paths, symbols, commands and links from the context
  in which the document uses them. Cite the definition, entry point or missing target.
- **Freshness.** Compare the document's Git history with the code it names. Read the
  relevant diff since the document last changed, including staged, unstaged and
  relevant untracked changes in the snapshot.
- **Load-bearing claims.** State an adversarial counter-claim for each claim that
  changes a reader's actions or expectations. Test both against the code and
  record TRUE, FALSE or UNVERIFIABLE with file and line evidence.
- **Scenario stress.** Choose two or three realistic tasks. For each, record where
  the document equips, points, misleads or stays silent.
- **Synthetic-task replay.** Have a cold reader follow the document for one task.
  Use a read-only walkthrough by default. Commands with effects require separate
  authorization and an isolated copy.
- **Glossary conflicts.** Compare the relevant terms with the project's glossary
  where one exists. Follow the [context map](../../arch/domain-modeling/GLOSSARY-FORMAT.md)
  where used, and check apparent conflicts within their contexts.

Code establishes current behaviour. Cite the governing accepted decision separately.
Keep accepted ADRs and owner rules authoritative. Report a conflict with a decision
to its owner as implementation drift or unresolved policy and cite both sources.

Record absent history, an unavailable cold reader or a skipped lane as UNVERIFIED
with a reason. Report each finding with its evidence, weight and consequence, and
list the lanes covered and evidence still needed.

## Apply

Edit only the selected document. Make one fix per edit and tie it to a reported finding.
**Breakglass.** If the evidence indicates the code needs fixing or a decision requires
owner authority, stop and ask the owner before proceeding. Reviewers use report-only.

Re-run the lanes on changed parts and record coverage and residuals. One apply pass,
then return the results and any remaining findings to the owner.

Use API reference generation for generating reference material, and
[writing-for-agents](../writing-for-agents/SKILL.md) for a style review.
