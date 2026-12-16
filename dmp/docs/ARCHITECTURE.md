# Architecture

```
React UI ──REST──> FastAPI routes ──> services (connections, jobs) ──> TransferEngine
                                                       │                  │        │
                                                  SQLite/PG        SourceConnector  DatabricksConnector
                                                (state, history)   (MySQLConnector)  (staging → atomic finalize)
```
* `connectors/base.py` — `SourceConnector` (generic) and `DestinationConnector` (Databricks contract) + **source registry**.
* `connectors/types.py` — source-neutral canonical types (`Kind`, `ColumnSchema`, `Batch`…). Sources map *to* canonical types; the destination maps canonical → Databricks. MySQL→Databricks = `sources/mysql_types.py` ∘ `destinations/databricks_types.py`.
* `engine/plan.py` — validates a request against live metadata (missing keys, type mismatches, non-empty targets, bad watermark…) and resolves column names/types. The same plan backs the UI's Review step and job start (invalid plans can't start).
* `engine/transfer.py` — source-agnostic orchestration. Imports no MySQL or Databricks code.
* `services/jobs.py` — thread-pool execution, DB-persisted progress/logs, cooperative cancellation, restart recovery (interrupted jobs → `failed`).

## Loading strategy and trade-offs
Per table: **create staging table → load batches → one atomic finalize → drop staging**.

| Aspect | Choice | Why |
|---|---|---|
| Read | PyMySQL server-side cursor (`SSCursor`) in its own connection, `fetchmany(batch_size)`, consistent snapshot | constant memory; consistent table view |
| Batch → staging | **Volume path**: Parquet (snappy) → `PUT` to a UC Volume → `COPY INTO`. **Fallback**: multi-row parameterised `INSERT` | Parquet/COPY INTO is the efficient bulk path and keeps types exact. INSERT works without a Volume but is slow (≈240 bind parameters/statement) |
| Idempotent retries | every batch carries `_dm_batch`; loading batch *n* first `DELETE`s rows of batch *n* | a retry after an ambiguous failure can't duplicate rows |
| Finalize | `INSERT OVERWRITE` / `INSERT INTO … SELECT` / `MERGE` from staging, single Delta transaction | the target is never half-written; failures before finalize leave it untouched |
| Verification | staging count must equal rows loaded; post-load destination count checked per mode | partial loads are never reported as success |
| Retries | transient Databricks errors retried with backoff (idempotent statements only); source connection drops retry the whole table (target untouched). Plain `INSERT INTO` finalize is **not** auto-retried (outcome could be unknown) | duplicate safety over convenience |
| Cancel | checked between batches; finalize is atomic and not interrupted | "cancel where safe" |

Statuses: `succeeded`, `completed_with_warnings` (e.g. skipped rows, count drift), `partial_failure`, `failed`, `cancelled`. A job with skipped/unverified data is never plain "succeeded".

Costs of this design: data is written twice inside Databricks (staging then target), and extra storage is briefly used. Accepted for atomicity and retry safety. Large single-statement `MERGE`s need warehouse capacity proportional to the batch of changes.

## Type mapping highlights
`TINYINT(1)`→BOOLEAN (flagged) · unsigned ints widened (`INT UNSIGNED`→BIGINT, `BIGINT UNSIGNED`→DECIMAL(20,0)) · `DECIMAL(p>38)`→STRING (exact, flagged) · `DATETIME`→TIMESTAMP_NTZ · `TIMESTAMP`→TIMESTAMP (read with session `time_zone='+00:00'`) · `TIME`→STRING (no TIME type) · `JSON`/`ENUM`/`SET`→STRING · binary/BLOB→BINARY · spatial→BINARY (flagged) · anything else → *unsupported*, blocks the transfer until the column is deselected. Invalid values (e.g. `0000-00-00`) raise a precise error (table fails) or, if "skip" is chosen, are skipped **and counted/logged** — never silently altered.

## Adding a source connector
1. Create `connectors/sources/postgresql.py` with a class implementing `SourceConnector` (emit canonical `ColumnSchema`s and already-converted `Batch`es).
2. Call `register_source("postgresql", "PostgreSQL", factory, config_fields, default_port=5432)` at import and import the module in `main.py`.
3. Add a create/test endpoint + validator (copy the MySQL ones in `api/routes.py` / `services/connections.py`). Discovery (`/api/sources/*`), planning, engine, jobs and Databricks code need **no changes**.

## Known limitations
* No authentication/multi-user model (see README security note). · Only PAT auth for Databricks. · Incremental ≠ CDC (no deletes). · Jobs run in-process threads (not distributed); an app restart marks running jobs failed. · Views are not listed. · Primary-key *constraints* are not created in Databricks.
