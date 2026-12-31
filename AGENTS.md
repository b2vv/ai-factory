# Candidate repository instructions

Maintain this portable kit only within the user's authorized scope. Read README.md, ai-factory/ai-factory-plan.md, docs/migration-0.4.md and PROVENANCE.md first. Do not install the kit, register hooks/MCP, alter host permissions or roll it out to other repositories implicitly.

Preserve the read-only contract of runtime/onboarding/preflight.py. Fixture success proves only helper behavior, not real agent discovery or model access. Run relevant fixture tests after helper changes. Keep release manifest/checksums consistent with reviewed bytes. Never add credentials, machine-specific absolute paths, project-specific context or third-party content without provenance and license review.

The offline installer is implemented; preserve its explicit paths, default read-only behavior, component allowlist, baseline guards and rollback contract. Never run it against live host or product paths without separate authorization. Do not claim independent review when only author checks exist.

Pre-implementation briefing: work/CTO-RESEARCH.md (cache of primary sources with a date + base-commit freshness header; the sources govern when they disagree).

## Owner working rules

### Language

Reply to the owner only in Ukrainian in chat, questions and summaries. Use English for all project work, including new and revised text in code, comments, docs, task records, commit messages, skills, prompts and subagent working files. Use Ukrainian in project files only for quoted owner words or evaluation inputs. Keep existing Ukrainian records as history.

### Tests before landing

Before any merge or commit into `main`, run the tests of every changed module: `python3 -B tools/run_tests.py --changed main`. [`tests/modules.json`](tests/modules.json) maps paths and suites to modules. There is no full run, also not before a push or a release. The configured pre-merge hook may run the command. Land only when the tests pass. A blocked run or a run that tested nothing is not a pass. Close the task and archive its records only after its tested code is in `main`. Record the landed SHA from Git by running `git rev-parse HEAD` right after the merge. Never type the SHA by hand.

`tools/task_archive.py check` is an advisory check for archive readiness and does not parse commit SHAs. These rules apply to GitHub, GitLab and Bitbucket projects.

### Closing check

On 2026-12-31 the owner gave standing permission to start one fresh checker without asking at the end of a planned task when no fresh agent performs the final review. Keep any assigned reviewer. The checker never replaces that reviewer.

### Code and critique on Codex

Use `codex exec` for coding, plan critique, review and verification. Use only `codex exec` for all Codex work. Keep the Codex Desktop queue and app-server proxy out of this workflow. A fresh coder writes each implementation and fix round.

- Coder uses `codex exec -m gpt-6.2-sol -c model_reasoning_effort=medium --sandbox workspace-write "<prompt>" < /dev/null`.
- Critic or verifier uses `codex exec -m gpt-6.3-astra -c model_reasoning_effort=high --sandbox workspace-write "<prompt>" < /dev/null`.

These commands match the kit's `coder` (balanced tier, medium effort) and `reviewer` (deep tier, high effort) roles with the shipped [Codex profile](ai-factory/vendors/codex.json). Always close stdin. Give each run its own working file and check within minutes that it is filling. Never use a broad `pkill codex`. Claude orchestrates the work, writes briefs, reads results and decides. A cheap Claude subagent may do mechanical bookkeeping only.

### Research and fallback on Antigravity

Use the Antigravity CLI `agy` only in print mode with stdin closed, and give each run its own working file. Never use its interactive mode or `--dangerously-skip-permissions`. It has two roles:

- First-pass researcher: `agy -p "<brief>" --model gemini-helium-high --mode plan --output-format stream-json --settings "<run-settings>" < /dev/null`, run in an empty folder with a brief that holds no private content. Use `--settings` to allow reads only of the kit skills and the dedicated folder for this run under `.scratch`. Save the answer in that folder. Check its main claims against primary sources before you rely on them.
- Fallback coder, on probation: use it only after a Codex coder run refuses, with `--mode accept-edits` in the task's checkout. The usual Codex verifier reviews the result. Record each fallback run and its verdict until the owner accepts its quality.

Never use `agy` as a critic or verifier. Its weekly quota is small, so check `agy usage` before a run.

### Commit messages

Task commits follow [`rules/agent-entry.md`](rules/agent-entry.md) §8. Non-task commits keep their usual form.
