# Java: exceptions, executors and runtime bindings

Extends: [base](base.md)

Select via the [shared index](index.md). Confirm the installed JDK, release target,
build profile and test runner. The linked JDK 21 manuals are examples.

## Base rules

- R1: Trace checked and unchecked exceptions, interruption and exceptional `CompletableFuture` completion. Exercise try-with-resources when both the body and close fail, including the suppressed exception.
- R2: Check units, nullability and serialized enum codes. Use `Math.*Exact` or explicit range checks around narrowing and arithmetic before widening. For decimal amounts specify `BigDecimal` scale and rounding.
- R3: Inspect executor queue capacity, rejection behavior and running plus queued tasks. Pass the remaining budget to blocking calls and nested retries.
- R4: Stop a worker after commit but before acknowledgement. Check readiness on restart and the effect of replay with the same key.
- R5: Trace visibility via `synchronized` or `java.util.concurrent`, lock order and interruption policy. Observe executor termination after shutdown.
- R6: Parameterize faulting resources and invalid states in the existing runner. Use independent wire vectors for arithmetic and serialization.
- R7: Trace abrupt exits in catch/finally and effects inside stream pipelines or callbacks.
- R8: Check reflective targets, `ServiceLoader` registrations and deserialization filters for accepted types, size and depth.
- R9: Check DI, service metadata, serialization hooks and alternate build profiles before removing apparently unreferenced members.
- R10: Record the JDK, release target, generated sources, annotation processors, analysis packages and discovered tests.

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates).
Selecting this reference installs and runs nothing.

- [javac](https://docs.oracle.com/en/java/javase/21/docs/specs/man/javac.html) `-Xlint:all -Werror` for diagnostics in the chosen build.
- Error Prone [`CheckReturnValue`](https://errorprone.info/bugpattern/CheckReturnValue) and [`FutureReturnValueIgnored`](https://errorprone.info/bugpattern/FutureReturnValueIgnored) for selected ignored results.
- [NullAway](https://github.com/uber/NullAway/wiki/Configuration) `AnnotatedPackages` for scoped nullness. [SpotBugs](https://spotbugs.readthedocs.io/en/stable/bugDescriptions.html) `ICAST_INTEGER_MULTIPLY_CAST_TO_LONG`, `IL_INFINITE_LOOP`, `IS2_INCONSISTENT_SYNC` and `UPM_UNCALLED_PRIVATE_METHOD` are review signals.
- [PMD](https://pmd.github.io/pmd/pmd_rules_java_errorprone.html) `EmptyCatchBlock` and `CloseResource`. [Checkstyle](https://checkstyle.org/checks/metrics/cyclomaticcomplexity.html) `CyclomaticComplexity` is a prompt to inspect decisions.

Language semantics: [JLS exceptions](https://docs.oracle.com/javase/specs/jls/se21/html/jls-11.html),
[resource cleanup](https://docs.oracle.com/javase/specs/jls/se21/html/jls-14.html#jls-14.20.3),
[memory model](https://docs.oracle.com/javase/specs/jls/se21/html/jls-17.html),
[exact arithmetic](https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/lang/Math.html),
[executor queuing](https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/util/concurrent/ThreadPoolExecutor.html)
and [deserialization filters](https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/io/ObjectInputFilter.html).
