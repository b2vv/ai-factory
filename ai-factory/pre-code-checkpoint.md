# Pre-code checkpoint — one record per task, no parallel tracker

Key words: READY, BLOCKED, Small, Resume, impact, critique, snapshot, JSON.

Before the first product mutation, the operator/coder checks this block in the existing task/plan/phase record. Batch or sprint approval covers scope only; it does not mark every task READY. A brief links to the task's checkpoint record. The coder verifies the checkpoint against current inputs before implementation. Record owner, route (small/full/resume), root/HEAD and a fingerprint or explicit inventory of relevant dirty/untracked files. READY confirms prerequisites for this scope only. It authorizes no commits, deployments or other effects.

Before work, use the mapped `adr` and `rules` directories in the managed project block. Read the applicable tracked
ADRs and rule documents and list their paths in the existing task record. Local-only notes stay in their local
locations, outside the rule roles and repository.

| Required content | Evidence in the existing record |
|---|---|
| Scope and acceptance | For every route, including Small and connected projects, apply [assurance](../rules/assurance.md) if changed behavior on a reachable path can cause material harm through wrong money amounts or balances, exposed access or secrets, permanent data loss, an irreversible external effect, concurrent damage to shared state, or untrusted input reaching any of these. Check again when you find new impact. A category word alone does not count (for example, whitespace in a preview of untrusted text). [Owner request](owner-request.md) revision, existing acceptance row IDs and checkpoint evidence, observable outcome and non-goals. List use routes from actual entry points with search evidence and reconcile them with the requested surfaces and promises. For each applicable promise × route pair in a full or compact plan, explain how the promise holds and give a realistic example outside the kit's own happy path with concrete input, observable result and break attempt or an existing check ID. Unknown requirements are not inferred from existing code. For plans claiming set coverage, record the authorized enumeration source, observed omissions, explicit owner additions and exclusions with reasons. Leave unavailable evidence unknown and present differences as options before expanding. Only for a performance claim or optimization, give the metric, a representative workload and a measured, comparable baseline, or schedule measurement before implementation and before any decision that relies on the figure. Have the coder measure the same case before and after the optimization. |
| Proportional grilling | Gaps, assumptions, alternatives, questions and answers/decisions with their source; explicitly distinguish owner decisions from author inference. For an obvious small fix, explain briefly why no further question is needed |
| Dependencies and writers | [Task branch ownership](workflow.md#task-branches): main repository root, branch/base, one active writer; stop on foreign/unknown WIP, no implicit worktree/clone. Required predecessor outputs and current readiness; shared files/resources, owner and order/slot when needed. A batch's approval is not evidence that a predecessor is done |
| Scoped impact | Checked entrypoints/callers/contracts and tests, concrete file:line or search/query evidence, coverage limits; root/HEAD and relevant dirty/untracked fingerprint. Record resolved instruction and skill paths, native discovery or file fallback, and mapped ADR and rule sources. If the standards manifest is absent, cite the fallback basis, propose a manifest and preserve any mandatory stop. If the change spans modules or owners, name who owns the shared rule, which contract each route uses and which effect must wait for validation. For a proposed extension point, name the actual variation it isolates. A link to an existing decision is enough. Skip these design and performance details when they do not apply. |
| Planning review / defense | Record applicability under local risk thresholds, existing-session/subagent choice, required independent verdict/evidence and open findings. Full/risky plans require the independent planning gate and defense or an explicitly agreed equivalent before dependent code. Post-code review cannot substitute. |
| Readiness | READY or BLOCKED, owner, remaining required question/dependency/finding and affected scope. Unresolved required items cannot be READY; independent unaffected tasks need their own checkpoint |

**Tools are conditional; impact evidence is not.** Use suitable available tools (CRG, ttsc or another authorized source) when helpful. Graphify is optional. Never routinely run all graph tools. Verify root/revision, scope hashes, coverage and relevant untracked inputs before trusting results. Stale, unknown or null impact cannot establish safety. For unavailable, stale, disproportionate or unauthorized tools, use direct file/search analysis. Give the reason, checked callers/contracts and search limits. Back empty caller results with bounded searches. No implicit graph refresh, derived database migration or paid probe.

**Graph use.** Before relying on a graph or making a call that could migrate data, cite the verified route and scope under the [graph runtime contract](crg.md#skill-runtime-contract). For mutation, record the registration or refresh checklist with permission, backup, exclusive window and post-check; use files if the route, scope or applicable checklist cannot be verified.

**Small:** The same content can fit a few sentences. For small work, keep the request in a few lines in this record and record `reader: N/A` with the reason. A compact plan can keep its pairs inline. A sound local scope reason can make additional grilling/plan lenses N/A; existing stronger gates remain. Do not add four documents or invent questions to fill a template.

**Resume:** Cite the checkpoint. Compare current scope/HEAD/dirty inputs and revalidate affected questions, dependencies, impact and gates. Unchanged finished handoffs stay closed. Never invent historical grilling or backfill PASS.

Follow the selected skill’s contract for [grilling](../skills/plan/grilling/SKILL.md), [plan-critique](../skills/plan/plan-critique/SKILL.md), [plan-defense](../skills/plan/plan-defense/SKILL.md). Claim `plan-critique` completion only with all five independent lenses. Author self-checks cannot qualify. Use only the authorized independent route. No implicit new reviewer, duplicate session or contact. See the [closing check](review-handoff.md#closing-check) for the sole exception to asking before launch. Exact-file reading is an instruction fallback, not proof of native invocation. Block dependent scope if required independent review is unavailable. Preserve stronger local gates, queue grilling, human QA and product gates.

## Bind critique to the plan, not to the conversation

Give the selected critic the pinned request, agreed pairs and route evidence. For every applicable
promise × route pair, the selected critic, including one using a local prompt, tries to break the
promise using its supplied example. An omitted route or a broken or unshown promise is a `decision` finding.
Apply the [review handoff](review-handoff.md#fix-round) completion rule to plan fixes, including
the final batch. A recorded author check when independent review is justifiably N/A still covers all pairs.
During writing, all pairs stay pending on a partial return. Resume once from the working file
with one bounded retry; if still incomplete, block for the owner.

For [bounded slices](feature-lifecycle.md#whole-design-bounded-slices-one-acceptance), bind the current design/roadmap pointer, selected slice, predecessor outputs and exclusions to the task's checkpoint. A cold-plan check reads only the pinned plan and cited evidence, not the author's conversation. It supplements the selected independent gate and does not replace its required lenses.

Before dependent implementation, critique the plan and record known facts, assumptions, open decisions and exclusions in the task's checkpoint. Keep implementation review separate.

Use the selected versioned local critic prompt or [generic plan critic](../prompts/plan-critic.md). Record prompt path/version/hash and pinned release, critic reference, plan path/version/SHA-256, target root/HEAD and relevant dirty/untracked hashes. Bind required planning verdicts to stage, prompt, plan and target snapshot. Keep raw findings or a durable pointer, each disposition with evidence, verdict and exact scope. Open blockers invalidate ACCEPTED. If prompt instructions change, check applicability. Prior verdicts do not automatically transfer.

Any change to **acceptance, scope, contracts, dependencies, an architecture decision, risk or test strategy** is a material change. Re-critique the affected plan scope before code. Revalidate dependent consumers. Never invalidate tasks solely for sharing a sprint. Revalidate affected evidence for code/snapshot changes without decision changes. For spelling/layout alone, compare the delta, record unchanged decisions and rebind the verdict to the exact new plan/snapshot without claiming fresh critique. Keep blockers visible on every route. Carry-forward names who rebound the verdict, the reason and the evidence; it is not allowed for a material change. A note cannot replace required critique after decision changes.

Record each executed check as command + exit code + PASS/FAIL + artifact + exact HEAD and dirty scope. Planned commands are not execution evidence. Unrun required checks remain BLOCKED/NOT_TESTED, with no invented exit code. Preserve explicitly unaffected evidence on resume; state who verified the rebinding and why. An old HEAD-only PASS never covers new dirty bytes automatically.

## Optional declaration validator

Markdown suffices unless the local task selects JSON. Record the same facts once in either format. The operator must collect and verify current evidence. Neither format nor validation proves facts, applicability, reviewer independence, native discovery or compliance.

| When | Required reading |
|---|---|
| JSON selected | Read [validator commands and limits](reference/pre-code-checkpoint/validator.md) before validation. Run the check and withhold READY for missing impact, unresolved required questions/dependencies, stale snapshot declarations or missing independent evidence. RECRITIQUE/BLOCKED return a nonzero exit. REAFFIRM/REVALIDATE require evidence before READY. |
| Checking a numbered task index | Read [validator commands and limits](reference/pre-code-checkpoint/validator.md); the `index` check is optional and advisory. |
