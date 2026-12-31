# Lifecycle examples

Use these examples when you need the command for a selected skill or want to compare
a project's QA sequence with the [lifecycle](../../feature-lifecycle.md).

## Skill commands

Check discovery and the exact file under [How to invoke](../../feature-lifecycle.md#how-to-invoke)
before using a pair. The stage determines when the skill applies.

| Skill | Codex CLI | Claude Code |
|---|---|---|
| repo-bootstrap | `$repo-bootstrap` | `/repo-bootstrap` |
| grilling | `$grilling` | `/grilling` |
| acceptance-spec | `$acceptance-spec` | `/acceptance-spec` |
| cto-research | `$cto-research` | `/cto-research` |
| crg-explore-codebase | `$crg-explore-codebase` | `/crg-explore-codebase` |
| crg-debug-issue | `$crg-debug-issue` | `/crg-debug-issue` |
| spec-flow | `$spec-flow` | `/spec-flow` |
| plan-critique | `$plan-critique` | `/plan-critique` |
| plan-defense | `$plan-defense` | `/plan-defense` |
| design-pass | `$design-pass` | `/design-pass` |
| interface-review | `$interface-review` | `/interface-review` |
| tdd | `$tdd` | `/tdd` |
| crg-refactor-safely | `$crg-refactor-safely` | `/crg-refactor-safely` |
| entity-e2e-coverage | `$entity-e2e-coverage` | `/entity-e2e-coverage` |
| code-review | `$code-review` | `/code-review` |
| crg-review-changes | `$crg-review-changes` | `/crg-review-changes` |
| pattern-architecture-review | `$pattern-architecture-review` | `/pattern-architecture-review` |
| receiving-code-review | `$receiving-code-review` | `/receiving-code-review` |
| ship-report | `$ship-report` | `/ship-report` |
| handoff | `$handoff` | `/handoff` |

## Adapting to existing repositories

The rows below are example archetypes from reference projects, not a description of any particular repository.

| Repository archetype | What to preserve | Special gates |
|---|---|---|
| Local work/README with UI rules, ADRs and existing tasks | work/README, local UI/ADRs and existing tasks | A QA step before merge (for example a separate human tester), then merge/deploy and archive. Review and UI fit do not replace QA. Do not use an old conflicting direct-archive instruction to bypass the new gate; show the owner a conflict affecting the task. |
| Task-workflow rule with plan owner, worker journal, read-only reviewer and operator | The local task-workflow rule and its roles | A local review skill only if that exact skill is discovered; otherwise read the exact file. One pass without fan-out by default. A local QA convention (for example tasks → qa after merge → archive after QA); an old route without QA does not close this gate. |
| Task list with phase plans/reports and independent review briefs | The task list, current phase plans/reports, the established architecture and frontend stack | spec-flow only opt-in, without a second task system. Pending user QA does not become done. Heavy commands follow the [conditions in the lifecycle](../../feature-lifecycle.md#adapting-to-existing-repositories). |
