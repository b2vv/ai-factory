# TypeScript: boundary types and observable tests

Extends: [base](base.md)

The [historical Pocock reference](../../../../../rules/typescript-pocock-idioms.md)
preserves earlier house guidance. Follow accepted local type/interface conventions,
including declaration merging where intended. Leave blanket syntax and class mandates,
dependency presets and inference workarounds to the project.

Select for confirmed TS/TSX work through the [shared index](index.md). Inspect the
actual TypeScript version, compiler options, module boundaries and test runner.
Do not impose a reference project's MVC directories, service classes, barrel policy, naming,
schema library, lint presets or dependency versions on another project.

## Base rules

- R1: Follow rejected promises through callbacks and catches to the consumer. Inspect detachment via `void` and error handlers that turn rejection into fulfillment.
- R2: Use the boundary and wire cases below for indexed absence, published discriminators and JSON integers beyond safe precision.
- R3: Exercise a repeated cursor and a stalled request. Check that `AbortSignal` reaches fetch or the adapter and inspect fan-out of promise batches.
- R4: Retry a lost response against provider state. Verify server-side deduplication using the same request key.
- R5: Inspect writers through mutable aliases of `readonly` views. Test older completions arriving last and cleanup of outstanding work.
- R6: Use the type-negative and runtime cases below. Test intentionally malformed input separately from well-typed fixtures.
- R7: Check closed unions with an exhaustive `never` check after runtime validation. Prefer missing-case diagnostics and a negative test to forcing `as never`. Any escape needs separate evidence for why narrowing is unavailable.
- R8: Trace dynamic imports, registry keys and precise callable signatures. For a generic `any` escape, show the constraint that otherwise fails and a type-negative case.
- R9: Check framework entry points, generated callers and exports in each target configuration before deleting a symbol reported as unused.
- R10: Record effective compiler options and typed lint projects per workspace. Check the actual DOM or server target and the scope of any diagnostic baseline or exception.

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates).
Selecting this reference installs and runs nothing.

- [tsc](https://www.typescriptlang.org/tsconfig/) `strict`, `noUncheckedIndexedAccess`, `exactOptionalPropertyTypes` and `noPropertyAccessFromIndexSignature` are target-specific choices. An index signature syntax check does not validate keys.
- [typescript-eslint](https://typescript-eslint.io/rules/) `no-floating-promises`, `no-misused-promises`, `switch-exhaustiveness-check`, `no-explicit-any` and `no-unsafe-assignment`, `no-unsafe-argument`, `no-unsafe-call`, `no-unsafe-member-access` and `no-unsafe-return`. Check type-aware configuration and `ignoreVoid` before crediting promise coverage.
- [ESLint](https://eslint.org/docs/latest/rules/) `no-loss-of-precision`, `no-unmodified-loop-condition`, `require-atomic-updates` and `no-eval` identify limited cases. Test the actual wire values and asynchronous behavior.

## Review the touched contract

- Treat external data as unknown until runtime validation/narrowing establishes
  its shape. `satisfies` can check an expression while preserving inference on
  supported compiler versions; it does not validate network or persisted data.
  Assertions and double casts cannot substitute for boundary validation.
- Model mutually exclusive states with discriminants and review exhaustive
  handling (R7). Prefer literal unions for new compatible APIs when project rules
  agree; do not silently replace public enums or change serialized values.
- Use precise callable types and inspect callback variance under the actual
  compiler configuration. Use a precise function type in place of `Function` and
  apply R8 to generic escapes.
- Derive deliberately coupled types from one authoritative contract. Keep unrelated
  concepts independent. Use `readonly` to express permitted operations, while
  remembering it does not deep-freeze runtime objects. Type-only imports must
  match actual module/compiler behavior.
- Distinguish identifiers where accidental mixing is consequential. Construct and
  validate them at trusted boundaries; do not mandate branding every ID or add
  a project-wide helper. Preserve intentional literal inference. Public return
  annotations and type/interface choices should express the accepted local API contract.
- Make failure behavior explicit: exceptions or result unions according to the
  existing contract. Do not force project-specific result names or no-throw
  policy across all projects. Preserve the existing architectural boundaries.

## Tests that expose mistakes

At critical public seams, include compile-time negative cases for incompatible
identifiers, impossible state combinations or invalid callback arguments using the
project's existing type-test mechanism. Verify that a deliberately wrong type is
rejected. Scope these checks to consequential contracts, not exhaustive assertions
about every type. Record compiler/version and whether those checks actually ran.

Runtime tests should exercise malformed input, absent keys, explicit null fields,
unknown enum values and explicit failure results. Test actual provider serialization against
the accepted schema and consumer expectations when that boundary is touched;
mock-only agreement is insufficient. Cover identifiers beyond JavaScript's safe
integer range according to the wire contract, without silently rounding them.

Use typed builders or the existing partial-fixture helper without hiding the field
under test behind `as unknown as`. A fixture must preserve the relevant invariants;
do not add shoehorn, Zod or ts-reset as a prerequisite. Compare generated consumer
fixtures only if the project already has a pinned, authorized generation route.
For TS React interaction work, explicitly select [React](frameworks/react.md).

Source intent comes first from a reference project's agent style guidance
and critical-boundary testing guidance; ECC contract/testing content is
supplementary. Exact source hashes and retained project-specific choices are
recorded in the origins manifest. These are review obligations, not executed tests.
