---
title: "Model roles and vendor bindings"
reviewed: 2026-12-12
---

[Entry](../docs/legacy/ai-factory-plan-entry.md) · [Workflow](workflow.md) · [CRG](crg.md)

# Model roles

| Role | May do | Default tier, effort |
|---|---|---|
| orchestrator | Dispatch, integrate results and maintain task records. Code, commits, moves, audits and reviews are outside this role's write scope. | deep, medium |
| author | Write briefs and specs. | deep, high |
| reviewer | Critique, run review lenses, review code or inspect. Write only the review report. | deep, high (frontier for the hardest architecture) |
| coder | Implement and check the authorized file set. Parallel coders use disjoint file sets. | balanced, medium (deep by risk) |
| helper | Search, map files and extract log facts read-only. | fast, low |
| mechanical | Perform authorized commits, pushes, moves, renames and record maintenance. | fast, medium |

Split mixed work along these rights. Task authorization governs changes and commits.
Preserve project capability floors and the [independence contract](../rules/multi-model-roles.md#3-independence-rule).
The same model can author and review in independent contexts. Cross-model review is optional.

## Bindings and level of confirmation

Read `kit.py vendor show --role <role> --root <kit>` before dispatch. Without
`--role`, `show` reports all six roles. `CONFIGURED` means the file supplies a
valid candidate. Confirm the model and mapped effort against the exact host and
session catalog and separately account for entitlement and budget. An unavailable
or unconfirmed combination on the target host is **UNBOUND**. Record the actual
host, model and effort when confirmed. The [preflight schema](../docs/onboarding-helper.md)
validates supplied declarations. Runtime confirmation requires evidence from the host.
The command makes no model API calls.

For reviewers, record dated host evidence, clean context, the scoped packet and the gate before dispatch. If isolation fails, preserve the evidence and reopen that gate with a clean reviewer.

### Global setup

Use the absolute path of the managed kit as `<kit>`.

```text
kit.py vendor add --root <kit> --name claude --host claude-code --from-example claude --apply
kit.py vendor add --root <kit> --name codex --host codex-cli --from-example codex --apply
kit.py vendor add --root <kit> --name antigravity --host antigravity --from-example antigravity --apply
kit.py vendor add --root <kit> --name custom --host other --tier fast=custom-model --apply
kit.py vendor update --root <kit> --name claude --tier balanced=sonnet --apply
kit.py vendor assign --root <kit> --role coder=codex:balanced,claude:deep:medium --fallback ask --apply
kit.py vendor assign --root <kit> --role reviewer=antigravity:frontier:xhigh --apply
kit.py vendor show --root <kit> --role coder
```

Writes are dry runs by default. `--apply` writes the private file
`<kit>/.ai-factory-state/model-routing.json` at mode 0600, replacing
`model-routing.json.bak` with the previous bytes when a file exists. Both files
remain outside the release inventory and install, update and rollback leave them alone.
A concurrent kit writer returns `busy, retry`. Routing is global to the kit.
Project capability floors belong to the project's rules.

An example fills its profile's tiers on add. Repeat `--tier TIER=MODEL` to
override selected tiers, or to supply models for a new vendor. To change the
host with `update --host`, supply a model for the new host with `--tier TIER=MODEL`
for each existing tier. The switch resets host-specific effort, launch and source
metadata. Each mutation validates all profiles and assignments before writing.
To retire a vendor, reassign its roles before removing its profile from the
private file.

### Profile format

Each [example profile](vendors/) is a JSON object. The private file has
`schema_version: 1` and two objects, `vendors` and `roles`. The CLI uses
`--name` as the key for the vendor profile. A role entry contains `fallback`
and a `candidates` array in preference order, each with `vendor`, `tier`
and optional `effort`.

| Profile field | Meaning |
|---|---|
| `host` | `claude-code`, `codex-cli`, `antigravity` or `other`. |
| `tiers` | Map any of `fast`, `balanced`, `deep` and `frontier` to model names. Supply at least one. Use stable family aliases where supported and dated model IDs or names elsewhere. |
| `efforts` | List of effort values accepted by the vendor. An explicit `other` profile starts with the neutral values. |
| `effort_map` | Map supported neutral values (`low`, `medium`, `high`, `xhigh`, `max`) to vendor values. For example, the Antigravity profile maps `xhigh` and `max` to `Extra`. |
| `launch_template` | Optional argument array containing `<model>` and `<effort>` placeholders. |
| `application`, `verified_date`, `sources`, `recommended_efforts` | Optional descriptive metadata. The dated examples describe the setup surfaces and cite vendor sources. Recommendations are advisory. |

A tier selects a model. The effort comes from the assignment when supplied, or
from the role default. `show` maps neutral efforts and prints the vendor value.
A vendor-native effort such as Codex `ultra` can be given directly. Validate
support for the specific model on the target host.

### Route and fallback at launch

Derive the route from the target host and current host. For a same-host candidate,
use the native subagent surface and explicitly set model and effort. Use Claude
Code frontmatter or per-call fields, Codex agent TOML or the supported per-call
settings, and the Antigravity selector or supported SDK. A host resolves its own
family aliases.

For a different host with a launch template, substitute the validated model
and effort as arguments and use a self-contained brief and working file.
The Codex example is `codex exec -m <model> -c model_reasoning_effort=<effort>`
with stdin closed. When the target profile has no template, prepare the brief
and ask the owner to start the session. The file stores candidates and fallback
policy. Launching is the job of the dispatching executor.

For every coder brief (initial, ticket, fix round or retry on any host), the
dispatcher supplies the resolved managed-kit path to [prompts/coder.md](../prompts/coder.md),
version 3, requires the coder to read it, and names where to return its R1–R10 and D1–D7
result block. Put the complete block from the current delta in the reviewer's
package. Return a missing or incomplete block to the writer before completion.

For an implementer wave, link the ledger's [status protocol](../rules/subagent-orchestration-ledger.md#2-implementer-status-protocol-4-codes--controller-response) and [brief-file handoff](../rules/subagent-orchestration-ledger.md#3-brief-file-handoff-artifacts-as-files-not-inline-text), name the bounded result path, and require DONE, DONE_WITH_CONCERNS, NEEDS_CONTEXT or BLOCKED. The controller reads the bounded result instead of the transcript and records the controller disposition, supplying input for NEEDS_CONTEXT and assessing BLOCKED before any retry; reviewers retain their own verdict format.

`show` reports each candidate's validation status in assignment order and the
first candidate's status at role level. Missing or corrupt state, a routing file
whose mode differs from 0600, a role without an assignment, an unknown vendor,
an unavailable tier or an invalid effort yields **UNBOUND** with a reason.
With `next`, the owner has authorized trying
the next candidate in the stored order. Record the fallback taken. With `ask`
(the default), propose the fallback and get the owner's decision first.

If the role remains UNBOUND at launch, state the reason in the task record and
brief. Use the role's default tier on the current host if the host can select it,
or use the current model. Record the actual binding and the unresolved owner
binding separately. Preserve the capability floor and review gate. An unavailable
adequate reviewer leaves the affected gate BLOCKED.

## Work limits

- Helper: one narrow task; up to 5 targeted search/tool steps and roughly 800 tokens of summary. After one refined retry, hand off findings and the blocker. These limits are a starting budget, not a criterion of truth.
- Coder: no more than two fixes of one failing check without new evidence/a hypothesis. Next, provide a short Escalation package; do not repeat the same expensive full gate without a reason.
- Reviewer: follow the [review fix round](review-handoff.md#fix-round). Update the contract after a scope/decision change. Empty/null/timeout ≠ clean: one justified retry, then BLOCKED.
- Context: pass the contract, exact files/lines, diff and results; not the entire chat, repository archive or full graph dump. Handoff guideline ≤1500 tokens plus links; split a large scope before dispatch. Do not shorten evidence merely to fit the limit.
- After two cycles without progress or before compaction, record the journal and a specific next step. Do not guess money/quotas; there is no automatic cost routing.

See [checkpoint and reset offer](task-continuation.md#checkpoint-and-reset-offer).

## CRG and minimal handoff

Before graph-assisted work: [CRG freshness/coverage](crg.md). For stale/missing/untracked scope, do not conclude “no callers”, “dead code”, “zero impact”; switch to `rg`, current files, language tools and tests. Model size/cost does not fix stale context.

In the existing plan/journal record: role + actual model/effort/host; goal/acceptance and boundaries; repo/root/branch/HEAD + dirty/untracked scope; authoritative instructions; CRG status and exact queries/limits; changed files; commands/results PASS/FAIL/BLOCKED/N/A; decision/blocker; next executor and one action. The reviewer receives these artifacts without the author's chat history. No new mandatory journal is needed.

## Evidence of availability

Keep a secret-free catalog/session reference and date in the current task record. Config/cache may be considered only as the corresponding source type, without reading credentials or calling an old cache the current catalog. Discovery, entitlement, budget and invocation require separate evidence.
