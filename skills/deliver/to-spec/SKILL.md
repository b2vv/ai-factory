---
name: to-spec
description: "Turns the current conversation into a specification (spec) and publishes it to the project's issue tracker — no interview, only synthesis of what has already been discussed."
disable-model-invocation: true
---

This skill takes the current conversation context and codebase understanding and produces a spec. Do NOT interview the user; just synthesize what you already know.

The issue tracker and triage label vocabulary should have been provided to you. If not, tell the user to run `/setup-matt-pocock-skills`.

## Process

1. Explore the repo to understand the current state of the codebase, if you haven't already. Use the project's domain glossary vocabulary throughout the spec, and respect any ADRs in the area you're touching. Account for any linked research briefing (`cto-research`) and existing-code reuse opportunities when writing the spec.

2. Sketch the seams for each behavior. For each behavior, honor required gates and agreed public seams, then choose the lightest layer that can observe the behavior. Among equally sufficient choices, prefer existing seams and fewer seams. Confirm any new seam with the user before writing tests. Extend an existing slow journey when the behavior needs that layer.

Check with the user that these seams match their expectations.

3. Write the spec using the template below, then publish it to the project issue tracker.

   Route by scale per `ai-factory/feature-lifecycle.md` Small-vs-Full:
   - **SMALL** tracker change: apply the `ready-for-agent` triage label — no need for additional triage. The short path is unchanged.
   - **FULL**-scale tracker feature: before `ready-for-agent`, it must either carry the Observable acceptance section AND pass the independent planning gate (`plan-critique` + `plan-defense`) recorded on the issue, OR explicitly delegate planning to `spec-flow` and link that result on the issue. Stamping `ready-for-agent` on a Full feature without one of these bypasses the gate and is not allowed.

<spec-template>

## Problem Statement

The problem that the user is facing, from the user's perspective.

## Solution

The solution to the problem, from the user's perspective.

## User Stories

A LONG, numbered list of user stories. Each user story should be in the format of:

1. As an <actor>, I want a <feature>, so that <benefit>

<user-story-example>
1. As a mobile bank customer, I want to see balance on my accounts, so that I can make better informed decisions about my spending
</user-story-example>

This list of user stories should be extremely extensive and cover all aspects of the feature.

## Observable acceptance

Observable acceptance scenarios in the canonical `acceptance-spec` shape — a table of scenario · precondition · user action · expected observable result · how verified. This is the authoritative acceptance definition for the spec; the User Stories above and any later entity-e2e matrix are VIEWS of it, not rival definitions. Keep it observable (what a user/test can see), not implementation detail.

## Implementation Decisions

A list of implementation decisions that were made. This can include:

- The modules that will be built/modified
- The interfaces of those modules that will be modified
- Technical clarifications from the developer
- Architectural decisions
- Schema changes
- API contracts
- Specific interactions

Do NOT include specific file paths or code snippets. They may end up being outdated very quickly.

Exception: if a prototype produced a snippet that encodes a decision more precisely than prose can (state machine, reducer, schema, type shape), inline it within the relevant decision and note briefly that it came from a prototype. Trim to the decision-rich parts, not a working demo, just the important bits.

## Testing Decisions

A list of testing decisions that were made. Include:

- A description of what makes a good test (only test external behavior, not implementation details)
- Which modules will be tested
- Prior art for the tests (i.e. similar types of tests in the codebase)

## Out of Scope

A description of the things that are out of scope for this spec.

## Further Notes

Any further notes about the feature.

</spec-template>
