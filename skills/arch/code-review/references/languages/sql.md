# SQL: migrations, query contracts and database effects

Extends: [base](base.md)

Use the [index](index.md). Confirm the actual target from connection configuration, migration runner and schema evidence. Record engine, version, storage engine where relevant, driver and mode. Distinguish schema/data migrations from application reads and writes. Select the host language too for embedded raw SQL, including raw ORM fragments. Exclude ORM-generated SQL itself. With dialect UNKNOWN retain generic questions and defer engine-specific judgments and tools. Check the target binding, for example [libpq Connection URIs][pgCon], [MySQL §6.2.5][myCon], [SQLite URI filenames §1][sqCon] or [ClickHouse JDBC connection.url][chCon]. For an ORM boundary see [Prisma Raw queries, $queryRaw][sqlraw].

## Base rules

- R1: Trace each statement through the driver or migration runner to commit, rollback and reported outcome. For psql scripts check [ON_ERROR_STOP and Exit Status][pgclient]. Distinguish a submitted job from a completed change. On a failed commit check actual transaction state before retrying. [PostgreSQL §3.4][pgTx], [SQLite §2.3][sqlite], [ClickHouse ALTER, Mutations][chAlt].
- R2: Check precision, scale, rounding and overflow from input to stored value and back. Specify instant versus wall time, offset and session zone. Test implicit casts with bound values of different types. PostgreSQL can ignore a zone on a timestamp without time zone. [PostgreSQL §8.1.2][num] and [8.5.1.3][tz], [MySQL §14.3][cast], [SQLite §§2.2–4][liteType].
- R3: Identify unbounded reads, sorts and writes. Cap returned rows and bytes where required. Check work behind `LIMIT`, including skipped rows, and inspect later pages. For migrations batch backfills by stable keys with restart checkpoints and finite retries. Budget statement and lock waits separately. [PostgreSQL §7.6][limit], [EXPLAIN, Description][plan], [Keyset pagination, performance][keyset], [Batched migrations, Idempotence][batch], [statement_timeout and lock_timeout][pgLock].
- R4: Plan compatible expansion, backfill, validation and cutover, then contract with delayed removal. State reversibility for each step and describe how to restore data after every irreversible step. When rollback would lose data, a tested forward repair is acceptable. Include evidence that the repair worked. Before rerun compare actual objects and data with the expected state. PostgreSQL `CREATE TABLE IF NOT EXISTS` can accept a different existing relation. [Expand and contract, steps 2–6][expand], [Idempotence][batch], [CREATE TABLE, IF NOT EXISTS][pgTable].
- R5: Name each writer, transaction owner and lock scope. Check long-running DDL, waiting readers or writers, concurrent deploys and completion on every intended node. Bound contention and define when to abort. [PostgreSQL ALTER TABLE, Description][pgAlter], [MySQL §10.11.4][mdl], [SQLite §2.1][sqlite], [ClickHouse ON CLUSTER][chDdl].
- R6: On an authorized isolated target interrupt a batch after commit but before its checkpoint. Repeat it and verify rows by key against independent expectations. Exercise a conflicting schema and a blocked writer. For queries test NULL, tied page keys, rounding boundaries and zone changes. [Idempotence][batch], [IF NOT EXISTS][pgTable], [SQLite §2.1][sqlite], [PostgreSQL §§9.2][nulls], [7.6][limit], [8.1][num] and [8.5][tz].
- R7: Trace true, false and unknown through filters and joins. Use `IS NULL` for null tests. Avoid depending on predicate evaluation order. When row order matters, specify `ORDER BY` with a unique tie-breaker for pagination. Define cursor keys and what happens under concurrent changes. [PostgreSQL §§9.1][pgNull], [9.2][nulls], [4.2.14][pgCond], [7.5][pgOrder] and [7.6][limit], [Keyset pagination, distinct ordering][keyset].
- R8: Prevent injection by binding data values and mapping permitted identifiers and sort directions to trusted choices. Review dynamic SQL inside routines too. Check schema resolution and separate minimal application privileges from migration privileges. [OWASP, Parameterized Queries, Allow-list and Least Privilege][sqlinj], [PostgreSQL §§41.5.4][dyn] and [5.10.3–4][pgschema].
- R9: Verify apparently dead tables, columns, indexes and routines against dependencies, dynamic queries, jobs and older clients before dropping them. Inspect cascade effects. PostgreSQL can miss dependencies inside string-defined function bodies. [Dependency Tracking §5.15][deps], [Executing Dynamic Commands §41.5.4][dyn], [Contract the schema][expand].
- R10: Bind evidence to dialect, migration order, transaction wrapping, role, settings, schema, statistics, parameter cases and rendered statements with sensitive values omitted. Separate estimated plans from observed runs and list unparsed or skipped files. [PostgreSQL BEGIN, Description][controls], [EXPLAIN, Parameters and Notes][plan], [index, Evidence and host limits](index.md#evidence-and-host-limits).

### Dialect checks for migrations and queries

- **PostgreSQL 18.** A regular index build can run inside a transaction. `CREATE INDEX CONCURRENTLY` cannot and a failed build can leave an invalid index. Check the runner boundary and recovery. `ALTER TABLE` defaults to ACCESS EXCLUSIVE unless specified otherwise. Inspect `lock_timeout` per lock attempt and `statement_timeout` for the statement. [Building Indexes Concurrently][pgIx], [ALTER TABLE, Description][pgAlter], [§19.11, timeouts][pgLock].
- **MySQL 8.4.** Atomic DDL for supported operations does not give the surrounding transaction rollback control. `ALTER TABLE` causes an implicit commit. Temporary table creation has an exception to implicit commit but still cannot be rolled back. Check metadata lock waits. `MAX_EXECUTION_TIME` applies to read-only SELECTs, so budget DDL separately. [§15.1.1][atomic], [§15.3.3][mysql], [§10.11.4][mdl], [§10.9.3, Statement Execution Time][mysqlTO].
- **SQLite.** Include schema writes such as `CREATE` in an explicit transaction if they must roll back together. Only one writer can proceed at a time. A busy COMMIT can leave the transaction active. Check driver boundaries and cancellation, for example a deadline-aware progress callback. [Transactions §§2–2.3][sqlite], [Query Progress Callbacks, nonzero return][liteTO].
- **ClickHouse.** The experimental transaction example places table creation outside the transaction. Do not assume transactional DDL. Check `ON CLUSTER` delivery per host and asynchronous mutation completion via `system.mutations.is_done`. Verify `max_execution_time` and overflow behavior separately from background completion. [Transactional support, CREATE TABLE example][chTx], [ON CLUSTER][chDdl], [ALTER, Mutations][chAlt], [system.mutations, is_done][chMut], [Query complexity, max_execution_time][chLimit].

### Machine checks for project gates

Candidates for [owner-approved project gates](../../../../../rules/repo-standards-manifest.md#machine-gates).
Selecting this reference installs and runs nothing.

- SQLFluff [CV05 convention.is_null][cv] for null comparisons and [AM09 ambiguous.order_by_limit][amb] for missing ordering with LIMIT or OFFSET. Check parser and template coverage. An ORDER BY can still leave ties.
- Squawk for PostgreSQL migrations only. [require-lock-timeout][sqt] and [require-statement-timeout][sqst] flag missing settings, subject to connection configuration. [require-concurrent-index-creation][sqix] and [ban-drop-column][sqdrop] flag index and removal risks. Inspect transaction wrapping and actual clients before acting.
- [pgFormatter, pg_format Usage and output][pgfmt] with a project diff of formatted stdout for formatting only. [SQLCheck, Query Anti-Patterns and sample output][sqlcheck] identifies `SELECT *` by label. Stable numeric ID and dialect accuracy UNVERIFIABLE. Keep exploratory until measured.
- Proposed local `pg-plan-budget` check for approved PostgreSQL fixtures only. Compare `EXPLAIN (FORMAT JSON)` estimated rows and total cost against project baselines for representative bindings and later pages. Examine regressions with statistics and data size held in view. A scan alone is no failure. Compare costs as planner units. Measure elapsed time separately. `EXPLAIN ANALYZE` executes the statement and needs separate authorization and isolation. [Using EXPLAIN §14.1.1][pgCost], [EXPLAIN, Description, ANALYZE and FORMAT][plan], [Keyset pagination, Performance][keyset].

[pgTx]: https://www.postgresql.org/docs/18/tutorial-transactions.html
[sqlite]: https://www.sqlite.org/lang_transaction.html
[chAlt]: https://clickhouse.com/docs/sql-reference/statements/alter
[num]: https://www.postgresql.org/docs/18/datatype-numeric.html
[tz]: https://www.postgresql.org/docs/18/datatype-datetime.html
[cast]: https://dev.mysql.com/doc/refman/8.4/en/type-conversion.html
[liteType]: https://www.sqlite.org/datatype3.html
[limit]: https://www.postgresql.org/docs/18/queries-limit.html
[plan]: https://www.postgresql.org/docs/18/sql-explain.html
[keyset]: https://docs.gitlab.com/development/database/keyset_pagination/
[batch]: https://docs.gitlab.com/development/database/batched_background_migrations/
[pgLock]: https://www.postgresql.org/docs/18/runtime-config-client.html
[expand]: https://www.prisma.io/docs/guides/data-migration
[pgTable]: https://www.postgresql.org/docs/18/sql-createtable.html
[pgAlter]: https://www.postgresql.org/docs/18/sql-altertable.html
[mdl]: https://dev.mysql.com/doc/refman/8.4/en/metadata-locking.html
[chDdl]: https://clickhouse.com/docs/sql-reference/distributed-ddl
[nulls]: https://www.postgresql.org/docs/18/functions-comparison.html
[pgCond]: https://www.postgresql.org/docs/18/sql-expressions.html
[pgOrder]: https://www.postgresql.org/docs/18/queries-order.html
[sqlinj]: https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html
[dyn]: https://www.postgresql.org/docs/18/plpgsql-statements.html
[pgschema]: https://www.postgresql.org/docs/18/ddl-schemas.html
[deps]: https://www.postgresql.org/docs/18/ddl-depend.html
[controls]: https://www.postgresql.org/docs/18/sql-begin.html
[pgIx]: https://www.postgresql.org/docs/18/sql-createindex.html
[atomic]: https://dev.mysql.com/doc/refman/8.4/en/atomic-ddl.html
[mysql]: https://dev.mysql.com/doc/refman/8.4/en/implicit-commit.html
[mysqlTO]: https://dev.mysql.com/doc/refman/8.4/en/optimizer-hints.html
[liteTO]: https://www.sqlite.org/c3ref/progress_handler.html
[chTx]: https://clickhouse.com/docs/guides/developer/transactional
[chMut]: https://clickhouse.com/docs/operations/system-tables/mutations
[chLimit]: https://clickhouse.com/docs/operations/settings/query-complexity
[cv]: https://docs.sqlfluff.com/en/stable/reference/rules/convention.html
[amb]: https://docs.sqlfluff.com/en/stable/reference/rules/ambiguous.html
[sqt]: https://squawkhq.com/docs/require-lock-timeout
[sqst]: https://squawkhq.com/docs/require-statement-timeout
[sqix]: https://squawkhq.com/docs/require-concurrent-index-creation
[sqdrop]: https://squawkhq.com/docs/ban-drop-column
[pgfmt]: https://github.com/darold/pgFormatter
[sqlcheck]: https://github.com/jarulraj/sqlcheck
[pgNull]: https://www.postgresql.org/docs/18/functions-logical.html
[pgCost]: https://www.postgresql.org/docs/18/using-explain.html
[pgCon]: https://www.postgresql.org/docs/18/libpq-connect.html
[myCon]: https://dev.mysql.com/doc/refman/8.4/en/connecting-using-uri-or-key-value-pairs.html
[sqCon]: https://www.sqlite.org/uri.html
[chCon]: https://clickhouse.com/integrations/kafka
[sqlraw]: https://www.prisma.io/docs/orm/prisma-client/using-raw-sql/raw-queries
[pgclient]: https://www.postgresql.org/docs/18/app-psql.html
