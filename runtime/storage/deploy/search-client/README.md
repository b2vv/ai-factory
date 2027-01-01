# Read-only archive search client

Optional `search-client` source component. This does not install a route, create a
grant, change capture, or prove native agent invocation. Python standard library;
no storage/operator/capture component is required by the client itself.

## Configuration and access

Only adjacent `search-routes.json` maps an alias to a project, expected search
principal, explicit credential format and loopback port. The example is deliberately
non-runnable. Local configuration and credentials must stay outside this portable
source/package. After explicit installation, create the configuration through the
normal authorized setup process, using only an existing verified search-only grant.
A JSON file shape or a historical principal name does not prove current rights.
`kit.py project install` with a host archive configuration writes a `split` route for each
project it enrolls (alias = project name), from the search-only grant it has just issued,
and `project remove` deletes it after revoking that grant.

Each route has `project_id`, `principal_id`, `port`, and `credential_format`:

- `json`: exactly one `credential_file` pointing to JSON with `principal_id`,
  positive int64 `epoch` and `secret`. Principal must match the route.
- `split`: exactly `secret_file` and `epoch_file`; the expected principal is in the
  route. Both files must already belong to that same verified search binding.
  Each accepts at most one trailing LF or CRLF. Other whitespace is rejected.
  Epoch is ASCII decimal digits, value 1..9223372036854775807. Secret is 16..4096
  printable non-space ASCII characters. JSON secrets use the same value limits.

No format/path fallback, copying of secrets, key creation or retry after denial
exists. Split files are read separately, not as an atomic rotation snapshot. A
concurrent rotation may cause a denied request; stop and re-establish the binding
through its authorized setup, never try another credential automatically.

Configuration must be an owned regular file, not writable by group/others.
Secrets and JSON credentials must additionally have no group/other permissions
(0600 or 0400). A split epoch is public grant-version metadata: it may be readable
by group/others (0644), but must remain owned and not writable by them.
All configured path components are opened without following symlinks. Paths must
be absolute and canonical, without `..`. JSON/split shapes cannot be mixed.

The client is an ordinary same-user process, not a privileged broker or independent
server authentication. It assumes the intended service owns its configured loopback
port. Credential access denied by the harness remains denied: stop that action and
resolve the supported approval/setup path. Never substitute a capture, operator or
foreign-project key. This helper is not a way to disguise a denied operation.

## Command and result contract

After explicit installation and verified binding only:

    python3 -I /absolute/installed/client/archive_search.py project-c 'staff tidy'

An optional `--cursor` resumes the same project/query. No URL, method, credential
path, header, proxy or environment-variable override is accepted. HTTP is only to
the configured `127.0.0.1` port and `/v1/search/query`; redirects and proxy variables
are not used. A loopback address assumes the intended local service owns that port;
it is not independent server authentication.

`X-Principal-Id`, `X-Grant-Epoch`, and `X-Secret` are built in process memory. Secrets
are not passed in subprocess arguments, URLs, logs or reports. The client creates
no subprocess and writes no credential copy. It rejects a known credential echoed
verbatim in a successful response; it is not a general archive-content secret scanner.

Queries are transmitted unchanged using URL encoding. PostgreSQL `simple` parsing
ANDs query lexemes. Quotation marks are not a phrase operator. ASCII hyphen compounds,
numeric negative-looking lexemes and Unicode dashes differ. Do not silently turn
hyphens into spaces or claim that all multiword queries fail.
Servers running storage package 0.11.0 or later can find names inside paths.
Older servers can treat a path as one word. Search for the whole path as written
or another word from the text on those servers.

To find `repo/archive-backups`, search for the complete name `backups`.
A prefix like `back` misses it. Separators within a parsed word must match
literally, so `local/ops` misses `local.ops`. Query words can occur in different
paths. Names written entirely in Cyrillic work. PostgreSQL can split names
that mix ASCII and accented letters, so `café` misses `/x/CAFÉ/file`.

Queries with more than 16 distinct words use only full-text search.
PostgreSQL skips words of 2,047 bytes or more in both text and queries.
Try another indexed word if a long path disappears. A snippet may show the start
of a record when the literal query is absent. After a server upgrade or rollback,
restart saved searches without a cursor to include rows already passed.
Switching between servers before 0.11.0 and servers on 0.11.0 or later in either
direction causes HTTP 400 for saved ordinary and document search cursors.

For a recent search, save the JSON to a private file and read selected fields.
Dense text can expand to about 90 MB in JSON.

    umask 077
    mkdir -p .scratch
    result=$(mktemp .scratch/results.XXXXXX) || exit 1
    python3 -I /absolute/installed/client/archive_search.py example 'decision' --recent --max-hits 10 > "$result"

`--max-hits N` takes a positive integer and works with both search orders. The client keeps the
whole page that brings the count to at least N. If another page remains, it stops
with `stop_reason=hit_limit` and a cursor. On the last page, exhaustion or a source
gap takes precedence. Resume with the same project, query and order. Repeat
`--recent` with `--cursor` for a recent search. Each run starts its own hit count.

`--recent` requests `time_field=conversation_time`. Each turn uses its source event
time when available and its archive intake time otherwise. Rows missing both
times are excluded. If an older server returns HTTP 400 with the exact error
`unknown time field` on the first request, the client retries once with
`time_field=captured_at`. In that order, late arrivals appear at intake time.
Check the result's `time_field` for the order used. A server upgrade can invalidate
an intake-order cursor. Restart without the cursor if the server rejects it.

Each page must confirm the requested field, `sort=recent`, an empty `since`,
`unknown_times=excluded`, `consistency=committed_upper_bound_live_authorization`
and a Boolean `incomplete`. Access checks stay live.
If recent search returns no hits, run an ordinary search to include undated rows.
To see turns captured since the first page, start again without the cursor.

If any accepted page reports `incomplete=true`, the result keeps `source_gap=true`
even if later pages are clean. Keep this warning across runs when resuming.
At the end of the traversal, a gap gives `stop_reason=source_gap` and an empty
cursor. Earlier stops keep their own reason. A recent HTTP 503 gives
`recent_unavailable`. The index may be behind, rebuilding or unavailable.
Retry later or run an ordinary search separately. For HTTP 409
(`recent_restart`), start again without the cursor. Both errors exit 1.

During a rebuild, the service clears the index first. An ordinary search can
exhaust a partially rebuilt index. The worker starts a rebuild when the checkpoint
is missing or the generation or policy changes.

Invalid arguments print usage to standard error and exit 2 before any request.
A search writes one strict JSON object to standard output:

- Exit 0 / `status=exhausted`: terminal cursor reached in this live traversal.
- Exit 2 / `status=incomplete`: page, time, byte or hit limit reached,
  or a source gap at the end of a recent search.
- Exit 1 / `status=error`: denied/unavailable route, credential mismatch, HTTP error,
  network failure, malformed response, cursor cycle or other explicit refusal.
- `hits` and `snippets` contain only validated, completed pages; `returned_count`
  counts returned hit occurrences, not an exact global total or unique-message count.
- `pages` counts completed pages. `next_cursor` points after the last completed page
  (or is the caller's validated starting cursor when none completed). It can be reused
  with the same project, query and order unless the server requests a restart. A failing/oversized page is not silently skipped.
- `traversal_complete` never means complete capture, current indexing or a snapshot.
  `capture_completeness` and `index_freshness` remain `unknown`; `total_exact=false`.

The network traversal budget is 10,000 pages / 15 seconds, with at most 4 seconds for
one request, 16 MiB per page and 32 MiB across response bodies. These are transport
budgets, not a whole-process memory/CPU guarantee. File lookup, parsing and output
are bounded separately by input sizes; there is no background daemon or retry loop.
Empty intermediate pages are followed. 401/403 and redirects are not retried.

Strict UTF-8 JSON is required. Duplicate keys, NaN/Infinity, overflowed floating
numbers, unpaired surrogates, raw control characters and malformed/truncated HTTP
framing fail closed. No `strict=False`, `unicode_escape` or manual unescaping exists.
Standard escaped newlines round-trip as ordinary text. HTTP errors are reported
without echoing response bodies or low-level exception details.

## Verification and boundaries

Run `python3 -B -m unittest discover -s runtime/storage/deploy/search-client -p
 test_archive_search.py -v` from the source root (join the displayed command onto
one line), or use `python3 -B -m unittest -v test_archive_search` in this directory.
The aggregate fixture runner includes this suite when the component is present.
Tests use temporary synthetic private files and ephemeral loopback servers, never
production credentials, the storage databases or port 8780.

Wire validation requires string Provider, SourceInstance, SessionID, MessageID,
ParentID and Text for every project-scoped hit. Empty legacy strings are allowed;
they do not imply provenance or parent completeness. Snippets must reference a hit's
four-part identity and supply text/basis strings and match/truncated booleans.
Unknown optional server fields remain data, not instructions or authority.

Fixture success proves helper behavior only. Package integrity, installation,
current search-only authorization, live own-project HTTP search and native agent
invocation are separate gates. No credentials, host routes, server changes, hook
trust or rollout are enabled by shipping this component. No exact global total,
complete historical absence, freshness or complete capture is inferred from a
terminal cursor or a zero-hit result.
