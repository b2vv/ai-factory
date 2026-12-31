Choose the prompt for an existing checkout, an empty directory or a new machine. Read the [access limits](../../ai-assisted-onboarding.md#2-prerequisites-and-private-access) before using it.

<a id="existing-project"></a>
## 4. Existing project — copy-ready AI prompt

Replace the angle-bracket fields. The prompt starts safe planning; it does not grant blanket apply/install permission:

```text
Connect AI Factory to the existing <PROJECT_ROOT> without changing the stack, architecture or product.
Trusted complete source: <FACTORY_SOURCE + COMMIT/DIGEST>; managed destination: <FACTORY_TARGET>;
evidence root: <EVIDENCE>; current reviewer: <REFERENCE or UNRESOLVED>.
Read README, docs/guides/ai-assisted-onboarding.md and ai-factory/onboarding.md.
Start read-only: source/provenance/scripts, AGENTS/CLAUDE, local skills, tasks/ADRs/gates,
HEAD/index/dirty ownership and actual host versions/discovery. Do not read secrets/session logs.
Verify the release; create a kit plan (do not invent --dry-run), manifest/preflight and minimal adapter diff.
Show exact targets, selected components/skill mappings, side effects, conflicts, backups,
checks and rollback. Preserve existing global skills/symlinks. For shared links, use `setup`
(New machine) only if the owner also wants it to install the archive, hooks and worker.
Review host mapping separately; exact-file fallback is acceptable.
After explicit permission, apply only the agreed package plan/adapter delta; do not install/run runtime tools,
graph DB, hooks/MCP/models/permissions, dependencies or product tests.
Task branch in the main repo only with an agreed writer and WIP; foreign/unknown WIP → STOP,
no stash/reset/commit and no worktree/clone fallback. Keep the current reviewer; no duplication/contact without permission.
Check hashes/links, repeat NOOP; native invocation only through a separately authorized harmless probe.
Return applied/blocked/not-tested, raw commands/exits/snapshot and review handoff, not a fake PASS.
```

<a id="empty-project"></a>
## 5. Empty project — copy-ready AI prompt

The [host setup command](../../new-machine.md) connects existing Git checkouts. You still choose the stack and create the application. The repo-bootstrap skill exists as instructions, not as an installed app scaffolder. Define the product goal, language/stack, test runner, delivery target and required constraints before a skeleton. The minimum first-stage result is project instructions, an adapter and one task/acceptance record; do not copy someone else's FSD/MVC/Go architecture. `git init`, initial commit, package-manager install and scaffold execution are separately approved actions, not onboarding side effects. Mark missing HEAD as BLOCKED only for dependent Git-review helpers.

```text
Prepare an AI Factory workflow for the empty <PROJECT_ROOT>.
Trusted source <FACTORY_SOURCE + COMMIT/DIGEST>, managed root <FACTORY_TARGET>, evidence <EVIDENCE>.
First verify that the directory is actually empty/who owns WIP, and read the onboarding guide.
Product goal: <GOAL>; already agreed stack/constraints: <VALUES or UNKNOWN>.
Do not select a framework or hosting by default. Clarify only decisions blocking scope/acceptance.
Create a read-only package plan + empty-project preflight; propose minimal AGENTS/CLAUDE pointers,
project adapter, task/acceptance record and suitable tests/QA; do not create a second tracker.
Show exact diff/commands/backups/rollback; after separate apply permission, write only these docs
and the agreed package plan. Do not run scaffold/install/devserver or perform git init/commit/push
without the corresponding instruction. Task branch/one writer; no HEAD → explicit review-helper BLOCKED.
Keep the existing reviewer or mark UNRESOLVED. Do not call missing tests/CLI discovery PASS.
After applying, check files/links/NOOP; the first small product slice and runtime proof are a
separate lifecycle with code review and final evidence, not part of docs bootstrap.
```

<a id="new-machine"></a>
## 6. New developer / machine — copy-ready AI prompt

Follow [New machine](../../new-machine.md) in a terminal. To work with an agent, give it this prompt.
Use your own access and the team's approved commit. Keep credentials and session files private.
Check the license before sharing any source.

```text
Read docs/guides/new-machine.md. Confirm the source revision, home, kit and
project paths with me. Use my approved local checkout. Leave login to me.
Run the setup preview and explain the actions, conflicts and capture scope.
Show me the exact apply command. I will close every agent session, apply it
from a separate terminal and review the hooks myself.
In a fresh session, repeat the preview and run check. Ask before check --probe
because it writes permanent records. Report each project's capture and search
results, dashboard card, remaining owner steps and anything still untested.
```
