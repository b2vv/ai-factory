# Easier routes — pricing what a plan could drop

A plan gains weight on the way to approval. A requirement is fixed before its cost is visible, a guard is added for a
rare failure, and a review finding adds a case and a test. Every one of those steps asks what could break. This pass
asks what could go, and what each removal would cost.

It is not a defect hunt. It does not judge whether the plan is sound; the five lenses do that. It prices and never
decides.

## When it runs

One fresh agent with clean context, once before the first critique round, and again only when a material change adds
weight. It gets the same material as the lenses (§1 of the skill) plus the code the plan touches and the code next to
it: the cheapest route is often something the plan builds that the code already has. It writes its own working file
under the [stream-to-file rule](../../../../rules/agent-stream-to-file.md) and is counted apart from the lenses (skill §2).

## What stays fixed

Two things bind every route:

- the repository's own rules (instructions, standards, accepted ADRs): a route never trades one away;
- the outcome: what a user ends up able to do, taken from the accepted request or acceptance, else from the plan's
  goals or problem statement. Write it at the top of the routes file as `outcome held fixed: <one line>`.

Everything else is open, including constraints and invariants listed among the goals, mechanisms, guards and fixes that
came out of earlier review. Who decided a line does not make it fixed.

## Two kinds of route

- `within` — every line of the plan and the request that says what will hold still holds; only the way there changes.
- `relaxes` — such a line gets weaker or is crossed: a promise, a requirement, a constraint, a non-goal the route builds
  on, or a deferred item it blocks. Quote the line. Report these as readily as `within` routes: this is how the owner of
  a requirement learns its price.

The outcome itself is priced only when one of several outcomes carries about half the plan; report it once, as
`relaxes`.

## Where weight tends to hide

Hints, not a checklist:

- a decision that exists to repair what another decision broke (price the cause and its repairs together);
- a requirement wider than its stated reason ("every existing X" when the reason covers only new ones);
- a new state, flag, id, endpoint, table or term where the code already has an equivalent;
- a simpler alternative the plan rejected for a reason that no longer holds;
- work done ahead of need: copying, checking or migrating when a thing is saved or mentioned, where the first real use
  would do;
- protection against a rare failure, or one the user causes knowingly and sees at once;
- two paths to one result: fast path plus fallback, eager beside lazy, a retry around a failure the caller handles;
- an invariant no goal needs.

## Pricing a route

Each route has five fields:

- **Route** — one sentence: what to cut, or what to do instead.
- **Removes** — everything that leaves with it (decisions, states, calls, migrations, failure cases, tests, rollout
  steps), with plan sections cited; follow the chain to whatever exists only to serve the removed part. Anything small
  the route adds goes here as `adds:`.
- **Gives up** — one scenario that gets worse: who does what and what happens. Then how often you expect it and what
  that estimate rests on (the plan's numbers, the code, or a guess labelled as a guess), and whether and how the person
  recovers.
- **Kind** — `within`, or `relaxes:` with the quoted line.
- **Saving** — `small` (a guard, a case, a test), `medium` (a mechanism inside a decision) or `large` (a decision's
  machinery, or a commitment hard to take back: a migration, a wire contract, something users see).

## Rules

- **No loss, no route.** A route that names nothing given up is not understood yet. The only exception is dead weight:
  a mechanism that is unreachable or duplicates another; prove which, with evidence.
- Honest both ways: do not shrink the loss to sell the route, and do not pad it with failures you cannot describe as a
  scenario with a frequency.
- Every claim about the code carries `file:line`. "The code already has this" without a line is not a route.
- A route removes clearly more than it adds; one that adds as much as it removes is a redesign, so leave it out. A route
  cheaper than its own spot-check (one test, one log line, a wording) is not a route.
- When two routes depend on each other or one makes another moot, say so in both.
- A route the plan's record already shows as declined is not raised again unless it now removes more than recorded;
  say what is new.
- A plan that already takes the short way gets `routes: 0`. Inventing routes to look useful breaks the pass.
- Do not summarize or praise the plan. A defect seen in passing gets at most one line under `Seen in passing`; the
  lenses own defects.

## Output and use

Read-only: edit no repository file. Write one routes file: the outcome held fixed, then at most eight numbered routes,
largest saving first, each as route · removes · gives up · kind · saving. The last line, and the whole hand-back, is
`routes: N (L large; R relaxes)` or `routes: 0`, plus the file path.

The author reads the file raw and records each route as taken or declined with the reason in the plan's record, so the
next pass does not offer it again. A route the author takes goes into the plan before the first lens round. A
`relaxes` route goes back to the owner as an option with its price; the author never takes it alone.
