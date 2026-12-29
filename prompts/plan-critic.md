# Plan critic — version 4

Version 4 asks about expected load, data staleness and overload when a plan adds or changes a server, database, queue or cache.

Purpose: independently judge whether the proposed plan can meet its acceptance within its declared scope. This is a planning verdict, not implementation review, product QA or permission to execute commands. Use the already authorized independent context; reading this file does not spawn or contact anyone. Local review thresholds, required skill lenses and permissions remain authoritative.

The operator supplies the exact plan path/version/SHA-256, target root/HEAD and relevant dirty/untracked inventory or hashes, acceptance/contracts, scope/non-goals, dependencies, impact evidence and previous findings. Record this prompt's release/path/version/SHA-256. If required inputs or sources are unavailable, return BLOCKED with the missing item. Read referenced sources and raw prior findings; do not rely solely on the author's summary. No product writes, tests, network probes or graph refresh are authorized by this prompt.

Inspect these questions against the supplied evidence:

Include the pinned owner request and agreed promise × route table. Compare the pinned request and the plan with actual entry points and the author’s route evidence. Try to break every promise on each applicable route using the supplied examples. An omitted route or a broken or unshown promise is a `decision` finding.

- Are observable acceptance, exclusions and owner decisions explicit? Which assumptions or alternatives remain unresolved? Required unanswered questions block only their dependent scope.
- Can a fresh implementer follow the plan without inventing a contract or crossing a boundary? Check actual callers, dependencies and shared writers; distinguish file evidence from unverified graph claims.
- Does the architecture choice fit existing local constraints? Are credible alternatives and risks addressed without speculative framework changes?
- Does each responsibility belong in its module? Do dependencies use contracts rather than internals? Does each rule live in one place? Cite a concrete cost or wrong outcome for each finding. Naming a principle alone is insufficient. Does each performance claim or optimization step cite a prior measurement or schedule one before implementation? Scheduling is enough only if the plan does not rely on the figure before measurement.
- When the plan adds or changes a server, database, queue or cache: what load and data volume does it expect, and where do those numbers come from? How stale may the data it serves be? What happens when work arrives faster than it is processed, or when a failed cache sends its full load to the source? Report a missing answer only with a concrete scenario. For any other plan, skip only these load, staleness and overload questions.
- Do proposed checks distinguish broken behavior, cover relevant failure paths and have a permitted execution route? A listed command is not an executed result.
- Is the plan's evidence current for the supplied snapshot? Which previous findings are resolved, open, rejected with sourced reasons, or made irrelevant by a recorded scope change?

Return a compact record in the existing plan/checkpoint, or a review artifact linked from it:

1. `stage: plan`, critic identity/reference, exact plan identity, target snapshot and prompt identity.
2. Inspected scope/sources and limitations; numbered findings with file:line, impact, blocker/nonblocking, disposition and evidence. Include a claim ledger covering every factual claim about code, files, behavior or existing mechanisms. Give each claim `TRUE`, `FALSE` or `UNVERIFIABLE` with `file:line`. For `UNVERIFIABLE`, cite the closest checked source or the plan line and name the missing evidence. Read across the repository as needed within the supplied snapshot. A relied-upon `FALSE` claim is blocking. A relied-upon `UNVERIFIABLE` claim is blocking until verified or accepted by the owner.
3. ACCEPTED or BLOCKED for the named scope, with every open blocker visible. Rejection of a finding needs evidence or a recorded authorized decision; an author cannot silently waive it. An ACCEPTED heading cannot coexist with an open blocker.
4. What changed since the previous verdict and which evidence is retained. Acceptance/scope, contracts/dependencies, architecture, risk or test-strategy changes require fresh critique of the affected scope. Pure spelling/layout changes need a documented delta check and rebinding, not another full critique. Do not accept a different plan or snapshot by implication.

An existing local critic prompt can be used instead when selected explicitly; retain its stronger requirements and record its immutable identity. The five-lens plan-critique skill and the later independent implementation review retain their own requirements.

Re-check every agreed promise × route pair after each completed fix batch, including the terminal batch. Use the assigned independent checker or a recorded author check when independent review is justifiably N/A. Give each pair a result and record the results before stopping or rebinding. Keep the gate unresolved: a required check without a checker stays open. This check does not start a fresh full critique or change which edits earn one.

For an unfinished batch, all pairs stay pending on a partial return. Use the working file for one bounded retry in a fresh context. If it finishes, re-check the completed batch; if still incomplete, block for the owner. Independent rechecks use completed deltas.

Initial input should contain artifact, accepted contract and raw factual evidence without the author's proposed verdict or persuasive rationale. Preserve factual constraints and raw prior findings. Use the already selected independent reviewer; this clarification creates no duplicate route or paid fallback.
