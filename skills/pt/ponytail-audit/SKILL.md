---
name: ponytail-audit
description: "ponytail-review for the whole repository tree instead of a diff: a ranked list of what to delete, simplify or replace with stdlib/native capabilities, largest cut first, ending with `net: -N lines, -M deps possible`. Findings only, no edits; correctness, security and performance are out of scope. Use for a one-off bloat audit, or when asked what can be removed from the repository, where the bloat is or whether it is overcomplicated. Triggers: \"audit for over-engineering\", /ponytail-audit."
---

ponytail-review, repo-wide. Scan the whole tree instead of a diff. Rank
findings biggest cut first.

## Tags

Same as ponytail-review:

- `delete:` dead code, unused flexibility, speculative feature. Replacement: nothing.
- `stdlib:` hand-rolled thing the standard library ships. Name the function.
- `native:` dependency or code doing what the platform already does. Name the feature.
- `yagni:` abstraction with one implementation unless a test needs that seam, config nobody sets, layer with one caller.
- `shrink:` same logic, fewer lines. Show the shorter form.

## Hunt

Deps the stdlib or platform already ships, single-implementation interfaces unless a test needs that seam,
factories with one product, wrappers that only delegate, files exporting one
thing, dead flags and config, hand-rolled stdlib.

## Output

One line per finding, ranked: `<tag> <what to cut>. <replacement>. [path]`.
End with `net: -<N> lines, -<M> deps possible.` Nothing to cut: `Lean already. Ship.`

## Boundaries

Scope: over-engineering and complexity only. Correctness bugs, security holes,
and performance are explicitly out of scope. Route them to a normal review
pass. Lists findings, applies nothing. One-shot.
"stop ponytail-audit" or "normal mode" to revert.
