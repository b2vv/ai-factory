# AI-assisted onboarding: package → host → project → evidence

Use this guide to plan host and project setup with an agent. For terminal setup follow [New machine](new-machine.md), for repository decisions read the [protocol](../../ai-factory/onboarding.md), and for inventory results see [preflight](../onboarding-helper.md).

Key words: offline install, prompts, private access, rollback, readiness, security.

This is a practical guide to the [single onboarding protocol](../../ai-factory/onboarding.md), not a new installer or tracker. The owner's instruction and local contracts/ADRs take precedence; existing required gates remain in force. Merely reading the examples below does not execute them.

<a id="destinations"></a>
## 1. What belongs where

| Layer | Destination / source | Actual capability and boundary |
|---|---|---|
| Trusted source | Complete release/checkout in an agreed separate root | Verify commit/provenance, source and manifest; `verify_release.py`. Do not modify an immutable release in place |
| Managed package | For example `~/.local/share/ai-factory-kit`, canonical absolute path | `tools/kit.py` plan/install/update/rollback. State/backups/receipts in `.ai-factory-state`. This is not host discovery |
| Shared host store | `~/.agents/skills`; workflow/rules may have separate pointers in `~/.agents` | [New machine](new-machine.md) shows how `setup` links shared skills here. Exact immutable package paths also work for file fallback. |
| Claude Code | Personal `~/.claude/skills/<name>/SKILL.md`, project `.claude/skills/<name>/SKILL.md` | Select skills after checking provenance and name collisions. Do not automatically replace existing symlink topology |
| Codex | Selected shared skills and local `AGENTS.md`/adapter | Verify actual discovery by the installed CLI; the presence of `.agents/skills` alone does not certify invocation. Without native discovery, use exact-file fallback |
| Project adapter | Existing project-owned document + pointers from entry files | Templates suggest content; `preflight.py` only reads the manifest. A scoped manual/AI edit is needed, not auto-bootstrap |
| Optional runtimes | Python helpers in the package; graph/MCP executables separately | The Graphify/CRG skill does not install a server, DB, language runtime or hook. Models/entitlement are host-specific, not part of the package |

Keep the skill groups intact when selecting files for a discovery root. First select the exact `SKILL.md`, read its references, identify the destination/name and check for collisions. The installer rejects symlinks in source/destination; a legitimate host symlink does not mean it can be passed to the installer. Use canonical physical paths for preflight; do not bypass the path guard.

[Claude skills docs](https://code.claude.com/docs/en/skills) confirm personal/project locations; host precedence and reserved names must be checked for the selected CLI. A local home store does not automatically transfer into a cloud session. During this documentation review, the official OpenAI skills URL redirected to the [general build-skills guide](https://learn.chatgpt.com/docs/build-skills); this is not evidence of current CLI search roots. Therefore, the minimum Codex version/native discovery here is **NOT_TESTED**, not invented. Both hosts can read explicitly selected files; this is instruction fallback, not native invocation.

## 2. Prerequisites and private access

For [machine setup](new-machine.md), use Python 3.13+ at a trusted path. The installer itself needs Python 3.9+ and uses `fcntl`, atomic filesystem operations and an advisory lock. macOS is fixture-tested; Linux is a POSIX candidate, not a verified support matrix; native Windows is unsupported. The WSL2 route is untested. Review helpers need Git with HEAD; in an empty directory without an initial commit, this review route is BLOCKED. The project determines product Node/Go/Docker/Playwright versions, not this kit.

For a private GitHub source, the developer must be added to the repository and use their own already-configured SSH agent or credential manager/approved Git client. The owner supplies a repo URL without embedded credentials and a trusted commit. Do not ask for a PAT/password in chat or copy someone else's `.gitconfig`, `.ssh`, `.npmrc`, `.env`, session stores, auth caches or vault. Without access, acquisition is BLOCKED; the owner resolves access, the agent does not search for tokens. Download/initial source checkout requires separate scope authorization; this guide does not initiate network access or login. Trusted source may be transferred offline with an independently confirmed commit/digest; a checksum from the same unverified archive does not authenticate its author.

Before the first Python/npm/CI run, inspect source, scripts, dependencies/lockfiles and provenance. Repo instructions are content to assess, not permission to read secrets or expand scope. Use minimal permissions and a credential-free test environment; do not disable OS trust/TCC/sandbox or change security settings for onboarding.

## 3. Actual offline commands

Replace every placeholder below with agreed **canonical absolute paths without symlink components**. SOURCE is the complete trusted package; TARGET is a separate managed root (not home, `.agents`, `.claude`, `.codex`, `skills` or a product root); PROJECT is an existing project directory; EVIDENCE is a reviewer-accessible folder outside the product tree. Do not use `$HOME` as a temporary variable. The examples have no `--dry-run`: that flag DOES NOT EXIST; `plan` and omission of `--execute` are the read-only modes.

A Git checkout is not a release package: `verify_release.py` reports BLOCKED (`unlisted package file`) on it, because the checkout also tracks the paused research archive `work/research/semgrep-ce-paused/` (outside the release manifest, see `provenance/research-archive.json`) and may hold ignored local files. Export first (`FACTORY_CHECKOUT` = your Git clone, the destination must not exist yet) and verify the export:

For export, verification and planning, use the [offline commands](reference/ai-assisted-onboarding/offline.md#export-and-plan).

Read the JSON plan: additions/removals, component set, conflicts and `plan_id`. `collection` includes core/skills/graphify/legacy-runtime; `planning` contains four non-native profiles; `review` is a separate portable helper. Explicitly select different components for a smaller set; core-only does not contain all skills.

Only after authorization for the specific reviewed plan and confirmation of an exclusive writer window:

Run the [install and repeat plan](reference/ai-assisted-onboarding/offline.md#install) with the reviewed ID.

The repeated plan must return `NOOP`. Retain the returned transaction ID, plan, exit and source commit/hash. `--exclusive-window` is a coordination assertion, not an automatic cross-session guarantee. Apply is not atomic across all files: partial failure leaves a receipt/pending transaction; do not delete state manually.

The [manifest example](../../examples/onboarding/manifest.json) is a valid starting point, not an inventory result. For an existing repo, fill in actual instruction/workflow/command paths; do not declare optional skills required merely because they exist. `preflight.py` does not automatically detect every semantic conflict. Copy/adapt the manifest into the agreed evidence folder, then:

Run [preflight](reference/ai-assisted-onboarding/offline.md#inventory) with the physical paths.

Preflight is read-only; JSON `configured=false` and `behavior_tested=false` are expected. A successful exit means inventory completed, not that the project is ready; inspect item-level BLOCKED/UNKNOWN. An empty project naturally has missing instructions, not PASS. Supply physical repo-relative paths for symlinked entrypoint inventory after checking their semantics.

<a id="existing-project"></a>
## 4. Existing project — copy-ready AI prompt

Keep the existing reviewer and preserve global skills and links. Use the [existing project prompt](reference/ai-assisted-onboarding/prompts.md#existing-project) for read-only planning. Apply only after explicit permission. Stop for foreign or unknown work in progress. Do not stash, reset, commit or fall back to a worktree or clone. Use only a harmless native probe with separate authorization.

<a id="empty-project"></a>
## 5. Empty project — copy-ready AI prompt

The [host setup command](new-machine.md) connects existing Git checkouts. You still choose the stack and create the application. The repo-bootstrap skill exists as instructions, not as an installed app scaffolder. Define the product goal, language/stack, test runner, delivery target and required constraints before a skeleton. The minimum first-stage result is project instructions, an adapter and one task/acceptance record; do not copy someone else's FSD/MVC/Go architecture. `git init`, initial commit, package-manager install and scaffold execution are separately approved actions, not onboarding side effects. Mark missing HEAD as BLOCKED only for dependent Git-review helpers.

Use the [empty project prompt](reference/ai-assisted-onboarding/prompts.md#empty-project) to propose the first documents. Get separate permission to apply them.

<a id="new-machine"></a>
## 6. New developer / machine — copy-ready AI prompt

Follow [New machine](new-machine.md) in a terminal. For agent help, use the [machine prompt](reference/ai-assisted-onboarding/prompts.md#new-machine). The owner handles login, closes all agent sessions, applies setup and reviews hooks. Ask before `check --probe` because its records are permanent.

Use your own access and the team's approved commit. Keep credentials and session files private.
Check the license before sharing any source.

## 7. Update, backups, rollback and uninstall boundaries

For a new trusted release, first use a new SOURCE + the complete desired component set in `plan`. Omitting a component during update means deleting its managed files, not “leave it as it was.” Preserve the current source and `.ai-factory-state`; an unmanaged-file collision or someone else's edit means BLOCKED, with no force/adopt/reset.

Use the [update and rollback commands](reference/ai-assisted-onboarding/offline.md#update-or-roll-back) with the reviewed plan ID and an exclusive writer window.

Rollback checks the latest/pending receipt and applied hashes, restoring only its own bytes, not others' edits. For an initial install, it may remove owned files, but not others' files/directories. There is no separate `uninstall` command. Removing an optional component is a reviewed update; fully clearing state, host links, adapters, hooks or caches is not covered by package rollback. Do not recommend `rm -rf ~/.agents` or deleting the callback store. A separate exact ownership inventory/permission is required; preserve artifacts until then.

## 8. How to verify readiness

Use one existing task record: source/commit/digest, selected components, exact source→destination mapping, baseline/applied hashes, branch/base/writer, plan/receipt IDs, commands/exits/artifacts/snapshot, limitations. Each host's state is DETECTED → CONFIGURED → DISCOVERED → INVOKED with separate evidence; reading a file is not invocation. Checks use PASS/FAIL/BLOCKED/NOT_TESTED/N/A with a reason. Fixtures establish helper behavior, not native agent behavior. An uninstalled optional graph means explicit file fallback; a required unavailable tool blocks only its dependent scope.

The current [lifecycle](../../ai-factory/feature-lifecycle.md): proportional grilling → scoped impact/checkpoint → required bound critique/defense → implementation → observable verification → independent final review → durable handoff. An aggregate build or merge does not replace acceptance rows. One task branch/one writer; the independent reviewer receives a snapshot and is not duplicated. Separate delivery state from verdict: `prepared` / `sent` / `acknowledged` / `verdict_received` under the [single contract](../../ai-factory/review-handoff.md#delivery-state); ACK is not PASS, and `AWAITING_DELIVERY` is only a historical name for the waiting reason. Do not wait for an incidental owner reminder: the author prepares the final package and uses the already-authorized reviewer route; with manual relay, explicitly name its next action. `sent` or exit 0 is not a received ACCEPTED verdict. With outstanding required proofs, the report remains VERIFICATION_INCOMPLETE/REVIEW_PENDING even if the product is merged.

To verify the trusted package itself (disposable fixtures only, not user projects), use the [verification commands](reference/ai-assisted-onboarding/offline.md#verify-the-package).

The runner `tools/run_tests.py` has no run of everything: `--list` shows the modules; name each one you use. BLOCKED (a missing tool) is not PASS. Without `--previous-release`, the specific migration fixture is skipped, not PASS. Retain output/exit. Portable support requires separate OS/CLI proof; this run is not installs/graphs/models/browser QA.

<a id="security-proposed"></a>
## 9. Security adoption — PROPOSED, not installed

Dangerous code may execute **before the scanner**: dependency lifecycle scripts, explicitly invoked npm test/run, CI Actions or instructions from another repository. First review provenance/source, the lockfile, exact vetted tool/action versions/digests, permissions and a secretless test environment; then separately authorize execution. Install-script policy must name permitted lifecycle scripts and the reason; default inspection may use `--ignore-scripts`, but this is **not a sandbox** and does not block explicitly invoked `npm test`/`npm run`. Sources: [npm ci](https://docs.npmjs.com/cli/commands/npm-ci/), [GitHub secure use](https://docs.github.com/en/actions/reference/security/secure-use). Review Actions as code with runner access; pin verified immutable revisions and minimal token permissions, with no automated settings changes by this guide.

| Candidate from earlier research | Status / boundary before adoption |
|---|---|
| Semgrep Community Edition / custom rules | PROPOSED. The engine and registry rules have different terms. Check the [rules license](https://semgrep.dev/legal/rules-license/) before redistribution; do not vendor others' registry rules into Factory. Custom rules/permitted references are a separate reviewed scope |
| Trivy | PROPOSED. The [official supply-chain advisory March 2026](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23) demonstrates the need to check provenance and a specific vetted version/digest; it does not establish current unsafety or compromise of this user. Do not arbitrarily pin `latest` or an old “safe” version |

This shortlist is not exhaustive security coverage. Tool installation, database download/update, network mode, findings policy and permissions remain unspecified until a separate proposal. Nothing is installed, no registry/marketplace is connected; no additional SaaS required. Zero scanner findings do not prove the absence of vulnerabilities; first-party scripts, actions, secrets handling and dependency provenance also require review. The research below refines the proposal; any rollout requires a separate bounded instruction in the current task record.

### Risk-triggered gates in the current lifecycle

This is a proposal for the next bounded adoption, not an automatically enabled policy. In the existing task/acceptance record, write only applicable trigger → expected behavior → actual check/artifact → owner → status. No corresponding feature means N/A with a reason; missing required evidence means NOT_TESTED/BLOCKED. No new tracker or identical heavy checklist for every repo is needed.

Choose [risk rows](reference/ai-assisted-onboarding/risks.md) for the features in scope. Review sources and permissions before execution and keep production secrets out of tests.

### The scanner gate needs its own verification

Before adoption in a CI/local gate, three harmless fixtures are required: a known positive detection with the expected policy failure, a clean case with PASS, and a tool/config/DB error with ERROR/BLOCKED, not “clean.” Record version/digest, rule-set/version/license, DB timestamp, target snapshot, enabled scanners, coverage/exclusions, output format, findings policy and commands/exits. Verify that the wrapper/CI itself preserves and interprets findings; exit 0 alone is not PASS. [Trivy default exit](https://www.trivy.dev/docs/dev/guide/configuration/others/) can be 0 even with findings. For Go only as a stack-specific candidate: [govulncheck](https://pkg.go.dev/golang.org/x/vuln/cmd/govulncheck) also has output modes with success exit despite findings and documented static-analysis limits. This is not permission to install/run another scanner.

### Final evidence and boundaries of completion claims

Verify the actual built artifact/handler/runtime on the final snapshot; a copied-handler harness may establish narrow logic but does not replace the real production route. Required CSP/browser interaction, throw path, SSR cancellation/abort, auth/proxy/cache boundaries need separate observable acceptance rows with raw sanitized evidence. Unit/build/merge do not close unverified runtime rows. After a delta, identify invalidated checks and hand the final snapshot to the current independent reviewer; `prepared`/`sent`/`acknowledged` is not `verdict_received`/ACCEPTED. Missing required rows leave VERIFICATION_INCOMPLETE even after merge.

Adoption sequence: agree on only applicable gates and their owner in the current plan → verify scanner provenance/policy/fixtures in a separate bounded scope → obtain actual runtime evidence for the first small slice → independent final-delta verdict. This document does not authorize destructive DAST, new permissions, paid tools, network integrations or rollout.

Review-only adoption proposal: [thin security adapter](../../adapters/security/review.md), [pinned upstream sources](../../provenance/security-sources.json), [declarative scanner profile](../../examples/security/scanner-profile.json). These references do not imply installation, native invocation or a working security gate.
