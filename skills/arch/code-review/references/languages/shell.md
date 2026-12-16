# Shell: status, argument boundaries and restart

Extends: [base](base.md)

Use the [index](index.md). Check the actual launcher before the suffix. Direct execution can select `#!/bin/sh` or `#!/usr/bin/env bash`. For `sh file` or `bash file` use the named interpreter. For sourced code follow the caller. Record the resolved implementation, version, mode and supported POSIX edition. Native zsh is outside these profiles. Mark the applicable sh/Bash profile UNKNOWN for zsh-only or unresolved conflicting evidence. [Shell Scripts][scripts], [sh, OPERANDS][sh], [Bash, INVOCATION and dot builtin][bash].

## Base rules

- R1: Trace the exit status of each required stage, substitution and child. Without `pipefail`, a successful final stage can hide a failed producer. With `pipefail`, an unnegated foreground Bash pipeline reports the rightmost failure or zero. For background completion, see R5. POSIX.1-2024 specifies the option. Check the target before relying on it. Where unavailable, stage and check critical steps separately. [POSIX §2.9.2][posix], [Bash, Pipelines and set -e][bash], [SC2155][sc2155].
- R2: Preserve argument boundaries with quoted expansions and `"$@"`. Justify any field splitting or pathname expansion. For literal lines check `IFS= read -r` and the input record contract. Validate decimal syntax and range before Bash arithmetic, where leading zero can mean octal and overflow goes unchecked. [POSIX §§2.6.5–6][posix], [read, DESCRIPTION][read], [Shell Arithmetic][arith], [Quoting][google].
- R3: Bound records, bytes and elapsed time even on a stalled or endless input. Budget attempts, backoff and cancellation together. Where available, check GNU `timeout` duration, grace, kill and status handling. A curl attempt started inside `--retry-max-time` can finish beyond it. Cap individual attempts and enforce the outer deadline. [POSIX §2.9.4][posix], [timeout, -k and Exit status][timeout], [curl, --retry-max-time and --max-time][curl].
- R4: Stage output in a private location created with checked `mktemp` on the destination filesystem. Register `trap` cleanup for owned paths on exit and relevant signals. Keep reruns idempotent. Preserve failure status and stop appropriately after a signal. Interrupt before and after publication, then rerun and check for stale state or duplicate effects even if cleanup never ran, as with [Linux signal(7), SIGKILL][sig]. [mktemp, -d][temp], [trap][built], [rename, RATIONALE and EXDEV][rename].
- R5: Identify competing writers and the protected interval. For util-linux `flock` check cooperation, filesystem support, bounded acquisition and inherited descriptors that keep locks alive. Track each background PID, propagate cancellation and inspect each `wait` result. Bare `wait` can lose individual failures. [flock(1), OPTIONS and NOTES][lock], [flock(2), DESCRIPTION][flock], [wait, DESCRIPTION and EXIT STATUS][wait].
- R6: In isolated fixtures feed an empty argument, whitespace, a literal wildcard and a leading dash. Assert the exact received argument vector. Fail a producer before a successful consumer, then force cleanup failure and assert the caller status and final files independently. [SC2086][sc2086], [Argument Injection][owcmd], [POSIX §§2.6 and 2.9.2][posix], [trap][built].
- R7: Trace `set -e` and Bash `ERR` exceptions in tests, negation, AND/OR lists and pipelines. A function used as an `if` condition can continue after an inner failure. Check subshell status and lost variable changes. Bash normally clears `-e` in command substitution outside POSIX mode unless `inherit_errexit` is set. Check critical operations explicitly. [Bash, set, trap, COMMAND EXECUTION ENVIRONMENT and shopt][bash], [SC2310][sc2310], [SC2311][sc2311].
- R8: Keep untrusted data out of `eval`, shell command strings and executable selection. Prefer fixed commands, allowlisted operands and `--` where supported. Quoting alone still permits options. Flag `curl | sh` because execution can begin before complete download and verification. Verify the full artifact against an independently trusted identity before authorized execution. [Eval][google], [Defense Option 3][owcmd], [curl, DESCRIPTION][curl], [sh, STDIN][sh], [Verify, signatures][verify].
- R9: Before deleting a helper, trace direct launchers, sourced files, PATH resolution and trap callbacks. Resolve dynamic includes against supported environments or record the reachability gap. [Bash, COMMAND SEARCH AND EXECUTION][bash], [dot and trap][built], [SC1090][sc1090].
- R10: Record the dialect passed to each tool, option state, versions, source coverage and exclusions. Check POSIX paths for nonportable Bash constructs such as array references and `[[ ... ]]`. Exercise each supported shell separately with its actual utilities. [shellcheck, --shell and --enable][scman], [SC3054][sc3054], [SC3010][sc3010], [checkbashisms, DESCRIPTION][bashisms].

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates).
Selecting this reference installs and runs nothing.

- ShellCheck [--shell=sh or --shell=bash][scman] per target. [SC2086][sc2086] splitting/globbing, [SC2162][sc2162] read escaping, [SC2155][sc2155] declaration masking status, [SC2030][sc2030] subshell modification, [SC2064][sc2064] early trap expansion, [SC2294][sc2294] eval on argument arrays and [SC3054][sc3054] array references in sh. Enable optional `check-set-e-suppressed` explicitly for [SC2310][sc2310] conditional calls and [SC2311][sc2311] substitutions.
- [Bash set -n][bash] via `bash -n` for noninteractive syntax checking. [checkbashisms -p][bashisms] for possible portability issues, accounting for Debian policy and tool version. Confirm findings on the intended target.
- [shfmt -d with -ln posix or -ln bash][shfmt] for formatting differences only. No correctness credit.

[scripts]: https://www.gnu.org/software/bash/manual/html_node/Shell-Scripts.html
[sh]: https://pubs.opengroup.org/onlinepubs/9799919799/utilities/sh.html
[bash]: https://man7.org/linux/man-pages/man1/bash.1.html
[posix]: https://pubs.opengroup.org/onlinepubs/9799919799/utilities/V3_chap02.html
[sc2155]: https://www.shellcheck.net/wiki/SC2155
[read]: https://pubs.opengroup.org/onlinepubs/9799919799/utilities/read.html
[arith]: https://www.gnu.org/software/bash/manual/html_node/Shell-Arithmetic.html
[google]: https://google.github.io/styleguide/shellguide.html
[timeout]: https://www.gnu.org/software/coreutils/manual/html_node/timeout-invocation.html
[curl]: https://curl.se/docs/manpage.html
[temp]: https://www.gnu.org/software/coreutils/manual/html_node/mktemp-invocation.html
[built]: https://www.gnu.org/software/bash/manual/html_node/Bourne-Shell-Builtins.html
[rename]: https://pubs.opengroup.org/onlinepubs/9799919799/functions/rename.html
[lock]: https://man7.org/linux/man-pages/man1/flock.1.html
[flock]: https://man7.org/linux/man-pages/man2/flock.2.html
[wait]: https://pubs.opengroup.org/onlinepubs/9799919799/utilities/wait.html
[sc2086]: https://www.shellcheck.net/wiki/SC2086
[owcmd]: https://cheatsheetseries.owasp.org/cheatsheets/OS_Command_Injection_Defense_Cheat_Sheet.html
[sc2310]: https://www.shellcheck.net/wiki/SC2310
[sc2311]: https://www.shellcheck.net/wiki/SC2311
[verify]: https://curl.se/docs/verify.html
[sc1090]: https://www.shellcheck.net/wiki/SC1090
[scman]: https://manpages.debian.org/testing/shellcheck/shellcheck.1.en.html
[sc3054]: https://www.shellcheck.net/wiki/SC3054
[bashisms]: https://manpages.debian.org/testing/devscripts/checkbashisms.1.en.html
[sc2162]: https://www.shellcheck.net/wiki/SC2162
[sc2030]: https://www.shellcheck.net/wiki/SC2030
[sc2064]: https://www.shellcheck.net/wiki/SC2064
[sc2294]: https://www.shellcheck.net/wiki/SC2294
[shfmt]: https://manpages.debian.org/testing/shfmt/shfmt.1.en.html
[sig]: https://man7.org/linux/man-pages/man7/signal.7.html
[sc3010]: https://www.shellcheck.net/wiki/SC3010
