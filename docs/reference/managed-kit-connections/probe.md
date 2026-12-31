# Capture probe

Read this when you need to send a synthetic record and check its receipt.

## Send a synthetic record

```sh
python3 -B tools/bootstrap_host.py check --home /absolute/home --kit /absolute/kit --probe --project NAME
```

Choose one listed project by name or checkout path. **The records stay in the archive for good.**
Each eligible hook can send an older queued turn and increase its attempt count.
The probe leaves a receipt in the queue. Claude also adds a line to the project's status file.
The command removes its temporary transcript. Codex still needs owner trust.
A synthetic hook call cannot confirm it.

The probe needs an answering archive, a valid search route and the kit's global Claude hook.
The hook command must match its registration and use a trusted interpreter. A Python pin is optional.
The search client uses the interpreter in the Claude registration.
The probe runs each eligible hook once. It waits up to three minutes per live queue for the specific receipt,
then up to three minutes for search. Both records share a random marker.
A slow page retries from the same cursor. If traversal times out before a complete pass,
the acknowledged record stays DELIVERED. A cursor cycle fails the search.
The summary counts verified records. JSON reports VERIFIED when every eligible provider
passed and no problem or waiting step remains.
Every other listed search grant must be refused for the selected project.

| Result | Meaning |
| --- | --- |
| VERIFIED | Search found the marker in the expected project, provider and session. |
| DELIVERED | The archive acknowledged the turn. Search could not finish in time. |
| NOT_FOUND | A complete search missed the acknowledged turn and the search time ran out. |
| QUEUED | Delivery is pending. Check the count ahead of this turn and the worker. |
| NOT_PROBED | The provider is off, external or missing a prerequisite. |
| FAILED | A hook, queue or search request failed. |

Exit 1 means a problem or refusal. This includes a queued probe without a live worker
and a run with no eligible provider. Exit 3 means only waiting steps remain.
Exit 0 means every required check passed. Review external and optional rows in the summary.
Run `setup` to preview repairs or use the action in the affected row.
