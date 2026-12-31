Read before choosing a skill for a project gap, interview or architecture review.

# Which skill fits the task?

| Trigger | Where to turn | Owner / expected result |
|---|---|---|
| Unknown setup state | [repo-bootstrap](../../../skills/utils/repo-bootstrap/SKILL.md), check only | The agent provides an inventory; the user approves necessary changes |
| Product understanding is needed / the briefing is stale | [cto-research](../../../skills/plan/cto-research/SKILL.md) | Update the existing briefing, not contractual instructions; base + dirty state + sources |
| The next work needs to be selected | [cto-agenda](../../../skills/plan/cto-agenda/SKILL.md) | A reasoned candidate; product decisions remain with the user |
| Substantial implementation without an appropriate local process | [spec-flow](../../../skills/deliver/spec-flow/SKILL.md); acceptance-spec, plan-critique, plan-defense at its stages | Agreed plan and criteria; GATE 2: critique + defense + constitution; independent verdict |
| Language review/testing questions in the current task | [Selective language references](../../../skills/arch/code-review/references/languages/index.md): Java, TS, PHP, Python, Rust, Go, C, C++, Shell, SQL; frameworks only for the actual stack | The existing TDD/review core stays unchanged; selected paths, applicability and versions go in the existing task record. For TS, the new reference explicitly states the historical boundary of the old Pocock rule; native activation NOT_TESTED |
| UI | [design-pass](../../../skills/design-pass/SKILL.md) and [UI criteria](../../workflow.md#ui) | Actual rendering, interaction, fixes, rechecking |
| A new lasting decision / change to an old one | Local ADR rules; if absent, propose [four-gate criteria](../../repo-evidence.md#adr-gates) | The agent drafts unless local rules assign drafting elsewhere. The owner accepts, tightens or rejects the draft after final review. |
| A fact in an existing ADR is stale | The local currency/supersession rule | Separate a fact from a decision change, verify code and links; do not mechanically create an ADR |
| Find unknown bugs across a project or a large part | [bug-audit](../../../skills/bug-audit/SKILL.md) | Read-only search with findings and unread areas |
| Task completion | [closing check](../../review-handoff.md#closing-check) and local review/report; [ship-report](../../../skills/ship/ship-report/SKILL.md) if needed | Scenarios, verdict, evidence and limitations in the existing artifact |
| A requested post-deploy check | [post-deploy-check](../../../skills/ship/post-deploy-check/SKILL.md) | Build identity, key scenarios, additions to the same report |
| A project with its own local work protocol | [Local routes and differences](../../repo-evidence.md#repo-skills) | Do not replace them with global spec-flow; a human reviewer may be the selected local executor |

## Selecting an interview and architecture check

| Situation | Route | Output and gate |
|---|---|---|
| Unknown or stale facts | Bounded reading of docs/code | Source references and remaining questions; reading alone is not domain modeling |
| An interview without a domain model change | [grilling](../../../skills/plan/grilling/SKILL.md); [grill-me](../../../skills/plan/grill-me/SKILL.md) only when the wrapper is explicitly selected | One interview, decisions/frontier and confirmation of shared understanding before dependent actions |
| New terms or a domain model change | Explicitly selected [grill-with-docs](../../../skills/plan/grill-with-docs/SKILL.md): grilling + [domain-modeling](../../../skills/arch/domain-modeling/SKILL.md) | An actual glossary update for resolved terms; ADR under the selected contract, without repeated grilling |
| Structural architectural impact | [pattern-architecture-review](../../../skills/pattern-architecture-review/SKILL.md) when applicable | Boundaries, alternatives and findings with evidence; not a requirement to introduce a pattern |
| An obvious small change | The current small checkpoint | Justified N/A for unnecessary interview/architecture review; stronger local gates remain |
| Resume | The existing checkpoint and evidence | Recheck only changed inputs/decisions; unchanged verdicts remain valid within their scope |

## Invocation and tool availability

- Codex CLI: `$name` or selection via `/skills`; Claude Code: `/name`. For example, `$design-pass` / `/design-pass`.
- `disable-model-invocation` is Claude metadata; do not transfer its semantics to another agent without verification. Harness commands, `Agent`, `Workflow`, MCP and specific models are not guaranteed.
