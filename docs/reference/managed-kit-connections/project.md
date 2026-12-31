Read this when you need to connect a project, select an adapter or retire old links.

Factory skills are installed once in an explicitly selected managed kit. Global
agent discovery links to that installed kit. Project-specific Factory wiring lives
in AGENTS.local.md; CLAUDE.local.md may import it. Preserve project AGENTS.md as its
existing project contract. Do not inject Factory policy blocks there, vendor shared
skills into projects, or create project-local links to a development checkout.
The source repository's maintainer AGENTS.md is not a cross-project entry point.

## Project-local rules and adapters

Inspect the current managed inventory, installed.json, latest receipt integrity,
actual signatures, pending transaction and unmanaged files first. A running agent
alone does not prove a writer; coordinate actual writers and recheck touched files.
Use the installer's lock and exclusive-window contract. Four consumers do not mean
four concurrent updates of the same kit.

Use the existing `connect-project.py` plan/apply workflow after kit identity is valid.
It writes the delimited connection block in AGENTS.local.md and a CLAUDE.local.md
import. The block names the managed root and points agents to its `installed.json`
`latest` for the current identity; it records no version, hash or commit, so a normal
kit update leaves connected projects unchanged (a reconnect is a NOOP). Preserve everything outside managed blocks. An unmanaged import conflict
requires a reviewed surgical migration, not duplicate imports or replacement of
whole local files. Keep local entry files private through the supported ignore
rules. Preserve existing project author changes and stronger local acceptance.

Adapter and read-only search-contract pointers are dependencies, not arbitrary labels.
Both explicit and autodetected pointers must name existing readable regular Markdown
files before planning or applying. A directory, dangling link or missing explicit
path blocks the connection; the mere presence of `.ai/` does not select a route.
Inputs are checked again before publication. This guards observed drift, not a
cross-process lock: coordinate writers for the entire apply window.

When no local Factory adapter is needed, select `--global-only` explicitly. The
managed block then points to the installed kit's workflow, pre-code checkpoint and
review handoff. This choice is retained by subsequent reconnects; an explicit
`--adapter` switches back to a validated local adapter. Project architecture, task
records and stronger local rules remain
in force. This mode does not create a local adapter, copy shared rules or invent an
archive route. An existing search-only contract can still be supplied separately.
A recorded `--search-contract` is retained by later reconnects, like the task index;
if that file is gone the reconnect blocks instead of dropping or replacing the route.
Use `--clear-search-contract` to remove the pointer deliberately.
Do not restore an obsolete version-pinned adapter merely to satisfy a stale link.

The connector owns only its managed blocks. Historical links outside those blocks
require a reviewed, backed-up, narrowly scoped migration preserving all unrelated
text. After update, verify referenced documents are readable, not only that hashes
match or a repeat plan says NOOP. A search-contract file being readable proves its
availability, not credential authorization, endpoint health or complete search.

For explicit task navigation, add `--task-index work/tasks.md` (or the project's
existing Markdown index) to the connector plan, review it, then apply. The target
must already exist inside the project; its bytes are never copied or rewritten.
The managed block retains this pointer on later reconnects without the flag. Use
`--clear-task-index` to remove only that pointer, or `--task-index` to change it.
Missing, ambiguous or changed inputs block the affected connection. This delivers
navigation through AGENTS.local.md, not a second tracker, automatic task selection
or hook registration. See [task continuation](../../../ai-factory/task-continuation.md).

The connector also records the project's `work/` layout in the managed block: tasks,
in progress, archive and tech debt, plus the rule that a started task moves to in
progress. A closed task's archive entry holds the outcome, journal, plan and review,
with links that resolve from a fresh clone. Reconcile old seeded pointer wording with the
[close step](../../../ai-factory/workflow.md#close-a-feature-and-archive-its-task-records) when reviewing local instructions.
Existing archive READMEs are preserved by reconnect. A project with no `work/`
subdirectories (or only empty ones named after the roles, as a rolled-back connect leaves) gets `work/tasks/`, `work/in-progress/`, `work/archive/` and
`work/tech-debt/`, each with a short README (project files, mode 0644). A project
with its own layout is kept: nothing is moved or created beside it, its directories are
matched by name (the role name wins; otherwise exactly one of `queue`/`backlog`/`todo`,
`wip`/`doing`/`active`, `archived`/`done`, `debt`/`techdebt`), and a role with no or
several matches is recorded as not mapped, for the owner to decide. Record that choice
with `--work-dir ROLE=DIR` (repeatable, also on `kit.py project install`); it is retained
on later reconnects, `--work-dir ROLE=` clears it, and a recorded directory that is gone
blocks the reconnect. Reconnect is NOOP when nothing changed.

The installer does not clean project AGENTS.md or project-local symlinks. Retire
only proven task-owned blocks/links with exact baseline guards and recoverable
backups. Do not repeat cleanup another project agent already completed. Resolve
symlinked project aliases to reviewed physical files without weakening path guards.
Keep search-only routing separate from capture; no key substitution, grant expansion,
backfill, hook activation or trust change is implied.

## Registered global archive capture

For explicitly enrolled Claude archive capture, follow [global capture](../../managed-capture.md).
Normal managed updates reconcile its pinned global registration and approved local-hook
retirements. Installing capture files without that registration does not enroll projects.
Keep exact Git-root routing and existing per-project capture credentials/queues; never
replace them with an operator credential or infer enrollment from a directory prefix.
Add or remove a captured project with `kit.py project install|remove`, or turn capture on for a
listed one with `kit.py project capture --enable`; they keep the
kit's one project list and the mapping together (see "Adding or removing a project" there).
With a host archive configuration (`kit.py project archive`), install also issues the
project's separate capture-only and search-only grants and their files under the operator's
authority, and remove revokes them; the operator secret itself is never used for search or
capture and never leaves its file except as the loopback operator header.
