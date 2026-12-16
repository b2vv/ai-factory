# Language review and testing references

These optional references refine a task's language-specific questions. They add no
new skill, approval authority, loader, tool installation or default framework.
The existing [TDD workflow](../../../tdd/SKILL.md), [code review](../../SKILL.md),
[behavior evidence](../behavior-coverage.md) and [Factory workflow](../../../../../ai-factory/workflow.md)
remain authoritative. Put selected paths, applicability, versions, observations and
unverified checks in the existing task record; do not create a parallel checklist.

## Select only relevant material

Use the requested task, touched files and actual project manifest/configuration.
An installed language elsewhere in a repository does not make it relevant here.
Unknown language means UNKNOWN; do not guess. A known language with an unknown
version permits generic review questions, but version-specific APIs and commands
remain UNKNOWN until verified. Inspect existing lockfiles, runner configuration
and accepted project conventions before choosing tooling. Do not install tools or
change lint/compiler settings merely to follow a reference.

Read [base.md](base.md) once, followed by each touched language and its confirmed
framework per touched side. Each child adds only its own deltas. For a boundary,
inspect each side of the same contract, such as Go provider bytes and the TypeScript
consumer value. A React TS client and Laravel API select both framework chains.
Unknown language still uses the base for code review.

File budgets are 8 KiB each for this index and base, 12 KiB per language including
Java, and 10 KiB per framework.

| Task evidence | Reference | Optional framework / limitation |
|---|---|---|
| Java | [Java](java.md) | Use the confirmed JDK and profile |
| TypeScript or TSX | [TypeScript](typescript.md) | [React](frameworks/react.md) only with React + TS/TSX evidence |
| PHP | [PHP](php.md) | [Laravel](frameworks/laravel.md) only when confirmed; plain PHP/Symfony do not select it |
| Python | [Python](python.md) | [Django](frameworks/django.md) or [FastAPI](frameworks/fastapi.md) only when confirmed |
| Rust | [Rust](rust.md) | No artificial framework requirement |
| Go | [Go](go.md) | No artificial framework requirement |
| C | [C](c.md) | Confirm translation-unit mode and target |
| C++ | [C++](cpp.md) | Confirm driver, source mode and target |
| Mixed C/C++ | [C](c.md) and [C++](cpp.md) | Read both when modes share a boundary or consume the same header. Check linkage, layout, lifetime and error translation |
| Unresolved `.h` | UNKNOWN | Read the base while the consuming mode is unresolved |
| Shell | [Shell](shell.md) | Confirm supported POSIX sh or Bash contexts. For zsh or an unresolved launcher, use the base and record UNKNOWN |
| SQL | [SQL](sql.md) | Confirm migration or query role and dialect. Embedded raw SQL also selects the host chain |
| Unknown language | No language selection | Record UNKNOWN; resolve the missing evidence |

React alone does not imply TypeScript; React JS-only is outside this TS reference
scope. Unknown Python framework selects neither Django nor FastAPI. Mixed Go API
and TS consumer changes select Go and TS at the touched boundary. Other frameworks
are deferred; retain their accepted project rules instead of extrapolating Laravel,
Django or React conventions.

For C and C++, check the actual target commands in the compilation database,
CMake source properties or Makefile recipes. Explicit mode takes precedence over
suffix. A `.c` file may compile as C++, and every relevant includer of a shared
header can supply mode evidence. Cover each confirmed side and record unresolved
sides. Treat `.hpp` and a project's enabled languages as clues.

For Shell, a direct launcher can use an extensionless shebang. For explicit
`sh file` or `bash file`, use the named interpreter. For a sourced fragment use
each supported caller's mode, including both when applicable. `.sh` and `.bash`
are discovery hints.

For SQL, verify content in SQL files, migrations and embedded fragments. A host
migration using only ORM operations selects the host chain. Confirm PostgreSQL,
MySQL, SQLite or ClickHouse from the actual driver and deployment target.
If dialect evidence is missing or conflicting, record UNKNOWN and use generic
SQL questions. Defer engine-specific judgments and tools.

### Critical scope

For C, C++ and Rust, resolve the changed path or target from the standards manifest's
Yardstick “applies to” row and its cited rule, or from an accepted decision in the
pinned task record. Deployment and proposals alone supply no critical mark. Carry
the decision locator, matching scope and initialization boundary into the Standards
handoff. With no mark, apply ordinary R3/R5. If scope conflicts or the phase boundary
is missing, record the precise gap and defer only the conclusion that depends on it.

In confirmed critical scope, require a stack bound, absence of direct and indirect
recursion, and absence of allocation after initialization, including hidden growth.
Keep ordinary bounds in every context. Record each strict finding as pending. Blocking requires a
breach of an adopted rule or a demonstrated requirement failure.

## Evidence and host limits

Claude and Codex may explicitly read these same files through their established
project workflow. Other agents may use explicit file reading when supported by
their local host. No new host configuration or native projection is supplied.
Native discovery/invocation and actual model selection behavior are NOT_TESTED;
local structural checks establish file closure and provenance only.

References specify test obligations, not executed language recipes. Map each
obligation to existing, version-compatible commands and record actual results.
Missing tools, compiler runs, browser or database checks stay NOT_TESTED. Formatting
alone is not linting, typechecking, contract verification or behavior evidence.
No automatic network access, model call, migration, cache rebuild, dependency
installation or global configuration change follows from selecting a reference.

## Sources and project precedence

Accepted project rules take precedence. The base and language references are
advisory and each finding needs a [reviewer disposition](../../../../../ai-factory/review-handoff.md#fix-round).
The [provenance records](../../../../../provenance/language-reference-origins.json)
identify the conceptual sources and current digests. The historical Pocock file
preserves earlier guidance. Active TypeScript advice follows the selector above.
