Read this before adding a rule or when tracing how agents receive [entry rules](../../agent-entry.md).

# How rules reach agents

## Where things live

| Directory / file | What it is |
|---|---|
| [`rules/`](../../README.md) | cross-project rules: subagent orchestration, model roles, repo standards manifest format, TS idioms |
| `skills/` | skills, the physical source for all tools; grouped into `plan/ deliver/ arch/ git/ crg/ ship/ utils/ pt/`; flat symlinks retained for backward compatibility |
| `ai-factory-plan.md` | development plan, not an operational document |

## Delivery channels

In this excerpt from [How to add a rule](../../agent-entry.md#how-to-add-a-rule),
“here” means the pre-skill section of the [entry document](../../agent-entry.md).

- must act on a direct tool call → here, in the section above;
- belongs to a pipeline stage → in the corresponding skill;
- specific to the repo → in `<repo>/AGENTS.md`.

## Agent progress (§1)

**Why this is here, not only in `rules/`:** it was there — detailed, 112 lines long, and **was not
applied**, because its only channel was skills, while agents were launched directly. The full rule,
with evidence from two series of agent deaths: [`rules/agent-stream-to-file.md`](../../agent-stream-to-file.md).

## Continuation (§3)

**Why this is here:** continuation is requested before any skill loads, so a skill cannot deliver it. Observed directly — a stale next action silently
restarted paused work on the next `/clear`. Working-file mechanics: [`rules/agent-stream-to-file.md`](../../agent-stream-to-file.md).

## Small work (§6)

**Why this is here:** the rule existed in the workflow documents, but small tasks were executed and
reported only in chat, so their history was lost.

## Dashboard (§7)

**Why this is here:** the publishing pointer lived only in the managed block, and agents in connected
projects stopped publishing for days while committing many stages, so the dashboard showed stale cards.

## Task commits (§8)

**Why this is here:** the owner wants one format across all kit projects so each task
commit leads back to its task.
