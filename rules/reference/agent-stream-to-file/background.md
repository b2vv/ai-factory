# Subagent failures and working files

Read this for the failure reports behind the [stream-to-file rule](../../agent-stream-to-file.md) and the roles most at risk.

## 1. Why — and why the existing transcript is not enough

Claude Code **already** writes each subagent's full JSONL transcript to
`<session-tmp>/tasks/<agentId>.output`. But it does not save the work for two reasons:

- **it cannot be read** — it is the entire event stream; reading it overflows the orchestrator's
  context (the harness itself warns about this);
- **it is not structured around results** — findings are mixed with tool calls.

When an agent dies on an API error, the notification contains `result` — a truncated tail such as
“Now let me append the final section”. Work the agent **has already done in its head** disappears.
One day's empirical evidence: three subagent deaths (two critique lenses + one plan defense), and
in each case `result` carried no findings.

**Second series, 2026-09-04/05** — it adds what the first did not show. Again three deaths
(the “logical gaps” lens, then the Standards axis in code review **twice in succession**), again no trail:
`result` carried “I'll read the plan…” and “I'll review the diff…”. New observations:

- **the same role died twice** — so “retry once with an adequate reviewer in a clean context (same model allowed)” is not a guarantee, and without
  a working file the second retry starts from zero just like the first;
- **failure can be transport-related rather than model-related** (“Connection lost mid-response”),
  so it correlates with neither tier nor task complexity — planning on “a strong model will not fail” is not viable;
- 🔴 **the rule existed all this time and did not work**, because nothing brought it to the
  dispatch point: it lives in `~/.agents/rules/`, skills reference it, but a direct `Agent` tool
  call bypassed it. A separate link fixed this — `~/.claude/CLAUDE.md`, loaded in **every** session
  before any skill.

**The lesson is broader than this rule:** a rule with no path to its point of application is equivalent
to no rule. If it only works when someone remembers to read it, it does not work.

## 4. Who needs this most

Roles that keep their result **in their head until the final message** lose the most:
plan critique, plan defense, review, research. An observed case: an agent delivered everything in one
message after ~870 seconds of work — a transport interruption at second 860 would have destroyed a
fully developed finding, and nobody would have known it ever existed.

Roles that write files as they work (implementation — it commits code) face less risk:
their intermediate state is already on disk.
