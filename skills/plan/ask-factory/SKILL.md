---
name: ask-factory
description: "Suggests which AI Factory skill or process fits the situation. A router over every skill in the kit."
disable-model-invocation: true
---

# Ask Factory

Nobody remembers every skill in the kit, so ask. Every kit skill is named below at least once; pick by the situation, not by the skill's name.

A **flow** is a path through the skills. Most paths run along one **main flow**, and two **on-ramps** merge onto it. Everything else is standalone, or a vocabulary layer that runs underneath.

## First branch: which flow?

Ask this before the main flow:

- **Repository not wired for the pipeline yet** → **`/repo-bootstrap`** (standards manifest, briefing, artifacts home, gates). Tracker and labels for the flow below → **`/setup-matt-pocock-skills`** (see Precondition).
- **Unfamiliar repository, or a substantial feature is about to be planned** → **`/cto-research`** builds the sourced briefing first. **Nothing queued, or several directions compete** → **`/cto-agenda`** picks the next move.
- **Above the manifest's pipeline threshold** (new subsystem, new slice, public API or cross-cutting change) → **`/spec-flow`**. It runs spec → gate → plan → gate → tasks → implement → verify, delegating to `/grilling`, `/acceptance-spec`, `/plan-critique`, `/plan-defense`, `/tdd`, `/code-review` and `/ship-report`. Do not run the main flow alongside it.
- At planning entry, capture the [owner request and promises](../../../ai-factory/owner-request.md) in the current task record or spec.
- **Below the threshold, or no manifest** → the main flow below.

## The main flow: idea → ship

The route most work travels. You have an idea and want it built.

1. **`/grill-with-docs`** sharpens the idea by interview. Start here whenever you are **working in a working directory**: it's stateful, retaining what it learns in `GLOSSARY.md` and ADRs. (No working directory? Use `/grill-me` instead, covered under Standalone. Both run the same `/grilling` primitive; `grill-with-docs` is the one that leaves a paper trail, which makes it the better of the two whenever a repo is there to leave it in.)
2. **Branch: can you settle every question in conversation?** If a question needs a runnable answer (state, business logic, a UI you have to see), detour through a prototype, bridged by **`/handoff`** in both directions (a prototype lives in its own directory, which is exactly what `/handoff` is for; see Phase boundaries):
   - **`/handoff`** out, then open a fresh session against that file,
   - **`/prototype`** to answer the question with throwaway code,
   - **`/handoff`** back what you learned, and reference it from the original idea thread.
3. **Branch: is this a multi-session build?**
   - **Yes** → **`/to-spec`** (turn the thread into a spec), then **`/to-tickets`** to split it into tracer-bullet tickets, each declaring its **blocking edges**. Then work the tickets one of two ways:
     - **`/implement`** per ticket. At an eligible ticket transition, follow the
       [optional reset offer](../../../ai-factory/task-continuation.md#checkpoint-and-reset-offer). The owner may stay in the same session.
       On a local tracker that's one file per ticket under `.scratch/<feature>/issues/`, worked blockers-first by hand; on a real tracker the edges become native blocking links, so any ticket whose blockers are done can be grabbed. Each ticket is self-contained, so the last one's context is disposable.
     - **`/implement-spec`** for the whole spec in one run. It reads the tickets as a **task graph**, runs implementer subagents across the ready **frontier** in parallel, and lands everything on one **integration branch**. Reach for it when you'd rather orchestrate the build than drive each ticket yourself.
   - **No** → **`/implement`** right here, in the same context window.

   Either way, the code gets built by driving **`/tdd`** (one red-green slice at a time) and closes out with **`/code-review`**, a two-axis review (Standards + Spec) of the diff. `/implement` runs both per ticket; `/implement-spec`'s implementers each drive `/tdd`, and it runs one `/code-review` over the integration branch. Reach for **`/tdd`** on its own when you just want to build a concrete behaviour test-first without a full spec, and **`/code-review`** on its own whenever you want to review a branch or PR against a fixed point.

   When the work goes up as a pull request, **`/pr`** shapes the body: the smallest visual that shows the change, before/after evidence that it works, and a one-way or two-way door call. It's model-invoked, so the agent reaches for it whenever it writes a PR.

4. **`/retro`** closes the loop. After a build, and especially one that went sideways, it looks back over the session and suggests changes to the agent's **environment**, not the code: navigation pointers, automated checks, the coding standards `/code-review` enforces, steering files, tooling. Mechanical mistakes become deterministic checks; judgement calls become coding standards. The next build then starts from a better environment.

### Context hygiene

Keep steps 1–3 in **one unbroken context window** (don't compact or clear until after `/to-tickets`) so the grilling, spec, and tickets all build on the same thinking. Each `/implement` then works from the ticket. Starting fresh is optional and the owner may stay. Run `/retro` in the session it's looking back on, before you clear; after clearing, point it at that session's log instead.

The limit on this is the **smart zone**: the part of the context window (~150k tokens on state-of-the-art models) within which the model still reasons sharply. If a session approaches it before `/to-tickets`, don't push on degraded; `/compact` at the nearest phase boundary and carry on (see Phase boundaries).

## On-ramps

A starting situation that generates work, then merges onto the main flow.

- **Bugs and requests piling up** → **`/triage`**. It moves issues through triage roles and produces agent-ready issues, which **`/implement`** later picks up.

  Triage is only for issues **you didn't create**: bug reports, incoming feature requests, anything that arrives raw. Tickets that `/to-tickets` produced are already agent-ready, so **don't triage them**.

- **Something's broken** → **`/diagnosing-bugs`**. For the hard ones: the bug that resists a first glance, the intermittent flake, the regression that crept in between two known-good states. It refuses to theorise until it has a **tight feedback loop** (one command that already goes red on *this* bug), then fixes with a regression test. Once the fix is in, run **`/retro`** in the same session to ask what would have prevented the bug; where the real finding is that there's no good seam to lock it down, that's a job for **`/improve-codebase-architecture`**.

- **A huge, foggy effort: a greenfield project or a huge feature build, too big for one session** → **`/wayfinder`**, the most cognitively demanding flow here. When the way from here to the destination isn't visible yet, it charts a **shared map** of **decision tickets** on the issue tracker and resolves them one at a time, producing **decisions, not deliverables**, until the fog is pushed back and the way is clear. Where **`/grill-with-docs`** sharpens an idea you can hold in one session, wayfinder is for the idea you can't, and it's slower and denser, so save it for exactly that, never a well-scoped feature.

  When the map clears, **it hands off, it doesn't build**: merge onto the main flow at **`/to-spec`**, which collapses the map's linked decisions into a buildable plan, then `/to-tickets` and `/implement` as usual. Looping the map straight into `/implement` skips that collapse and throws the linked detail away, so go straight to `/implement` only when the effort turned out genuinely small.

## Gates, reviews and shipping

Each answers a different question; pick by the question, not by the word "review".

- **Is the plan sound before tasks?** **`/plan-critique`** (five independent lenses), then **`/plan-defense`** (five fixed questions). **What should the user observe?** **`/acceptance-spec`**.
- **Does the diff meet standards and the spec?** **`/code-review`**. **Does a locally correct change still fit the parent plan and the right owner?** **`/step-back-review`**. **Did "done" work actually land, integrated and installed?** **`/inspector-review`**. **Is it over-engineered?** **`/ponytail-review`** (diff) or **`/ponytail-audit`** (whole tree).
- **Acting on review feedback** → **`/receiving-code-review`**. **A check fails or a change seems to weaken tests or thresholds** → **`/constraint-driven-development`**.
- **Feature done** → **`/ship-report`**; **after rollout** → **`/post-deploy-check`**.

- **`/doc-validation`** checks an existing document against code or scans a documentation corpus for drift.

## Adversarial review

User-invoked only: each costs several clean-context agents, so it runs when you ask, never on its own. Pick by what you have in hand.

- **Not sure which one** → **`/adversarial`** picks among the three below for your input, states the cost, runs the chosen one and chains modes when you ask.
- **Several ready candidates, and exactly one must win** → **`/colosseum`**: one champion per candidate, a clean judge decides each bout in both orders, with a size budget by model cost.
- **An open question with no ready answer** → **`/debate`**: advocates defend assigned positions over rounds, and a finalizer writes the outcome with dissent and open points.
- **One artifact checked against rules** (requirements, contracts, owner decisions, skill rules) → **`/court`**: cited charges, a defense per charge, and per-charge rulings by a judge.

A persisting dispute over a review finding is offered to `/court` by `/receiving-code-review`.

## Interfaces

- **Build or rework a screen** → **`/design-pass`**. It draws on **`/frontend-design`** (direction), **`/anti-slop-design`** (catalog of templated tells) and, when a screenshot or mockup is the target, **`/reference-ui-reconstruction`**.
- **Something on a screen is wrong or feels off, and the problems need finding and naming** → **`/ui-audit`**: it sweeps the screen in eight looks and returns numbered problems the owner confirms by number, or diagnoses a place the owner points at.
- **Review a screen or flow without changing it** → **`/interface-review`**, which combines `/anti-slop-design` and **`/ux-review`**. Use a single lens directly only when the user asks for that lens.
- **A measurement gap** (box fit, contrast, computed style) → **`/ui-measurements`**. **E2E coverage of entity fields** → **`/entity-e2e-coverage`**.

## Codebase health

Not feature work, just upkeep.

- **`/improve-codebase-architecture`** runs whenever you have a spare moment to keep the codebase good for agents to operate in. It surfaces **deepening opportunities**; picking one _generates an idea_ you can take into the main flow at `/grill-with-docs`. It's the survey that finds the candidates; **`/codebase-design`** (below) is the bench you design the chosen one on.
- **Navigating or tracing code through a graph** → the CRG skills: **`/crg-explore-codebase`** (architecture and modules), **`/crg-debug-issue`** (callers, callees, impact of a defect), **`/crg-refactor-safely`** (impact and rename preview before a move or removal), **`/crg-review-changes`** (affected flows of a diff); or **`/graphify-local`** when Graphify is requested. A graph result is a lead; confirm it in the current files.
- **`/pattern-architecture-review`** is a focused, read-only review for GoF pattern fit and Clean Code / Clean Architecture findings, each backed by code evidence. Use it when the user asks which pattern fits specific code; use `/improve-codebase-architecture` for a broader survey of module-deepening opportunities.

- **Simplest thing that works** → **`/ponytail`** (a working mode: YAGNI, reuse before writing). Its companions: **`/ponytail-debt`** lists the deliberate shortcuts left as `ponytail:` comments and their revisit triggers, **`/ponytail-gain`** shows the measured effect from the published benchmark, **`/ponytail-help`** is the reference card for the set.

## Repository setup and git

- **Block destructive git commands in Claude Code** → **`/git-guardrails-claude-code`**. **Formatting, typecheck and tests at commit time** → **`/setup-pre-commit`**.
- **A merge or rebase stopped on conflicts** → **`/resolving-merge-conflicts`**. **Writing a PR body** → **`/pr`** (see the main flow).

## Vocabulary underneath

Two model-invoked references that run *beneath* the other skills, each the single source of truth for its vocabulary. Reach for them directly when the **words**, not the process, are the problem; or let the skills above pull them in.

- **`/domain-modeling`**: sharpen the project's *domain* language: challenge a fuzzy term, resolve an overloaded word ("account" doing three jobs), record a hard-to-reverse decision as an ADR. It's the active discipline `/grill-with-docs` drives to keep `GLOSSARY.md` a clean glossary.
- **`/codebase-design`** is the deep-module vocabulary (module, interface, depth, seam, adapter, leverage, locality) for designing a module's *shape*: a lot of behaviour behind a small interface at a clean seam. `/tdd` and `/improve-codebase-architecture` both speak it.

## Phase boundaries

A **phase** is a chunk of work inside a session: the grilling, the implementation, the QA. At the **boundary** between two of them you have five options, and picking between them is the fuzziest decision in this whole map:

- **Continue**: stay put. Costs nothing, loses nothing.
- **`/clear`**: empty the window, when nothing here matters to what's next.
- **`/handoff`** writes a portable markdown file under `.scratch/handoff/`, outside Git. Narrow: only for a **new harness**, a **new directory**, a **colleague**, or forking a side task **mid-phase**. What it buys is portability.
- **Subagent**: send a tightly-scoped task to its own window and get a report back.
- **`/compact`** compresses this context and seeds a fresh session with it. The **default**, at the bottom of the tree rather than the first reach.

Read [PHASE-BOUNDARIES.md](PHASE-BOUNDARIES.md) for the ordered tree: the five questions, the reasoning behind each branch, and why the primary-source cost makes **Continue** the one to rule out first. Make the decision **at** a boundary; mid-phase, continue or split the rest into subagents.

## Standalone

Off the main flow entirely.

- **`/grill-me`**: the same relentless interview as `/grill-with-docs`, but **stateless**: it saves nothing locally and builds no `GLOSSARY.md`. Reach for it when you are **not working in a working directory** (sharpening a plan, a design, a piece of writing, anything with no repo under it). If you are in a working directory, use `/grill-with-docs` instead: it runs the same interview and leaves a paper trail, so it is strictly the better one.
- **`/grilling`** asks one question at a time and keeps the frontier visible. Facts are the agent's job and decisions are yours. `/grill-me` and `/grill-with-docs` are the two named ways in, and `/triage`, `/wayfinder` and `/improve-codebase-architecture` all run it internally. Reach for it directly only when you want the interview with no wrapper around it.
- **`/prototype`** is a small, throwaway program that answers one design question: does this state model feel right, or what should this UI look like. Throwaway is a constraint on how the code is written, not a promise to destroy it: the answer folds into the real code, and the prototype itself is kept as a **primary source** on a `prototype/<name>` branch out of main, pointed at from the implementation issue. It's the detour in step 2 of the main flow, but reach for it any time a design question is hard to settle on paper.
- **`/research`**: delegate reading legwork to a **background agent**: it investigates a question against **primary sources**, then leaves a cited Markdown file in the repo. Keep working while it reads. The file it produces is something to take *into* the main flow at `/grill-with-docs`, since research feeds the thinking rather than replacing it.
- **`/to-questionnaire`** comes in when the thing blocking you isn't in your head or the codebase but in **someone else's**, and it writes them a questionnaire to fill in. It's the inverse of `/grill-me`: instead of interviewing you about the subject, it interviews you about the **send** (who it's going to, what you need back) and aims the questions at the gap. What comes back is material for `/grill-with-docs` or `/to-spec`.
- **`/wizard`** is for the steps only a **human** can take: provisioning infrastructure, setting up credentials or CI secrets, clicking through an unfamiliar third-party dashboard, running a one-off migration or cutover. It generates an interactive bash script that opens each URL, captures each value, and writes it into `.env` and GitHub secrets, so the procedure stops being something you re-explain to an agent every time. Model-invoked, so the agent reaches for it the moment it hits a wall only you can pass. If the agent could just do it itself, it should; this is for where a human is genuinely in the loop.
- **`/wait-what`** is the corrective for a message that didn't land. Use it mid-conversation, inside any other skill, and the agent re-pitches what it just said with the context you were missing, in plain English, using the `GLOSSARY.md` vocabulary. It works after the fact; `/grill-with-docs` is the upfront cure, because a shared language agreed early is what stops the jargon arriving at all.
- **`/teach`**: learn a concept over multiple sessions, using the current directory as a stateful workspace.
- **`/caveman`**: an ultra-concise reply mode when you want fewer tokens and no filler.
- **`/migrate-to-shoehorn`**: move test files from `as` assertions to `@total-typescript/shoehorn`. **`/scaffold-exercises`**: generate an exercise directory structure that passes linting.
- **`/writing-for-agents`** is the reference for writing documents agents consume: skills, AGENTS.md, pointed-at docs.

## Precondition

**`/setup-matt-pocock-skills`**: run before your first engineering flow to configure the issue tracker, triage labels, and doc layout the other skills assume. Custom issue trackers also work.
