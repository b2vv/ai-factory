# Storage beta contract and evidence limits

This is an owner-authorized default-off beta (owner decision 2026-12-01, task T43), not full
acceptance. The beta label stands on the recorded independent storage review: eight Codex rounds, the
last with verdict FIT and no blocking findings (2026-12-01). The background worker reclaims
the WAL automatically, backed by a durable receipt journal. Backups, restore and the
backup-dependent workflow rollback were split off to T44 and are enabled there (2026-12-03); their
independent review state is in storage_acceptance. Publication does not activate real capture or
databases.

## Archive query and receipts

Archive queries use a total order of session, sequence, source instance and message
ID. Mongo performs an indexed keyset scan with at most 1000 records / 8 MiB per
window and an operation deadline. A response contains at most the requested limit
(default 100, maximum 1000). Filtering and retention run before exposing records.
`next_cursor` is an authenticated encrypted continuation bound to project and
filters. Follow it even when a filtered window has no hits. `total_exact` is false: there is no cross-store snapshot count. For compatibility,
`total` and `observed_matching_count` are returned only when the first raw window
is terminal; they count matching authorized records observed in that window, not
a global exact total. `total_basis` is `observed_authorized_window`. Search is
labelled `literal_substring_nfc_casefold`: NFC and Unicode case folding affect only
comparison copies, never original payload or identity bytes. This is not tokenized
full-text or stemming. Mixed English/Ukrainian synthetic fixtures use Unicode escapes
in the English-only source tree. Offset
compatibility is limited to the bounded first window. This is live pagination,
not a snapshot across concurrent additions or deletions.

Receipt identity is the canonical JSON tuple of project, source instance, session
and message ID. Legacy WAL aliases remain resolvable while retained. Archive
lookup distinguishes real errors from absence. Foreign project receipt lookup
returns not_found on all paths, including a BLOCKED journal. Health ingestion
counters require the operator secret. `processed` means checkpoint-covered, not
archive committed: quarantine can be processed while remaining durably retained.

## Control failures and helpers

A control persistence error can follow durable acceptance. HTTP reports 503 and
an unknown outcome; restart reconciles the control WAL before serving authority.
It is not safe to interpret the error as proof that an operator-requested grant
was never accepted. All runtime authority readers must honor control BLOCKED.

`cmd/identity-operator` accepts one bounded JSON request on stdin and operates on
the same control state under the exclusive process lock. Operations are status,
project, enroll, consent, grant and revoke. It needs no Docker or running API.
It cannot run concurrently with a server holding that control directory. The
same-OS-user trust boundary applies; secrets must not be supplied in command-line
arguments or recorded in transcripts. Python identity/token tooling remains
separate and does not become a second registry.

## Workflow cutover

`cmd/workflow-operator` performs an explicit offline cutover using `-state`,
`-document`, `-revision`, `-to`, `-dsn-file`, `-edits-frozen` and a project UUID.
For this offline helper the server must be stopped for the same control directory; external editing of
the dedicated workflow file must remain frozen until completion. A supplied
revision is the SHA-256 of the complete file. PostgreSQL credentials come from an
owner-only bounded file and are not echoed.

The v1 dedicated generated Markdown document contains canonical JSON task rows:
ID (stable nonempty string), Version (positive integer), and Fields (string map).
The document checksum covers the complete structured block. Human prose belongs
in a separate file. Noncanonical documents, manual edits and source-revision
changes are rejected. This does not import arbitrary existing task/stage/gate
Markdown formats; arbitrary-format adapters remain open. The operator can refresh this dedicated
Markdown-authoritative index using `-to index`, without changing authority. The
source revision is verified before and after the transaction; removed entities
leave the derived index. Task, stage and gate rows can carry stable IDs and their
kind/links in Fields. This is not a parser for unrelated Markdown conventions.

`GET/PUT /v1/workflow/task` provides scoped reads and fenced PG writes. Reads from
Markdown-owned projects report the index as potentially stale. Concurrent CAS,
stale epochs, project-specific revoke and backend errors are integration tested.

An authenticated operator can also use `POST /v1/workflow/cutover` on the running
server with project, dedicated document path, revision, destination, expected
authority epoch and explicit edit-freeze confirmation. Agent grants cannot invoke
this route. It keeps the shared server running and revokes only the selected
project on opt-out. Paths refer to explicitly operator-mounted server files.

A cutover holds the same authority fence as writes, verifies actual import/export
bytes, persists a receipt, then persists the flip in the single control WAL.
Receipt-only recovery retains old authority. Exported file bytes alone do not
transfer authority. PostgreSQL import is transactional; CAS cannot create a row
against a nonzero expected version or skip versions. Read errors are not absence.
The return to Markdown revokes workflow access for that project while preserving
other projects on a multi-project grant. Explicit grant reissue can authorize new
access. The old Manager EnablePG/DisablePG methods are in-memory fixture helpers;
they are not the durable production cutover entry point.

## Backup and restore

Enabled by T44 (2026-12-03; independent review recorded 2026-12-06, final round FIT): `cmd/backup-operator` (create, restore,
expire) and the migration-operator workflow rollback. A restore or rollback talks to each destination
over exactly one physical connection for the whole run: a single-host PostgreSQL DSN whose pool holds
one connection that never expires and refuses every later one, and a Mongo client limited to one
application connection whose dialer refuses every dial once a second connection is created or the
first is lost. A reconnect therefore fails the run instead of reaching another server behind the same
name. The PostgreSQL endpoint must pin the backend session (a direct server connection or session
pooling): the connection records its backend session (process id, server start time, server address and
port) when it is made, every statement of the run is sent in a transaction whose first statement
re-reads it, and a transaction that reaches another session is refused before its own statements, so a
transaction-pooling endpoint fails the run instead of handing a transaction to another server. A
statement outside such a transaction is refused by the connection itself. The Mongo client reads from the primary, writes with majority write concern and journaling,
and refuses a server that is not a writable primary (a direct connection to a secondary); a node that
stepped down after that check fails at the first claim write, before any PostgreSQL write. An archive
collection named `storage_maintenance*` is refused. Restore order, all before the first database write
of any kind: whole-snapshot verification; inspection-only use of the clients (no index creation, no
migrations; an unprovisioned database is an empty destination); current authority; refusal of any
project with archive metadata active (the logical format holds plain records only; use the coordinated
recovery set below); empty destinations; a check that both users can keep claims (PostgreSQL: the claim
table exists in the reviewed shape with SELECT, INSERT, UPDATE and DELETE, or the role may create it in
its schema; an existing table is used as it is, with no DDL, so a role with schema USAGE and those four
privileges on an administrator-created table needs no CREATE; a table of an earlier shape must be
dropped first; Mongo: `find`, `insert` and `remove` on `storage_maintenance_claims`); then one
shared-ledger `restore` intent for the planned rows plus a fixed schema allowance, the receipt-journal
rewrite and the claims this run still has to write. Before admission the restore writes only
in its own state (a ledger refresh) and its own hold beside the input backup (below); a refusal removes
the hold and reports `refused_before_any_database_write`.

Claims and stages. Each attempt draws a random 16-byte nonce N. A claim is a row in
`storage_maintenance_claim (nonce, op)` or a document `{_id: nonce, op: key}` in
`storage_maintenance_claims`, where op is the intent key. A restore records the stage `claiming:N` in
its intent, writes claim N to Mongo and then to PostgreSQL, records `claimed:N`, and only then writes
the archive-only marker, reconciles the receipt journal (entries of restored projects the restore does
not write back unchanged are retired, their traffic kept in the lifetime totals), creates the indexes,
applies the migrations and writes the rows. A retry whose stage is empty or `claiming:N` wrote nothing
but claims: it is admitted again (empty destinations, capacity). Every admission draws a new nonce, so a
nonce is published by one admission only: a `claiming:N` retry reads which destinations it reaches
carry claim N, credits those claims, removes them after admission (reading back that they are gone, so
a DELETE a table policy, rule or trigger turns into nothing stops the run) and claims both destinations under
a new nonce. Claim N may also sit on destinations the interrupted attempt reached; it never proves the
retry. A retry at `claimed:N` continues only when both destinations carry
claim N; a claim of an earlier attempt (another nonce) does not count, so neither a routing change nor
a leftover claim lets another deployment resume or finish the intent. From then on every PostgreSQL
transaction of the run (inventory, preflight, migrations, rows, settlement) re-verifies claim N inside
itself. The reservation covers the claims the run adds to usage: two per admission, less the claims N
found at `claiming:N` (already in the measured usage and removed before the new ones), none at
`claimed:N`, so a retry of an attempt admitted at the exact cap is not stranded by its own claims. A settled operation
deletes its own attempt's claims (by nonce) and no other: a claim of another nonce for the same intent
key may be the live proof of another state's pending attempt, and stays, billed and inert. A claim that
is left (a failed delete, or an earlier nonce) is billed and never matches another attempt. Claims are billed at a fixed logical cost each (`logical.ClaimBytes`) by both inventories,
including rows of a claim table an earlier build left, so the server's and operators' users need read
access to the claim table and collection. The intent is named by the snapshot digest and both
destinations: Mongo by scheme, hosts, all non-secret URI options (a repeated option is refused as
ambiguous routing), database and collection; PostgreSQL by the DSN endpoint and what the connection
resolves to (endpoint, server port, database, role, search_path and the schemas it resolves to). The
fingerprint reads nothing whose visibility depends on a privilege, so granting or revoking one does not
change it; which deployment an operation reached is decided by its single connection and its claim,
not by the fingerprint. Only a rerun of the same snapshot into the same emptied destinations resumes or
finishes the intent. The resume re-checks the whole plan against the held bytes and the current
capacity, and is not refused for the snapshot's age. Files an earlier attempt left (receipt-journal
staging, pending commit, the marker or its staging copy) are counted once as usage and taken off the
allowance; applied migration records cost nothing in the inventory and get no credit; nothing is
removed before admission.

Holds. Each restore or rollback holds its input (an empty `<name>.hold.<owner>` beside the backup,
owned by that operation and its state directory, named by its absolute, symlink-resolved path). The
hold is written under the backup directory's lock, and only when the path still names the very file
the operation opened, so a backup that expiry removed or replaced after it was opened gets no hold. It
is written before the intent can be reserved and removed only when the ledger shows, with no uncertain
write, that nothing is pending; expiry retains a backup while any hold remains, whichever state runs
it, and a crash leaves the hold for the same operation's next run to remove. The server refuses to
start while a restore or rollback intent is pending, in every configuration and before any adapter
opens or the listener binds. Create refuses an existing name first and reads through inspection-only
adapters. When the list contains projects with archive metadata active, create still publishes the
backup (the workflow rollback reads it as evidence), but its report carries a `warning` and names them
in `not_restorable_projects`: a restore refuses that whole backup, so back up the other projects separately.

A workflow rollback holds a `rollback` intent named by the whole backup file, the verified sources and
the resolved PostgreSQL destination, measured, claimed and changed over the one connection. A first
attempt requires the reviewed pre-rollback layout; it reserves the claim, records `claiming:N`, commits
claim N in its own transaction, records `claimed:N`, and runs the down migration in one transaction
that first locks claim N and aborts without it, then verifies the locked migration rows, table shape,
rows, sources and index proofs. A first attempt whose down transaction certainly did not commit (any
refusal before COMMIT) releases its intent and deletes its own claim (by nonce); an unacknowledged
COMMIT keeps the intent. A retry at an empty stage runs as a fresh attempt with a new nonce; a retry at
`claiming:N` credits and removes claim N where it finds it and claims under a new nonce; both
need the pre-rollback layout (a rolled-back layout without the claimed stage is refused). A retry at
`claimed:N` requires claim N first, and the layout proof is read in a transaction that re-verifies the
claim: with the committed layout it settles (before the backup's age is checked);
with the pre-rollback layout the down transaction runs under it again; a retry that fails keeps the
intent. A pre-rollback copy taken before the claim lacks claim N and is refused with the intent kept.
The rollback's database steps carry their own timeouts; reading the backup is not bounded by them.

Remaining limits: a physical copy of a destination taken after it received an attempt's claim carries
that claim and is, for this protocol, the same destination; a crash leaves the hold (and an unfinished
intent) for the same operation's next run; restore is not a cross-database transaction; a
transaction-pooling PostgreSQL endpoint is refused at run time (the first transaction that reaches
another backend session fails the run), not when the DSN is read, and a pooler that happens to keep one
server session for the client passes because it then behaves as a session-pinned endpoint.

`internal/backup` implements logical snapshot/restore with complete-payload SHA-256,
version, timestamp and project authority epochs. The default CLI writes v2 framed
streaming snapshots (20 GiB file bound, 16 MiB frame bound), reading bounded archive
windows; legacy v1 snapshots remain readable with their 32 MiB bound. The complete
stream is verified before the first restore write. `cmd/backup-operator` exposes offline create, restore and expire using private
credential files. The backup repository enforces an aggregate 20 GiB budget,
including partial/unknown regular files, and serializes concurrent writers.
Publication is exclusive and synced; existing backups are never overwritten. It verifies restored Mongo
records and PostgreSQL tasks against the snapshot. Restore requires empty
project targets, current offline control ownership and matching workflow authority.
It never restores old grants or replaces the control registry. Current consent
cutoffs and deletion barriers filter archive records before writing them. A stale
or unavailable current control lineage requires operator recovery, not a fallback
to backup authority. A fresh restore rejects snapshots older than 30 days; the exact retry of a
pending restore or rollback does not.

Restore is not a cross-database atomic transaction. An error reports partial
counts; the destination must stay offline until reconciled. The operator validates the whole
snapshot before any index creation or migration, and reserves the restore under a "restore" ledger
intent named by the snapshot digest and both destinations (above). While that intent is pending
the server refuses to start; only a rerun of the same snapshot into the same emptied destinations,
carrying its attempt's claims once it recorded them, resumes and finishes it. The workflow rollback
holds a "rollback" intent from its reservation until its schema change commits and is read back. This implementation
provides an explicit expiry command that verifies every named backup before deleting
only snapshots older than 30 days that no pending restore or rollback holds. Unknown files remain
counted against the budget;
corrupt or future-dated snapshots refuse the entire expiry pass. There is no installed
background scheduler. Operators must freeze external writers and backup-file changes
during the explicit maintenance window and both restore verification passes.
Immutable backup bytes are not erased by deleting a live project.

## Reclamation and remaining gates

The Reclaim primitive preserves pending/quarantined/opaque legacy records and policy-withheld
records, and checks canonical records against archive payloads before compaction. Since T43 the
background worker runs it after each successful drain (`Server.ReclaimOnce`) once the WAL
directory holds `reclaim_at_fraction` of the WAL cap (default 0.5; 0 turns automatic reclaim
off), under the same mutation lock and authority fence as the drain, with a fresh capacity
measurement. Before compaction removes a record's WAL frames, its identity, provider, consent
epoch, state, sequence, WAL cost and record hash (never message text) are appended and fsynced to
a receipt journal beside the WAL directory. When the archive is unreachable, receipts and dedup
resolve from that journal (the receipt endpoint answers with `index_state: "unavailable"` and
still applies the serve gate); with the archive up the archive stays authoritative. A torn final
journal frame is truncated on open; any other damage refuses open. Project purge prunes the
journal. Receipts reclaimed by an alpha reclaim before the journal existed keep the archive-only
fallback. Progress and health report a lifetime counter (journal plus live WAL) that reclaim
does not reset. Legacy opaque aliases continue occupying WAL space.

The journal is committed through a separate commit file (length and SHA-256 of the committed
prefix), replaced after each append and before compaction. Open refuses any damage inside the
committed prefix and discards bytes past it, which nothing relies on. It is created by the first
reclaim and its growth is part of that reclaim's ledger reservation. A project purge first moves the
project's reclaimed entries and its WAL traffic into erased totals (the lifetime counter never
decreases), then compacts the WAL. A backup restore marks the state as having archive-only writes;
after that a journal miss is not proof of absence and unknown identities fail closed during an
outage. With no current capacity measurement, capture still answers replays proven to be
duplicates or conflicts (WAL, archive or journal) and refuses every new record. Reclaim verifies
every record of a 32-record batch before the next pass, and runs whenever admission refused a
record for a full WAL, whatever the threshold.

Total control-lineage loss is a documented fail-closed
boundary, not an established extra mandatory recovery case. Scheduled invocation of the explicit backup expiry command is not activated. B5 implementation/testing
was approved for isolated synthetic databases. `cmd/migration-operator` supports
the reviewed workflow and derived-index migrations: it requires a verified current
backup, matching source/rows, Markdown authority and completed durable cutover
with project-scoped grant revocation where applicable. Unknown schemas or unmet
conditions refuse. It opens in maintenance mode without implicitly upgrading.
The executable down/up/restore synthetic test passed; independent review of
these changes is still required. Real provider-history compatibility, native host helper binaries,
replica-set and power-loss evidence are not established by synthetic Docker tests.

## Response and configuration boundaries

Final authorization and a bounded immutable JSON response snapshot are serialized
with authority mutations. Network delivery starts after the authority and mutation
locks are released. Revocation prevents subsequent authorized snapshots; it cannot
withdraw response bytes already authorized and queued for delivery. Oversized
responses fail closed with an operation-state inspection warning. No blocked
slow-client review probe was rerun; the independent re-review is INCOMPLETE/BLOCKED.

Disabling new capture does not disable access to retained archive records, receipts,
erasure, or replay of previously accepted records. PostgreSQL-only workflow writes
have their own usage meter and do not require Mongo or capture to be enabled.

## Derived index and lifecycle (schema 2)

PostgreSQL now holds rebuildable archive references, normalized token vectors and
source hashes. `GET /v1/search/query` requires the separate scoped `search` grant;
`archive.query` alone does not authorize it. A bounded keyset window is matched
with PostgreSQL `simple` tokenization after NFC/case folding. The response is
labelled `tokenized_simple_nfc_casefold`. Every hit is revalidated against current
Mongo payload bytes and the final privacy/authority fence. The index is never a
fallback archive. Empty filtered windows may still have an authenticated encrypted `next_cursor`.

The worker rebuilds at most 16 records from one project's bounded archive window
per cycle. Index errors do not retract an archive commit or retain the archive
queue for PG. Current usage measurement and serialized encoded reservations also
apply to this writer; exact physical-allocation bounds are not proved
by those encoded reservations. Operator health reports index availability/cycle
failure without exposing global diagnostics to agents. Restart restarts the
idempotent derived scan; no second durable authority registry is introduced.

Receipt `state` retains compatibility diagnostics and gains `indexed` when a
current PG source hash matches. `lifecycle_state` exposes pending,
durable_accepted, archive_committed, indexed, failed and cancelled; blocked
remains ambiguous rather than falsely failed. Pending/failed/cancelled requests
before durable acceptance are bounded RAM observations (10-minute TTL, maximum
10,000 hashed identities), labelled `observation=ephemeral_request_10m`. They are
not ACKs or a persistent failure audit and disappear on restart. Durable WAL and
archive proof always override these observations, including ambiguous Accept
errors and retries. Durable quarantine maps to cancelled lifecycle while retaining
its quarantine diagnostic and WAL evidence. No raw rejected payload is persisted.

A durable index-required marker is written before the first derived enrollment.
If PG is later disabled, complete project purge refuses until the known index is
reachable. With PG enabled, purge erases archive, derived indexes and eligible WAL
frames; partial failure remains explicit. Restore invalidates the destination's
derived index before source restoration, under current authority; rebuilding is
from current Mongo and explicitly enrolled Markdown, never stale index contents.

Migration 0002 binds the new tables through the existing global schema registry,
so a schema-1 image refuses startup rather than serving a purge path unaware of
indexes. The component also checks its own version witness. Guarded schema 2/1
rollback verifies locked shapes, current backup/source/cutover requirements and
bounded index source proofs: archive identities/hashes must occur in the verified
backup; document references must match their current authoritative ledger. Missing,
changed or oversized proofs refuse. No CASCADE is used. The initial workflow
rollback's current-authority requirements still apply.

## Explicit Markdown document adapter

`cmd/document-operator` runs offline against the exclusive current control state.
It accepts one bounded JSON request on stdin with Operation (`upsert`, `delete`,
`index`), Project, Root, Ledger, ID, Path and ExpectedRevision, and requires
`-exclusive-window`. Indexing additionally uses a private `-dsn-file`. There is no
crawler, automatic enrollment, host installation or hook activation.

Each enrolled source begins with `<!-- factory-document-id: "stable-id" -->`.
The remaining human Markdown bytes are never rewritten. A separate checksummed
Markdown ledger records stable ID, relative path, complete source revision,
monotonic version and deletion tombstones. Rename requires the old path to be
absent and preserves ID; deletion requires the source to be absent and retains its
last revision. A tombstoned ID cannot be reused; a new document needs a new ID.
Conflicting ledger revisions, edited generated ledger bytes and symlink/escaping
paths refuse. This is the specified adapter format, not support for arbitrary
existing Markdown conventions.

`GET /v1/documents/query` requires a scoped `search` grant and returns bounded
metadata/provenance, including current tombstones. Stale source/ledger references
are withheld and flagged `derived_stale`; PG data is not promoted to source
truth. Project barriers and final grant checks still apply. Source bodies and the
authoritative ledger remain user-owned files and are not included in the logical
Mongo/workflow backup; they must remain available for document rebuild/rollback.
A lost ledger cannot be reconstructed from deleted files and must not be silently
replaced with a new one while claiming prior tombstone continuity.

## Maintenance bounds and accepted contract clarification

D4 specifies a live-data cap including DB/index/control/dedup metadata and admission
before reservations exceed limits. It does not explicitly define allocated DB pages,
DB journals, filesystem quotas or an aggregate block-allocation metric. Encoded payload
reservations alone do not cover every named component; the owner resolved the metric as
logical-v1 (see "Owner scope updates" below), counted in one shared durable ledger. A system quota is an optional stronger enforcement mechanism, not an inferred
mandatory architectural requirement. No system quota changes are implemented.

P7/P13 require current epochs/barriers during restore and authority recovery evidence.
They do not explicitly require recovering after every copy of the control lineage is
lost. Restore with retained current registry remains supported; absent current authority
refuses. An external freshness witness would be additional scope, not a new requirement.

Reclaim selection uses bounded 128-record / 16-MiB reads of the existing WAL format per pass
and accumulates the selection across passes, so a WAL near its cap can shrink in one flip. Appends preserve scanning of the captured prefix; generation replacement,
shrinkage or same-size mutation restarts selection. Before any maintenance marker/checkpoint or
staging write, the old generation, staged generation and transition metadata must fit
the configured WAL cap. Insufficient room refuses without eviction or cap increases.
The final generation validation/install/reopen still performs linear work bounded by
the configured input byte cap; it is not an incremental flip or a wall-clock latency
promise. Admission fills the WAL only to half of the cap minus a headroom of 1/32 of the cap
(256 B to 4 KiB): compaction stages every retained record (policy-withheld or not yet
committed) beside the old generation, so a full rewrite of whatever the WAL holds, plus its
sentinel and metadata, always fits the cap (T43 review round 3). Automatic reclaim thresholds
are fractions of that admissible size. A record that could not fit even an empty WAL under that
rule is refused as too large (HTTP 413) and does not trigger reclaim. Reclaim also publishes its marker by atomic rename,
refuses identities whose receipt would not fit one journal frame before acceptance, discards
abandoned staging copies on open, restores the drain watermark over frames the receipt journal
proves reclaimed after an interrupted or failed flip (before pending projection debt is
rebuilt), and reconciles its own stranded ledger intents before the next drain, pass or capture;
an intent whose receipt append or journal creation is unresolved (broken journal) stays held
until a reopen, and a reopen syncs the journal directory before it relies on the commit. A
metadata record that can never fit is refused before any source reservation is persisted: the
exact envelope is checked inside the control reservation, before budget admission.

Known limit (owner-approved exception, 2026-12-01, task T45): "every writer charges the shared
ledger before it mutates" is partly met. A legacy drain "archive" intent that survives a
successful publication has no recovery path, and Factory start-up, the archive metadata
migration and the document-index helper can create indexes or apply migrations before ledger
admission.

Maintenance also accepts an explicit peak ceiling derived from current measured
live/free budgets, and preserves policy-withheld records even if an older archive
copy exists. Admission arithmetic refuses negative usage and overflow. Archive
duplication/index expansion and control growth are reserved as logical-v1 minima in the
shared ledger (see "Whole-writer budget inventory"). Current DB-size measurements and encoded
write estimates are different quantities; they must not be presented as an exact
shared cap. Automatic reclaim was approved by the owner on 2026-12-01 together with the
receipt journal and lifetime counter (T43).


## Shared-budget reservations

The ingestor now reserves the WAL record plus the BSON archive document and declared
Mongo index-key representations. Accepted but unprojected archive liabilities are
reconstructed from the durable WAL on restart. Duplicates consume no new reservation;
terminal quarantine releases only its future projection liability, retaining WAL bytes.
A monotonic counter covers writes, including partial failures, and projections that
occur after another request samples usage. Exact-fit tests distinguish this from
incorrectly charging the same pending liability twice.

The factory composition uses SetSharedUsageMeter for control and data admission.
Control persistence reserves its WAL mutation and metadata staging bytes before
writing. Refusal returns not_accepted and blocks serving authority, including after
an in-memory revocation, rather than acknowledging an unpersisted mutation. A control
state opened without the shared ledger checks local default limits only. SetUsageMeter remains a capture-only test
injection point and does not replace production SetSharedUsageMeter wiring.

These are minimum known representation reservations under the logical-v1 metric, not a
proof of Mongo/PG physical allocation bounds.

## Whole-writer budget inventory and the metric decision

Restore v1/v2 now preflight the entire permitted archive/workflow transfer through
ReserveExternalBytes before either destination is touched. Cutover reserves import
rows or the full Markdown temporary copy before transfer. Document-operator uses
budgeted ledger/index/required-marker variants; marker duplicates reserve zero.
Workflow CAS includes project/primary-key representations and uses the live-only
admission dimension. Explicit ReclaimWithUsage retains pending archive liability
under the ingest lock when computing the maintenance peak. DrainOnce is unchanged.

Reservations persist in one durable ledger (`budget.bin` in the state directory) under the
exclusive control-state fence. The server and the offline helpers (workflow, document,
identity, archive migration and, since T43, backup restore) attach that same ledger and
measure the same backends, so a reservation left unfinished by any writer (a crash or an
unverifiable outcome) blocks every other writer until it is reconciled; liability is never
refunded on an unknown outcome. Maintenance claims of a restore or rollback are durable recovery
evidence and are billed like managed data (`logical.ClaimBytes` each); those operations reserve them.
Backend startup schema/index creation, PG full-text/index
representation and watermark staging are known minima, not exact encodings.

Metric decision (owner, see the next section): (A) a versioned logical live-byte inventory of every managed
row/index entry, control/dedup record, generated metadata and staging copy, with WAL
and DB duplicates counted separately, or (B) the current backend allocated-size
measurements as the hard admission metric. A permits exact encoding-based reservation
and must explicitly exclude database allocator slack/journals from that logical cap;
physical free headroom remains measured separately. B requires a demonstrated backend
allocation reservation mechanism; serialized estimates do not establish it. The owner
chose (A) as logical-v1. The accepted documents name components and numeric limits
but do not resolve these units. No system quota requirement is inferred.

## Owner scope updates: logical-v1 budget, backups and automatic reclaim

The live cap uses versioned logical representations of managed data, declared
index entries, control/dedup metadata and temporary generations. Physical free
headroom is checked separately. This is not a MongoDB/PostgreSQL allocated-page
quota. Durable accounting must cover server and offline writers under the same
exclusive control-state ownership fence; unknown outcomes retain liability.

Backup/restore delivery was deferred by the owner's 2026-10-31 scope decision. T43 enabled it
on 2026-12-01, but the independent review (round 2) found open defects in restore and rollback;
the owner then split them off (2026-12-01) to T44, which addressed those findings and enabled both
operators again (2026-12-03). T44's own independent review rounds found further defects (destination
binding across reconnects, claim reuse, holds, claim billing); round 6 addresses them with
single-connection maintenance, per-attempt nonce claims and billed claims; round 7 reserves only the
claims a run writes, deletes claims by nonce, uses a precreated claim table without DDL and checks the
PostgreSQL backend session in every maintenance transaction; every admission draws a new nonce, so a
nonce is never published by two admissions. The final independent review round (2026-12-06, a clean reviewer after the earlier rounds) found no
blocking finding (see `storage_acceptance` in the release manifest).
No total-disk/state-loss recovery guarantee is made. Ordinary process restart,
WAL durability, authorization, revocation and deletion barriers remain required.

Automatic reclaim was enabled by the owner on 2026-12-01 (T43) after the receipt journal and
lifetime counter answered the two earlier rejection reasons. Synthetic tests (including a
worker run under sustained capture in a Linux container) do not establish live-host
behaviour. The independent storage review (T43, S7) was recorded on 2026-12-01: eight Codex
rounds, final round FIT with no blocking finding.

## Authoritative record retrieval

`GET /v1/archive/message?project=...&source_instance=...&session_id=...&message_id=...`
requires the existing `archive.query` grant. A search-only grant cannot fetch records;
this endpoint does not expand grants. Each identity parameter must occur at most once
and contain valid UTF-8 with at most 4096 bytes. Project, session and message are required; an omitted
or empty source instance selects the historical empty-source identity. IDs are exact,
including Unicode, without normalization or trimming. URL-encode parameter values.

A 200 response has `project`, `record` (the unchanged authoritative archive record),
and `derived: false`. Preserve `Type`: a summary record is not an original message.
The identity tuple is project/source instance/session/message; Provider is returned
as provenance but is not another component of the existing archive identity.
Missing and policy-withheld records both return 404 with `error: not_found`.
Backend failure returns 503; current authorization and retention are checked after
lookup under the authority fence. No PostgreSQL index or schema migration is needed.

Both search orders on `/v1/search/query` keep PostgreSQL `simple` full-text
matching after NFC and case folding. An empty query selects every candidate.
A nonempty query that yields no words selects none. PostgreSQL skips words
of 2,047 bytes or more on either side, so a long path can disappear and a
mixed query can match on just its remaining words.

For one to 16 distinct parsed query words, the server also accepts a record
when every word occurs literally inside an indexed word. Each end that is
a letter or digit must touch a word edge or a non-alphanumeric character
(`pg_c_utf8`). For example, `backups` finds `repo/archive-backups` and `back`
misses it. Internal separators stay literal (`local/ops` differs from `local.ops`).
Wholly Cyrillic path parts work. PostgreSQL can split a part that mixes ASCII
and accented letters, so `café` misses `/x/CAFÉ/file`.
Separate words can match in different paths. Larger queries use full-text
matching alone. Snippets can fall back to the record prefix.

Each page takes up to 100 raw candidates, stopping before the cumulative
vectors exceed 300,000 distinct words summed across records or 3 MiB of
stored vector bytes. The server always processes at least one candidate when available. A timeout returns
HTTP 503. Retry from the last completed page. Restart saved searches without
a cursor after changing server versions because earlier pages can gain hits.
Switching between servers before 0.11.0 and servers on 0.11.0 or later in either
direction causes HTTP 400 for saved ordinary and document search cursors.
Ordinary search orders candidates by identity hash. Always follow a nonempty `next_cursor`,
even after an empty or short `hits` array; stop only when the cursor is absent/empty.
A bounded client that stops early must report incomplete traversal. Preserve project,
query and credentials on continuation. `/v1/archive/query` instead uses literal
substring matching and the separately documented `archive.query` permission.

Traversal is live, not a snapshot: inserts before the cursor can be missed during a
scan and current deletions/revocations can remove later results. A terminal cursor
means this traversal ended, not that capture is complete or the index is current.
Legacy pagination establishes no global freshness watermark, timestamp ordering,
or exact search total. The explicitly activated metadata protocol below provides
a committed-source checkpoint; it never proves capture completeness.

## Bounded parent context

`GET /v1/archive/context` accepts the same identity parameters and `archive.query`
permission as exact retrieval, plus a unique integer `limit` (default 10, 1..50).
`records` are returned anchor-first in `anchor_to_parent` order, following only
ParentID in the same project/source instance/session. This is not neighboring-turn
or chronological order: imported Seq values can repeat across batches/turns.

Responses explicitly have `incomplete: true`: absent parent provenance cannot prove
that the beginning of a conversation was captured. `stop_reason` is `no_parent`,
`unavailable`, `cycle`, `limit` or `byte_limit`. Missing and withheld parents both
stop at the visible prefix with `unavailable`; missing/withheld anchor returns the
same 404 as exact retrieval. A deeper backend failure behind a withheld parent is
not exposed. A reachable backend failure returns redacted 503.

Serialized record bytes are capped at 8 MiB (HTTP envelope overhead is additional).
An oversized visible anchor returns an empty array with `byte_limit`; its payload
is never truncated. Current authorization and retention are reapplied under the
final authority fence. This is a live read, not a cross-request snapshot or proof
of capture completeness. Existing record bytes and identity are unchanged.

## Archive metadata activation

With MongoDB and PostgreSQL enabled, startup prepares both metadata schemas
when the project registry is empty. With existing projects it only checks the
schemas. POST /v1/projects returns `record_times` in the 201 response. When both
backends are enabled and both schemas were ready at startup, a single control
entry creates the project and its complete empty epoch. With `record_times: true`,
the archive records intake time from the first capture even if the source omits
event time. Recent search can return 503 until the index worker catches up.
With `record_times: false`, use the offline migration below to activate metadata.
Existing projects keep their current mode. Reusing a UUID returns 400 with
“already exists”. Older servers refuse the new control entry on replay.

Logical restore refuses projects with active metadata. A single such project
prevents restoring the entire mixed snapshot, and a plain snapshot cannot be
restored into a UUID minted with active metadata. Use the coordinated cold set
described below.

The versioned envelope stores metadata outside the original Record. Historical
Record bytes, identity and RecordHash are unchanged. A source generation and
monotonic committed ordinal identify accepted source operations; captured_at is
archive intake time, source_event_time is supplied reliable event time. Migration
marks historical timestamps unknown rather than inferring them from sequence,
file time or migration time. Native adapters without reliable event timestamps
continue to produce unknown source time.

The WAL reads mixed legacy F and v2 G frames; G CRC binds the version. A durable
mint or migration entry protects compatibility even after intake reclamation.
Migration 0003 additionally makes older PG readers refuse. An old image cannot
be used as an in-place downgrade after activation.

The offline migration-operator requires -archive-metadata-v2 -apply
-exclusive-window, explicit state/project and private config file. Stop the server
and external writers first. It opens existing intake files, drains legacy intake,
resumes exact durable reservations, attaches metadata with original-payload CAS,
upgrades derived schema explicitly, rebuilds the checkpoint and marks readiness
only after required proofs. Repeating it resumes safely; an ambiguous failure
requires inspecting current state before further action. Search-required config
cannot complete with PG disabled. Source-only readiness is allowed only when no
index is required. Backup-dependent destructive modes are separate explicit commands (T44).

A live upgrade additionally requires an independently checked complete recovery
set and isolated restore/rehearsal using exact images. The existing logical backup
format does not include envelope/control/intake/ledger state and is insufficient
for v2 recovery. A coordinated cold set must preserve all databases, authority,
WAL, accounting, configuration and authentication. Restore is a full-set operation
under a frozen writer window, never a control-only rollback or old-image swap.
If writes resume after rehearsal, take a fresh coordinated set at final cutover.
Do not restore a stale set over later grants, revocations, deletions or accepted
writes. Two upgrades followed these steps on one host: 2026-12-02 (build 62e9dce, before T44) and
2026-12-07 (build 35f40f3, with T44). Each took a coordinated cold set, rehearsed the exact server
image on restored copies, then cut over. They checked health, one scoped search and resumed intake
(on 2026-12-07, one real capture accepted and committed). They did not check a live rollback, a
live run of the backup, restore or workflow rollback operators, or a later build. On 2026-12-07 a
first attempt stopped after the freeze because the host no longer had the PostgreSQL image its
configuration named; the old server was started again with its data unchanged. The rehearsal then
ran PostgreSQL from a local copy of the running container's files. Before the freeze, check that
every image the configuration names is present. Every other upgrade needs its own set and rehearsal.

## Freshness and recent queries

GET /v1/archive/freshness?project=... requires archive.query and reports
index_state: not_activated, migration_incomplete, unavailable, building, behind,
recovering or caught_up. The basis is committed_source_checkpoint. A checkpoint
binds source generation, committed ordinal, policy revision and projection
generation. Late writes move the committed bound; policy changes require rebuild.
Persisted pending projection work reports recovering. capture_completeness remains
unknown: caught_up means only that the index covers this archive's committed
source, not that all native conversations were captured.

GET /v1/search/query?project=...&sort=recent requires search. time_field defaults
to source_event_time. Choose captured_at for archive intake order or conversation_time
for source_event_time when present and captured_at otherwise. The latter merges
two index walks and uses the selected time for both ordering and filtering.
Rows without a selected timestamp are excluded. Optional since is inclusive RFC3339 with timezone.
Ordering is selected timestamp descending, identity hash ascending for ties.
The first request requires a caught-up complete checkpoint. Its encrypted cursor
pins a committed source upper bound, project, query, provider, selected field and
since. Later writes are excluded, while current authorization still applies.
Policy or projection generation changes return 409 and require restarting.
Malformed or mismatched cursors return 400; unavailable source/index returns 503.

Each request examines at most 100 raw candidates before token matching. Continue
through empty pages while next_cursor is nonempty. Source payload and metadata
are revalidated; missing or changed source rows are withheld with incomplete=true.
Returned hit bytes are bounded at 8 MiB before response-envelope overhead. A single
oversized hit fails closed. A byte-limited page resumes before its unserved hit.
This is committed_upper_bound_live_authorization, not a historical permission or
cross-request database snapshot. total_exact is false; no SQL count is exposed.

All archive/search hit responses include source-derived snippets keyed by canonical
identity, after final authorization and retention filtering. Snippets contain at
most 240 original Unicode runes. Literal search centers the normalized match;
token search centers a literal query fragment when available and labels that
basis. Prefix fallback is explicitly marked; it does not claim a visible token
match. Full original hit payloads and IDs remain unchanged.

## Project-scoped capture authorization

POST `/v1/capture`, `/v1/capture/claude-code` and `/v1/capture/codex-event`
accept a current agent grant with `capture` for the requested project. This grants
capture across providers/source instances in that project, not reads or administration.
The existing operator-header transport remains compatible. Header presence selects
operator mode; invalid/empty operator credentials never fall back to agent mode.
Duplicate authentication headers are rejected. A valid operator credential takes
precedence over stray single-valued agent fields.

Agent authorization precedes metering and is repeated while the server mutation
and durable authority writer locks are held, before recovery/reservation/acceptance.
Revocation cannot interleave with an accepted batch; a later revoke prevents future
acceptance, not already accepted work. Consent, redaction, retention, capacity,
idempotency and source-identity checks remain mandatory. A deleted session is refused
before both legacy and v2 intake. A mixed batch can retain its accepted prefix; the
response includes only that prefix's receipts. Capture-only clients receive status
and receipts but no raw backend diagnostics; operator diagnostics remain available.

The bridge supports exactly one private agent or legacy operator credential file.
This implementation does not create credentials, broaden grants, install hooks,
change consent, initiate backfill or upgrade installed kits. Those actions require
separate explicit target-specific approval and verification.
