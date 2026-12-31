# Python selection and approval

Read this when you need to approve Python or investigate an interpreter change.

## Interpreter approval

Use `kit.py python set PATH --root K` to preview an interpreter approval. Review
its requested path, resolved file, SHA-256 and previous pin, then repeat with
`--plan-id ID --exclusive-window` to apply. The locked apply checks the identity,
probes Python 3.13 or newer with an isolated five-second probe, and checks again
before writing the private `.ai-factory-state/host.json` record. An identical
approval is NOOP and preserves `approved_at`. The interpreter path may be a
trusted Homebrew symlink.

Run `kit.py python status --root K` to compare the recorded identity without
executing it. If it reports `interpreter changed` after an interpreter upgrade,
review a new `python set` plan before embedding or starting the interpreter.
Capture, dashboard reminders, archive workers and the capture worker use the approved
path by default when a pin exists; an explicit selector must agree with it.
Existing unpinned registrations retain their legacy selector requirements.
Ordinary rollback republishes a prior registration only when its recorded
interpreter identity matches the approved pin; recovery of an interrupted (pending)
rollback is exempt from approval but still refuses changed targets or invalid
backups. A dashboard rerun that changes only its
configuration does not need the pin to match; a reminder hook write does. An
interrupted worker-repair undo restores its files and configuration first and
leaves a worker stopped, with an explicit message, until the old interpreter is
approved again.

The comparison covers kit-initiated launches. The interpreter that starts
`kit.py` itself is chosen by the caller. External hook and launchd invocations
run the command already registered with their host. The exclusive window must
keep the approved interpreter and its trusted directories stable during use.

## How `bootstrap_host.py setup` selects Python

- No action runs until the Python is settled: the pinned one, `--python`, or the newest found that passes the trust check
  and is 3.13 or newer. Without a pin, when capture, its workers or the reminder already name an interpreter,
  setup pins only that one and only when you give it with `--python`.
