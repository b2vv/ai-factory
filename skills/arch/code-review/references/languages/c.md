# C review and testing

Extends: [base](base.md)

Select C through the [shared index](index.md). Establish the dialect, target widths, ABI, hosted or freestanding environment, build definitions and available library.

## Base rules

- R1: Check public arguments before use. Follow status values, short item counts and final flush or close errors through partial acquisition and cleanup. Save relevant error information before another call can replace it. (P7, J14–15, ERR33-C, C11 §§7.5, 7.21)
- R2: Check the promoted operands before computing counts, offsets or byte sizes. Reject invalid signs, excessive shifts and signed overflow. Prove intended unsigned wrap or prevent it. Check enum values against the wire contract. (J12, J17, INT30-C, INT31-C, INT32-C, C11 §§6.2.5, 6.3.1, 6.5)
- R3: Bound traversal, recursive depth, stack use including variable-length arrays, and peak heap demand. Test exhaustion and check allocation sizes before multiplication. For [resolved critical scope](index.md#critical-scope), show a stack bound, check for direct and indirect recursion, and trace allocation after initialization through callees and hidden growth. (P1–3, J3–5, J10, MEM35-C)
- R4: At each partial write, flush and close, distinguish what was accepted from what the storage contract guarantees after restart. Test interruption before acknowledging success. Check which cleanup and local state a nonlocal jump would bypass. (J11, C11 §§7.13.2.1, 7.21.5, 7.21.8.2, base R4)
- R5: Track the lifetime, alignment, effective type and bounds of each borrowed buffer. Match release to ownership, including failed reallocations. For shared data show synchronization between conflicting accesses. Do not rely on volatile for thread coordination. (J6–10, MEM31-C, CON43-C, C11 §§5.1.2.4, 6.2.4, 6.5, 7.22.3)
- R6: Test zero, maximum and first rejected lengths, truncated records, allocator failure and a late output error against independent expected bytes and status. Check that disabling assertions leaves required validation and effects intact. (P5, J16, PRE31-C, C11 §7.2, base R6)
- R7: Keep names local and expose shadowing. Parenthesize mixed operators, separate conflicting unsequenced accesses and move hidden writes out of short-circuit tests. Follow every cleanup label with the resources actually acquired. (P1, P4, P6, J11, J13, J18–19, J24–25, C11 §6.5)
- R8: Inspect macro expansions for repeated arguments and hidden dereferences. Follow conditional includes, pointer aliases and mutable callback slots to compatible prototypes and live contexts, including the unregistered case. (P8–9, J20–23, J26–31, PRE31-C, EXP37-C, C11 §§6.3.2.3, 6.5.2.2, 6.10)
- R9: Check external linkage, shared declarations, generated tables, target-specific entry points and excluded preprocessor branches before accepting an unused-symbol report. (J13, J31, C11 §§6.2.2, 6.2.7, 6.9, 6.10, base R9)
- R10: Record compiler, dialect, target, include paths, defines, translation units and library models. Show the analyzed configurations and any warnings excluded in generated or vendor headers. (P10, J1–2, base R10)

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates). No installation or execution follows from selection.

- Pin the actual `-std=` mode. Consider GCC or Clang `-Wall -Wextra -Wconversion -Wsign-conversion -Wshadow -Wvla -Wformat=2` and scoped `-Werror`.
- Try clang-tidy `cert-err33-c`, `bugprone-macro-repeated-side-effects`, `bugprone-sizeof-expression`, `misc-no-recursion` and `readability-function-size`. Use the recursion check only for adopted critical scope and inspect indirect calls separately.
- Evaluate GCC `-fanalyzer` with `-Wanalyzer-malloc-leak` and `-Wanalyzer-use-after-free`, Cppcheck `nullPointer` and Frama-C `-eva` for modeled sequential C.
- Separate ASan, TSan and MSan builds where supported. Use UBSan for selected undefined operations. Inspect gcov or llvm-cov branch evidence and optional MC/DC for designated decisions. Record unsupported or unrun checks as NOT_TESTED.

## Conceptual sources

- [Holzmann Power of Ten, P1–P10](https://spinroot.com/gerard/pdf/P10.pdf) and [JPL D-60411, J1–J31](https://ldra.com/wp-content/uploads/2021/06/JPL_Coding_Standard_C.pdf) inform the bounded-resource questions.
- [WG14 N1570, C11 clauses](https://www.open-std.org/jtc1/sc22/wg14/www/docs/n1570.pdf) are locators. Verify the edition used by the project.
- CMU SEI CERT C rule group locators for these original adaptations include [ERR33-C](https://cmu-sei.github.io/secure-coding-standards/sei-cert-c-coding-standard/rules/error-handling-err/), [INT30/31/32-C](https://cmu-sei.github.io/secure-coding-standards/sei-cert-c-coding-standard/rules/integers-int/), [MEM31/35-C](https://cmu-sei.github.io/secure-coding-standards/sei-cert-c-coding-standard/rules/memory-management-mem/), [CON43-C](https://cmu-sei.github.io/secure-coding-standards/sei-cert-c-coding-standard/rules/concurrency-con/), [PRE31-C](https://cmu-sei.github.io/secure-coding-standards/sei-cert-c-coding-standard/rules/preprocessor-pre/) and [EXP37-C](https://cmu-sei.github.io/secure-coding-standards/sei-cert-c-coding-standard/rules/expressions-exp/).
- Confirm versioned checks in [GCC warning options](https://gcc.gnu.org/onlinedocs/gcc/Warning-Options.html), [GCC static analyzer options](https://gcc.gnu.org/onlinedocs/gcc/Static-Analyzer-Options.html), [clang-tidy checks](https://clang.llvm.org/extra/clang-tidy/checks/list.html) and [Frama-C Eva](https://www.frama-c.com/fc-plugins/eva.html). Verify control coverage and analysis cutoffs.
