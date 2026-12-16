# Go: cancellation, bounded work and regressions

Extends: [base](base.md)

Select via the [shared index](index.md) for actual Go work. Confirm toolchain,
module/workspace, build tags and supported target before choosing package-scoped
test, race or fuzz commands. No test-container dependency or runtime is supplied.

## Base rules

- R1: Trace `err`, comma-ok and short counts, including buffered flush and close failures. Preserve error identity across wrapping and check intentional blanks.
- R2: Check signed/unsigned conversions, overflow before widening, narrowing and scaling before making a slice or indexing it.
- R3: Propagate `context.Context` to the real transport/storage call. Budget queued and active work before starting goroutines and share the deadline across retrying layers.
- R4: Check startup state before traffic and replay a write interrupted after publication with the same identity.
- R5: Identify the closer and waiter on channel paths, including cancellation and a departed peer. Check mutable aliases after send, lock order and which work drains on shutdown.
- R6: Use table cases and independent golden vectors as described below.
- R7: Trace shadowed `err`, mixed conditions and mutations on short-circuit paths.
- R8: Review tagged builds, reflection, `unsafe` and cgo callback targets, including Go pointer retention across foreign calls.
- R9: Check commands, supported tags and callback registration before removal. An uncalled function and an overwritten variable are different observations.
- R10: Record workspace, target, tags, resolved package list and exact analyzer selection. Avoid counting overlapping linters twice.

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates).
Selecting this reference installs and runs nothing.

- [errcheck](https://github.com/kisielk/errcheck) `-blank` and `-asserts` cover selected discards. [gosec](https://github.com/securego/gosec/blob/master/RULES.md) `G115` (conversions) and `G103` (unsafe) flag candidates.
- [go vet](https://pkg.go.dev/cmd/vet) `lostcancel`, `copylocks`, `buildtag`, `unsafeptr` and `unreachable`. [Staticcheck](https://staticcheck.dev/docs/checks/) `SA2000`, `SA4006` and `SA5007` cover selected wait-group, unused assignment and infinite recursion patterns.
- [`go test -race`](https://go.dev/doc/articles/race_detector) observes executed accesses. [deadcode](https://go.dev/blog/deadcode) reports reachability for the selected programs, and the optional [`shadow`](https://pkg.go.dev/golang.org/x/tools/go/analysis/passes/shadow) analyzer flags shadowed locals.

## Review consumer seams

Interfaces belong at meaningful consumer seams. A fake repository and actual
adapter should meet the same observable contract: absence, ordering, errors,
serialization and persistence constraints as applicable. Do not impose a new
architecture or package tree to obtain an interface.

## Tests that challenge those contracts

- Cancel while a consumer is blocked or has departed; require workers to terminate
  within a bounded deadline. Assert a maximum number of active operations and check
  sibling cancellation on failure. Test graceful drain and forced abort separately.
- Run the project's scoped race checks on a supported toolchain/target when
  available. A race-free run covers observed executions, not all schedules. Record
  unavailable instrumentation as NOT_TESTED rather than ordinary-test equivalence.
- For parsers/transformations, use seed corpus and meaningful invariants for native
  Go fuzzing when supported. Bound duration/memory and retain minimized crashing
  input as a regression. Do not merely assert that random input does not panic if
  the accepted contract also requires validation and output correctness.
- Golden files suit deterministic output. Review the intended diff and compare
  against an independent contract; never regenerate goldens automatically to make
  a failure disappear. Control timestamps and ordering explicitly.
- Table cases cover error identity/wrapping, malformed input, missing/null wire
  fields and actual serialized responses for the touched boundary. Real database
  semantics need the existing isolated integration route, not fake-only success.

No command in this reference was executed against a consumer project. Select
version-compatible commands from the project and attach their real scope/results.
