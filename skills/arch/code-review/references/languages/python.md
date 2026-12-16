# Python: fixture ownership, ports and async assertions

Extends: [base](base.md)

Select via the [shared index](index.md) for actual Python work. Confirm interpreter,
lockfile, pytest/plugin versions and project configuration. Formatting, linting and
typechecking are separate checks; `ruff format` does not establish `ruff check` or
mypy success. Unknown tooling is reported, not silently installed or marked PASS.

## Base rules

- R1: Observe task exceptions and failed output finalization at the caller or process exit. Keep validation effective under `python -O`.
- R2: Check finite floats, decimal precision, sign and fixed-width wire ranges. An integer accepted in Python may be too large for a consumer.
- R3: Cap endless page iterators and buffered bytes, and pass remaining time to blocking I/O. Check the number of scheduled tasks as well as queue size.
- R4: Interrupt a staged file write before replacement and exercise reruns on the intended filesystem. Inspect previous output and exit status.
- R5: Keep thread and event-loop synchronization distinct. Observe child exceptions and task termination, and check that cleanup handles cancellation.
- R6: Use the parameterized fixture and async cases below. Inspect the actual result rather than mock invocation counts.
- R7: Narrow exception scopes and isolate decisions that combine truthiness, short-circuiting and mutations.
- R8: Trace import hooks, descriptors, dynamic configuration and native boundaries to their configured targets.
- R9: Check CLI entry points, decorators and import-time framework registration before acting on unused-code reports.
- R10: Record interpreter, enabled lint IDs, typing and plugin settings, imports, exclusions and test discovery.

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates).
Selecting this reference installs and runs nothing.

- [Ruff](https://docs.astral.sh/ruff/rules/) `BLE001`, `E722`, `S101`, `S113`, `ASYNC210`, `RUF006`, `C901`, `PLR0912`, `PLR0915`, `S102`, `S307` and `F841` flag specific patterns. Avoid double-counting overlapping Bandit rules.
- [mypy](https://mypy.readthedocs.io/en/stable/command_line.html) `--strict --warn-unreachable` or [Pyright](https://github.com/microsoft/pyright/blob/main/docs/configuration.md) `typeCheckingMode` strict with checks such as `reportUnusedCoroutine` and `reportUnusedFunction` where configured.
- [coverage.py](https://coverage.readthedocs.io/en/latest/branch.html) `coverage run --branch` observes line transitions. Review individual condition effects separately.

## Review

Protocols can express consumer-owned collaborator contracts without forcing inheritance;
type annotations alone do not perform runtime validation. Use context managers or
explicit ownership for files and connections (R5).

Review mutable defaults, shared fixture state and implicit environment dependencies.
Do not log arbitrary arguments, keyword arguments, tokens or payloads to improve
debugging; select safe diagnostic fields with the project's redaction policy.

## Test design

- Pick fixture scope according to resource lifetime. Yield/teardown must clean up
  after failure; don't share mutable state across tests merely to reduce startup.
  Parametrize boundary cases with meaningful expected outcomes, including missing,
  malformed and conflicting data, rather than repeating identical happy paths.
- Patch at the namespace where a collaborator is looked up. Use autospec/spec
  where appropriate to expose signature mistakes; a correctly specified mock still
  does not prove real service behavior. Pair fake and actual adapter contract cases
  for touched ports when an isolated integration route exists.
- Async tests assert awaited behavior, cancellation and exceptions, not just mock
  invocation counts. Match async fixtures and markers to the installed
  pytest-asyncio strict/auto mode and version. Do not assume a synchronous fixture
  implicitly owns an event loop or that one mode's decorators work in another.
- Bound waits and concurrency in tests; avoid sleeps as synchronization. Exercise
  timeout/cancellation while work is blocked and check cleanup or explicit abort.
- For wire contracts test actual serialized output, error responses and nullability.
  Generated or mocked consumers must be checked against the same accepted contract.

Frameworks are optional: [FastAPI](frameworks/fastapi.md) for confirmed FastAPI;
[Django](frameworks/django.md) for confirmed Django/DRF. Unknown framework selects
neither. Recipe execution, real databases and application lifespan remain NOT_TESTED
unless the task records their actual authorized runs.
