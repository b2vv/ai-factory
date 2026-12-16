# Rust: ownership contracts and invariant tests

Extends: [base](base.md)

Select for actual Rust through the [shared index](index.md). Inspect the toolchain,
edition, enabled features, workspace/package scope and lockfile before proposing a
command. Existing project tools take precedence; no new property-testing, mocking
or async dependency follows automatically from this reference.

## Base rules

- R1: Distinguish recoverable `Result` failures from invariant panics and test-only expectations. Follow errors returned from spawned work or deferred writers. For evidenced real-time or `no_std` paths, verify the deployed panic strategy (abort or unwind) even in safe code.
- R2: Use checked arithmetic and `TryFrom` where narrowing may fail. Exercise extrema in the deployed profile including any overflow-check overrides.
- R3: Check backpressure on bounded channels, blocking work in async code and the combined budget for queued and spawned work. In evidenced real-time or `no_std` paths, check stack and call depth even in safe code. For [resolved critical scope](index.md#critical-scope), apply the relevant [C resource limits](c.md#base-rules): show a stack bound, check direct and indirect recursion, and trace allocation after initialization, including hidden growth.
- R4: Inspect what becomes visible when a future is dropped during publication. Reopen durable state after interruption and test replay separately from normal drop.
- R5: Check `Send`/`Sync` assumptions, including unsafe implementations. Inspect locks held across await and whether cancellation joins or leaves spawned work running. For unsafe or foreign access, trace pointer validity, lifetime and aliasing to the owner on each side.
- R6: Use the contract and property cases below, including invalid byte sequences outside valid round-trip domains.
- R7: Trace early exits using `?` and the effects in match guards or iterator adapters.
- R8: Review cfg variants and foreign callback boundaries alongside the unsafe contracts below. Inspect feature combinations used at the actual entry point. Verify the ABI and unwind policy for foreign calls and callbacks, including failure translation. Resolve critical scope separately from unsafe syntax or FFI.
- R9: Verify feature, target, generated and public reachability before acting on `dead_code`.
- R10: Record toolchain, target, profile and selected features/tests. Give the scope of any lint allowance or unsafe-code observation.

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates).
Selecting this reference installs and runs nothing.

- [rustc](https://doc.rust-lang.org/rustc/lints/listing/warn-by-default.html) `unused_must_use`, `dead_code` and `unused_imports` report scoped diagnostics.
- [Clippy](https://rust-lang.github.io/rust-clippy/master/index.html) `unwrap_used`, `expect_used`, `panic`, `indexing_slicing`, `cast_possible_truncation`, `arithmetic_side_effects`, `await_holding_lock` and `cognitive_complexity`. Select relevant restrictions and scope test allowances.
- [rustc `unsafe_code`](https://doc.rust-lang.org/rustc/lints/listing/allowed-by-default.html#unsafe-code) can enforce a local ban when set to forbid. [Miri](https://github.com/rust-lang/miri) can observe selected supported paths. Neither establishes soundness of arbitrary foreign code.

## Review

Trace ownership, borrow lifetimes and cleanup across successful, error and
cancellation paths. A clone may be necessary; replacing it with a lifetime trick is
not inherently safer. Distinguish borrowed views from owned data at API boundaries.
Traits should describe consumer needs and observable failure semantics rather than
force a generic abstraction over every function.

Unsafe code needs a precise safety contract: validity, alignment, initialization,
aliasing, lifetime and synchronization obligations plus who establishes them. A raw
pointer does not justify fabricating an arbitrary borrowed lifetime. Prefer an
existing safe API; a test passing is not proof that unsafe code is sound.

## Tests

Use table cases or existing rstest fixtures for observable error and edge behavior.
For a suitable encoder/parser, property tests (for example existing proptest) can
check round trips within the accepted domain, rejection invariants and state-machine
properties. Preserve minimized regressions and deterministic seeds where supported;
arbitrary generation must respect valid preconditions, not assume every byte string
round-trips. Include malformed input separately.

For consequential trait ports, run common contract cases against fake and real
implementations under existing isolated tooling. Existing mockall mocks can expose
interaction failures, but cannot establish real adapter semantics. Use doctests for
public API examples and check applicable features/toolchain. If using `unwrap_err`,
remember the success type needs `Debug`; choose an assertion compatible with the
actual types instead of copying a noncompiling example.

Exercise blocked send/receive, worker failure and shutdown with bounded deadlines.
Record what was run and which features were included. This reference supplies no
verified loom, Miri, trybuild or Rust fuzz harness and makes no such coverage claim.
Those tools require a separate project-specific, available and authorized setup.
