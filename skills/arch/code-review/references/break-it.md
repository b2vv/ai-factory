# Ways to break it

For tests at agreed seams and for review, choose lines that fit the change.
An audit covers every line, including the final six questions.
Use Prediction, Sensitivity and Reach as methods on the other lines without separate audit rows.
For Deviations and Combinations, name the cases tried and leave the rest not checked.
Read each case on a line before marking it clean.
Keep separate outcomes for unread cases and reasons for exclusions.
These ideas give no permission to run checks or change files.
Follow the calling procedure for access, evidence, verdicts and delivery.
Keep the [coverage and mutation rules](behavior-coverage.md). There is no target number of findings.

## Promises and people

- Decision. Does the code follow the latest decision? Example. A retired option still takes effect.
- Design. Does the code follow the design? Example. Two stages share a buffer meant for one.
- Contract. Does the result match the promise? Example. A read changes its input.
- Siblings. Follow the [closing check](../../../../ai-factory/review-handoff.md#closing-check). Example. Only one of two callers checks the limit.
- Roles. Check who may act. Example. A read-only user can replace a value.
- Claims. Turn each claim in a name, comment, message or document into a check. Which promise fails? [Consistency](https://developsense.com/blog/2012/07/few-hiccupps)
- Omissions. Look for missing code. Which branch, caller, guard or cleanup is absent? [Mutation limits](https://homes.cs.washington.edu/~rjust/publ/mutants_real_faults_fse_2014.pdf)

## Values and boundaries

- Units. Do units agree? Example. A delay in ticks becomes seconds.
- Limits. Check both ends of the range. Example. The last slot is unreachable.
- Rounding. Where does precision drop? Example. Rounded parts exceed the total.
- Time. Check the clock and the boundary. Example. A counter wraps during a wait.
- Empty. Try an empty input. Example. A scan reads the first element of an empty list.
- Absent. Trace a missing value. Example. A missing reading becomes zero.
- Counts. Try zero, one, many and values just inside and outside each limit for outputs too. Where does the rule switch? [Test strategy](https://developsense.com/htsm)
- Deviations. Vary each input, output and step. What if it is missing, extra, larger, smaller, partial, different, reversed, early, late, misplaced, brief or prolonged? [Guide words](https://ntnu.edu/documents/624876/1277591044/chapt09-hazop.pdf) [Duration](https://arxiv.org/html/2503.12043)
- Combinations. Change one factor at a time, then in pairs and in threes for serious risks. Which interaction defeats a check? [NIST](https://nvlpubs.nist.gov/nistpubs/legacy/sp/nistspecialpublication800-142.pdf)

## Events and shared state

- Late. Trace a delayed result. Example. An old answer overwrites a newer one.
- Races. Vary the order of competing steps. Example. Two writers claim the last slot.
- After change. Trace dependent state. Example. A lookup returns the old size.
- After removal. Follow remaining references. Example. A timer still calls a removed handler.
- Sequence. Rearrange two or three events such as restart, disconnection and a settings change. Which sequence loses work? [Event sequences](https://files.usenix.org/s3fs-public/cdn/osdi14-paper-yuan.pdf)
- Interference. Put another writer between check and use. Can values that belong together fall out of step? [Concurrency](https://www.cs.columbia.edu/~junfeng/09fa-e6998/papers/concurrency-bugs.pdf)

## Failure and recovery

- Failure. Follow the error to the caller. Example. A failed write reports success.
- Partial success. Check what survives and what the caller learns. Example. A batch skips its unfinished tail.
- Repeat. Trace the same input twice after success and after partial success. Example. A retry adds the same amount twice.
- Recovery. Force the error for each important handler within allowed tests. Does recovery finish or merely log the error? [Error handling](https://files.usenix.org/s3fs-public/cdn/osdi14-paper-yuan.pdf)
- Timeout. Assume the outcome is unknown. What if the work finished but the reply was lost? [Timeouts](https://builder.aws.com/content/3EumjoZascWd1oZiEgL8ORlv3qE/timeouts-retries-and-backoff-with-jitter)
- Restart. Stop between lasting changes at each possible gap. Who repairs the incomplete state on restart? [Crash recovery](https://files.usenix.org/s3fs-public/cdn/osdi14-paper-pillai.pdf)
- Storage. Read the program’s own old, damaged or half-written records. Which values does it trust too soon? [Write failures](https://files.usenix.org/s3fs-public/cdn/osdi14-paper-pillai.pdf)
- Duration. Follow a long sequence without a reset. What accumulates or leaks into later steps? [Strategy](https://developsense.com/htsm)
- Pressure. Limit a scarce resource or slow a dependency. How do layers multiply retries under load? [Retries](https://builder.aws.com/content/3EumjoZascWd1oZiEgL8ORlv3qE/timeouts-retries-and-backoff-with-jitter)

## Independent checks

- Duplicate calculation. Compare both results. Example. Two paths compute different offsets.
- Prediction. Write the expected result and its source before reading tests or running code. Who else says it is right? [Test oracles](https://discovery.ucl.ac.uk/id/eprint/1471263/1/06963470.pdf)
- Unknown answer. Check a relation between runs. Does a round trip restore the input or a rearrangement preserve the total? [Related runs](https://eprints.whiterose.ac.uk/110335/1/segura16-tse.pdf)
- Comparison. Try a simple independent calculation. What explains any difference? [Properties](https://fsharpforfunandprofit.com/posts/property-based-testing-2/)
- Sensitivity. In an authorized copy, reverse a condition or remove a step. Which test detects the change? [Mutations](https://homes.cs.washington.edu/~rjust/publ/mutants_real_faults_fse_2014.pdf)
- Reach. Use coverage only to locate untested paths. Which risky branch never ran? [Coverage limits](https://www.cs.ubc.ca/~rtholmes/papers/icse_2014_inozemtseva.pdf)

## Is the accepted behavior right?

A test, snapshot or old version records an expectation. It cannot establish correctness alone.

- Did the author copy the output into the test or derive it from a requirement? [Characterization](https://michaelfeathers.silvrback.com/characterization-testing)
- Would the test fail if this exact behavior were wrong? [Tests that preserve faults](https://arxiv.org/abs/2610.11835)
- Which independent source supports the result, such as a contract, a physical limit or a stated user goal?
- Does another path or the documentation contradict it?
- Who loses what if this behavior stays?
- Does a current accepted decision call for this odd result?

An accepted decision counts as an independent source. Without an independent source, the case is neither clean nor a bug.
Keep it unclear or refer it to the owner through the calling procedure.

Look for a guard elsewhere first. State the reachable trigger, wrong result, who suffers and the source that says it is wrong.
A broken contract harms its caller.
If any part is missing, keep it unclear and name the gap.
