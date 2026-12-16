# C++ review and testing

Extends: [base](base.md)

Select C++ through the [shared index](index.md). Confirm the dialect, standard library, ABI, exception and RTTI policy for each target.

## Base rules

- R1: Trace exceptions or error values through RAII cleanup. Provide an observable operation for fallible finalization. Keep destructor failures from escaping, check every noexcept boundary for termination and translate failures at incompatible interfaces. (DCL57-CPP, ERR55-CPP, ERR59-CPP, CG E.12, E.16, AV 208, [except.terminate])
- R2: Determine the promoted operand types and range before arithmetic. A later static_cast cannot repair signed overflow or prove a narrowing conversion safe. Check signed counts before comparison with container sizes. (CG ES.46, [conv.prom], [expr.arith.conv], [expr.pre], [conv.integral], [expr.static.cast])
- R3: Budget element count, capacity, nested allocations, temporary storage and work per comparison. A vector reserve can allocate and invalidate handles. Later growth remains possible. For [resolved critical scope](index.md#critical-scope), show a stack bound, check for direct and indirect recursion, and trace allocation after initialization through constructors, containers and other implicit growth. (P1–3, J3–5, J10, CTR51-CPP, AV 119, AV 206, [vector.capacity], [alg.sort])
- R4: State the exception guarantee for each mutation. Inject failure after partial construction and after publication. RAII can release acquired resources during unwinding while an external effect survives. Check restart and replay independently. (ERR56-CPP, CG R.1, [except.ctor], base R4)
- R5: Follow owners, views and captured references through moves and shutdown. Justify atomic memory orders with the required happens-before edges. For C++20 std::jthread, show how a stop request wakes blocked work and how joining finishes before dependencies die. (CG CP.22, CP.100, [basic.life], [atomics.order], [intro.races], [thread.jthread.cons])
- R6: Exercise the actual template specializations and supported error modes. Inject allocation or construction failure, force vector growth and stop a blocked worker. Check output and destruction counts without using invalidated handles. (CTR51-CPP, ERR56-CPP, [temp.inst], [thread.stoptoken], base R6)
- R7: Trace overload resolution, implicit conversions, macro arguments and destructor effects at early exits. Check whether a logical operator calls an overload before relying on short-circuit behavior. (J18–20, CG E.16, [over.match.oper], [expr.log.and], [cpp.replace])
- R8: Identify instantiated and virtual targets, callback signatures and capture lifetimes. Where RTTI is enabled, exercise a failed dynamic_cast to pointer (null) or reference (std::bad_cast) under the actual exception policy. (CG C.146, [temp.inst], [class.virtual], [expr.call], [expr.dynamic.cast])
- R9: Check the one-definition rule across translation units, especially macro-dependent inline and template definitions. Search explicit instantiations, virtual overrides and registration code per linked configuration before removal. ([basic.def.odr], [temp.inst], [cpp.cond], base R9)
- R10: Record compiler and library versions, dialect, ABI options, exception and RTTI modes, linked targets and specializations actually analyzed. Identify skipped template bodies and duplicate analyzer aliases. (P10, J2, [temp.inst], base R10)

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates). Selection runs nothing.

- Pin the project’s `-std=` mode. Consider GCC or Clang `-Wall -Wextra -Wconversion -Wsign-conversion -Wshadow -Wvla -Wformat=2` and scoped `-Werror`.
- Evaluate clang-tidy `cert-err58-cpp`, `bugprone-use-after-move`, `cppcoreguidelines-narrowing-conversions`, `cppcoreguidelines-owning-memory` where annotated, `misc-no-recursion` and `readability-function-size`. Scope the recursion check to the adopted critical paths. Inspect destructor and indirect edges manually.
- Try Cppcheck `nullPointer`, ASan for lifetime errors, UBSan for selected operations, TSan for observed races and MSan for uninitialized reads with instrumented dependencies. Use separate compatible builds. Inspect gcov or llvm-cov results per instantiation and configuration where available, including optional MC/DC. Record unrun checks as NOT_TESTED.

## Conceptual sources

- [Holzmann Power of Ten, P1–P10](https://spinroot.com/gerard/pdf/P10.pdf) and [JPL D-60411, J1–J31](https://ldra.com/wp-content/uploads/2021/06/JPL_Coding_Standard_C.pdf) are C sources, adapted here to scoped C++ questions.
- [JSF AV C++ Rev C, AV 119, 206, 208](https://www.stroustrup.com/JSF-AV-rules.pdf) locates motivations for phase limits and error-boundary review. Apply the project's own error model, including its policy on exceptions.
- [C++ Core Guidelines, CG IDs](https://isocpp.github.io/CppCoreGuidelines/CppCoreGuidelines) and the [C++ working draft, bracketed clause names](https://eel.is/c++draft/) are locators. Verify the deployed dialect.
- CMU SEI CERT C++ rule group locators for these original adaptations include [DCL57-CPP](https://cmu-sei.github.io/secure-coding-standards/sei-cert-cpp-coding-standard/rules/declarations-and-initialization-dcl/), [CTR51-CPP](https://cmu-sei.github.io/secure-coding-standards/sei-cert-cpp-coding-standard/rules/containers-ctr/) and [ERR55/56/58/59-CPP](https://cmu-sei.github.io/secure-coding-standards/sei-cert-cpp-coding-standard/rules/exceptions-and-error-handling-err/).
- Resolve IDs and support in [GCC warning options](https://gcc.gnu.org/onlinedocs/gcc/Warning-Options.html) and [clang-tidy checks](https://clang.llvm.org/extra/clang-tidy/checks/list.html) for the pinned toolchains.
