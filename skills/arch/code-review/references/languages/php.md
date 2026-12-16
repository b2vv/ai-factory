# PHP: explicit boundaries and isolated tests

Extends: [base](base.md)

Select for actual PHP work through the [shared index](index.md). Confirm PHP,
Composer lockfile, PHPUnit or Pest version and the existing test configuration.
Composer install/update, application boot, cache and database commands can mutate
state; selecting this reference does not authorize them. No framework is inferred.

## Base rules

- R1: Trace false, exceptions and counts, including short writes and a zero-byte write with input remaining. Check reporting suppressed by `@`.
- R2: Review caller-side scalar coercion under `strict_types`, loose comparisons of numeric strings and the rounding/scale used at the wire boundary.
- R3: Budget pagination, worker attempts, lease duration, pending jobs and dependency timeouts together.
- R4: Interrupt after database commit but before worker acknowledgement. Replay on the actual isolated adapter and inspect durable and upstream deduplication.
- R5: Trace competing workers after lease loss and release of resources in shutdown and exception paths.
- R6: Use the boundary and real-adapter cases below, with outcomes independent of mock invocation order.
- R7: Trace truthiness and mixed comparisons before extracting branches or moving mutations into conditionals.
- R8: Resolve runtime includes, autoload entries and callable selections under the deployed configuration.
- R9: Check framework discovery, callbacks and Composer autoload before removing apparently unused methods or files.
- R10: Record PHP, analyzer level, baseline, extensions and test paths. Verify that the production profile matches the claimed coverage.

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates).
Selecting this reference installs and runs nothing.

- [PHPCS](https://github.com/PHPCSStandards/PHP_CodeSniffer/wiki/Customisable-Sniff-Properties) `Generic.PHP.NoSilencedErrors` and `Generic.Metrics.CyclomaticComplexity` cover syntax and a complexity signal. The optional [Slevomat](https://github.com/slevomat/coding-standard/blob/master/doc/type-hints.md) `SlevomatCodingStandard.TypeHints.DeclareStrictTypes` checks declarations.
- [PHPStan](https://phpstan.org/user-guide/rule-levels) levels 7–10 cover selected union, nullable and mixed cases (confirm version). [`equal.notAllowed`](https://phpstan.org/error-identifiers/equal.notAllowed) requires strict rules, and [`method.unused`](https://phpstan.org/error-identifiers/method.unused) is scoped to the analyzed code.
- [Psalm](https://psalm.dev/docs/running_psalm/issues/) `PossiblyFalseArgument`, `PossiblyFalseOperand`, `TaintedInclude`, `UnresolvableInclude` and `UnusedMethod`. Check the corresponding taint/dead-code mode before using those results.

## Review

Use DTOs or value objects where a real boundary needs validated data or invariants;
do not create wrappers for every value. Review nullability, scalar coercion and
exception behavior against the actual PHP version and project policy. Constructor
injection should make necessary collaborators visible. Keep ORM records, SDK
objects and transport details from leaking into domain behavior unless the accepted
architecture intentionally owns that coupling. Preserve the project's layout.

An interface or fake is useful when it represents a consequential port. Its
contract must describe failure, ordering, absence and transaction expectations;
do not make mock call order the sole specification. Validate serialized output
and error shape at the actual HTTP or message boundary where applicable.

## Testing obligations

- Unit cases: valid and invalid DTO construction, optional/null fields, invariant
  violations, exception/result behavior and collaborator failure. Assert observable
  results or effects, not only that a method was called.
- Integration cases: the real adapter shares contract cases with its fake; verify
  persistence constraints, serialization and rollback behavior in the existing
  isolated fixture route. Do not claim fake-only tests exercise the database.
- Fixture lifetime: reset mutable state and use teardown for resources even after
  an assertion fails. Separate tests that need framework boot from pure unit cases.
  Avoid dependence on wall-clock time, network availability or test ordering.
- When changing a public signature or field, seed a mismatch and verify the relevant
  consumer/adapter test detects it. Record the supported runner version and command
  actually used; PHPUnit and Pest APIs are not interchangeable across all versions.

Select [Laravel](frameworks/laravel.md) only for confirmed Laravel work. Symfony and
plain PHP retain their own project references. This is authored guidance, with no
bundled PHPUnit/Pest installation, compiled recipe or framework activation.
