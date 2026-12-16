"""Databricks SQL Warehouse destination (official databricks-sql-connector).

Loading model (per table):
  1. create a per-job Delta *staging* table (typed, + _dm_batch column)
  2. load every batch into staging  (Parquet -> Unity Catalog Volume -> COPY INTO, or
     parameterised multi-row INSERT as a fallback). Each batch first deletes its own rows,
     so retrying a batch can never duplicate data.
  3. finalize in ONE atomic Delta statement (INSERT OVERWRITE / INSERT INTO / MERGE) from staging.
     The target table is never left half-written.
  4. drop staging (+ staged files).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Optional, TypeVar
from urllib.parse import urlparse

import pyarrow as pa
import pyarrow.parquet as pq

from ...core.config import get_settings
from ...core.errors import (AuthenticationFailed, ConnectionFailed, ConnectorError, TransientError,
                            ValidationFailed)
from ...core.security import redact
from ..base import DestinationConnector, TestResult
from ..types import DestColumn, Kind
from .databricks_types import arrow_type, databricks_ddl_type

log = logging.getLogger("connector.databricks")
T = TypeVar("T")

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]{0,254}$")
BATCH_COL = "_dm_batch"
MAX_PARAMS = 240          # Databricks caps parameter markers per statement
_TRANSIENT_MARKERS = ("temporarily_unavailable", "timeout", "timed out", "503", "502", "429", "connection reset",
                      "max retries exceeded", "connection aborted", "bad gateway", "service unavailable",
                      "warehouse is starting", "resource_exhausted")


def ident(name: str) -> str:
    """Validate + backtick-quote a Databricks identifier."""
    if not isinstance(name, str) or not _IDENT.match(name):
        raise ValidationFailed(f"Invalid Databricks identifier '{name}'. Use letters, digits, '_' or '-', starting with a letter/underscore.")
    return f"`{name}`"


def fq(*parts: str) -> str:
    return ".".join(ident(p) for p in parts)


def normalize_host(workspace_url: str) -> str:
    raw = (workspace_url or "").strip()
    if not raw:
        raise ValidationFailed("Workspace URL is required.")
    if "://" not in raw:
        raw = "https://" + raw
    u = urlparse(raw)
    if u.scheme != "https" or not u.hostname or u.path not in ("", "/") or u.query:
        raise ValidationFailed("Workspace URL must look like https://adb-1234567890.1.azuredatabricks.net")
    if not re.match(r"^[A-Za-z0-9.\-]+$", u.hostname):
        raise ValidationFailed("Workspace URL contains invalid characters.")
    return u.hostname


def validate_http_path(p: str) -> str:
    p = (p or "").strip()
    if not re.match(r"^/sql/[\w./\-]+$", p):
        raise ValidationFailed("HTTP Path must look like /sql/1.0/warehouses/<warehouse-id>.")
    return p


def validate_volume(v: Optional[str]) -> Optional[tuple[str, str, str]]:
    if not v:
        return None
    parts = v.strip().split(".")
    if len(parts) != 3 or not all(_IDENT.match(x) for x in parts):
        raise ValidationFailed("Staging volume must be <catalog>.<schema>.<volume>.")
    return parts[0], parts[1], parts[2]


class DatabricksConnector(DestinationConnector):
    def __init__(self, config: dict, secrets: dict):
        self.host = normalize_host(config.get("workspace_url", ""))
        self.http_path = validate_http_path(config.get("http_path", ""))
        self.volume = validate_volume(config.get("staging_volume"))
        self.token = secrets.get("access_token", "")
        self.settings = get_settings()
        self._conn = None
        self._staging_tables: list[tuple[str, str, str]] = []
        self._volume_dirs: set[str] = set()
        self._local_dirs: set[str] = set()

    @property
    def strategy(self) -> str:
        return "volume" if self.volume else "insert"

    # ------------------------------------------------------------ plumbing
    def _local_root(self) -> str:
        root = os.path.abspath(self.settings.staging_dir)
        os.makedirs(root, exist_ok=True)
        return root

    def connect(self) -> None:
        if self._conn is not None:
            return
        from databricks import sql
        try:
            kwargs: dict[str, Any] = dict(
                server_hostname=self.host, http_path=self.http_path, access_token=self.token,
                _socket_timeout=self.settings.destination_timeout,
                _retry_stop_after_attempts_count=3,
            )
            if self.volume:
                kwargs["staging_allowed_local_path"] = self._local_root()
            self._conn = sql.connect(**kwargs)
        except Exception as e:  # noqa: BLE001
            raise self._translate(e) from None

    def _translate(self, e: Exception) -> Exception:
        msg = redact(str(e))
        low = msg.lower()
        if any(m in low for m in ("401", "403", "invalid access token", "unauthorized", "authentication", "permission denied", "forbidden")):
            if "permission" in low and "denied" in low:
                return ConnectorError(f"Databricks permission denied: {msg[:300]}")
            return AuthenticationFailed("Databricks rejected the credentials. Check the personal access token and that it can use this SQL warehouse.")
        if any(m in low for m in ("name or service not known", "nodename nor servname", "getaddrinfo", "failed to resolve", "connection refused", "no route", "ssl", "certificate")):
            return ConnectionFailed(f"Cannot reach Databricks at {self.host}. Check the workspace URL and network access.")
        if "404" in low or "not found" in low and "warehouse" in low:
            return ConnectionFailed("Databricks SQL warehouse not found. Check the HTTP Path.")
        if any(m in low for m in _TRANSIENT_MARKERS):
            return TransientError(msg[:400])
        return ConnectorError(f"Databricks error: {msg[:500]}")

    def _retrying(self, fn: Callable[[], T], what: str, attempts: Optional[int] = None) -> T:
        attempts = attempts or self.settings.max_retries
        for i in range(1, attempts + 1):
            try:
                return fn()
            except Exception as e:  # noqa: BLE001
                err = e if isinstance(e, (TransientError, AuthenticationFailed, ConnectionFailed, ConnectorError, ValidationFailed)) else self._translate(e)
                if isinstance(err, TransientError) and i < attempts:
                    delay = self.settings.retry_backoff_seconds * (2 ** (i - 1))
                    log.warning("transient databricks failure, retrying", extra={"op": what, "attempt": i, "delay": delay, "error": str(err)[:200]})
                    time.sleep(delay)
                    self.close(); self._conn = None   # force fresh session
                    continue
                if isinstance(err, TransientError):
                    raise ConnectorError(f"Databricks '{what}' kept failing after {attempts} attempts: {err}") from None
                raise err from None
        raise AssertionError("unreachable")

    def _execute(self, sql_text: str, params: Optional[dict] = None, fetch: bool = False,
                 retry: bool = True, what: str = "statement") -> list:
        def run():
            self.connect()
            with self._conn.cursor() as cur:
                cur.execute(sql_text, params) if params else cur.execute(sql_text)
                return cur.fetchall() if fetch else []
        return self._retrying(run, what) if retry else self._noretry(run)

    def _noretry(self, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            err = e if isinstance(e, (AuthenticationFailed, ConnectionFailed, ConnectorError, ValidationFailed)) else self._translate(e)
            if isinstance(err, TransientError):
                raise ConnectorError(f"{err} (outcome of this statement is unknown; verify the target table before re-running)") from None
            raise err from None

    # ------------------------------------------------------------ discovery
    def test_connection(self) -> TestResult:
        log.info("databricks connection test", extra={"host": self.host})
        try:
            rows = self._execute("SELECT current_version().dbsql_version, current_user()", fetch=True, what="test")
            ver, user = (rows[0][0], rows[0][1]) if rows else ("unknown", "unknown")
            vol_note = ""
            if self.volume:
                self._execute(f"LIST '/Volumes/{self.volume[0]}/{self.volume[1]}/{self.volume[2]}/'", fetch=True, what="volume check")
                vol_note = f" Staging volume {'.'.join(self.volume)} is accessible."
            else:
                vol_note = " No staging volume configured: using the slower INSERT strategy."
            return TestResult(True, f"Connected to Databricks SQL as {user}.{vol_note}", str(ver),
                              {"user": user, "strategy": self.strategy})
        except (AuthenticationFailed, ConnectionFailed, ConnectorError, ValidationFailed) as e:
            log.warning("databricks connection failed", extra={"error": e.message})
            return TestResult(False, e.message)

    def _meta(self, fn_name: str, **kw) -> list[dict]:
        def run():
            self.connect()
            with self._conn.cursor() as cur:
                getattr(cur, fn_name)(**kw)
                cols = [d[0] for d in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]
        return self._retrying(run, fn_name)

    @staticmethod
    def _g(row: dict, *keys):
        low = {k.lower(): v for k, v in row.items()}
        for k in keys:
            if k.lower() in low:
                return low[k.lower()]
        return None

    def list_catalogs(self) -> list[str]:
        rows = self._meta("catalogs")
        return sorted(str(self._g(r, "TABLE_CAT", "catalog") ) for r in rows)

    def list_schemas(self, catalog: str) -> list[str]:
        ident(catalog)
        rows = self._meta("schemas", catalog_name=catalog)
        return sorted(str(self._g(r, "TABLE_SCHEM", "databaseName", "schema")) for r in rows
                      if str(self._g(r, "TABLE_SCHEM", "databaseName", "schema")).lower() != "information_schema")

    def list_tables(self, catalog: str, schema: str) -> list[str]:
        ident(catalog); ident(schema)
        rows = self._meta("tables", catalog_name=catalog, schema_name=schema)
        return sorted(str(self._g(r, "TABLE_NAME", "tableName")) for r in rows
                      if not str(self._g(r, "TABLE_NAME")).startswith("_dm_stg_"))

    def get_table_columns(self, catalog: str, schema: str, table: str) -> list[dict]:
        ident(catalog); ident(schema); ident(table)
        rows = self._meta("columns", catalog_name=catalog, schema_name=schema, table_name=table)
        out = [{"name": self._g(r, "COLUMN_NAME"), "type": self._g(r, "TYPE_NAME"),
                "nullable": str(self._g(r, "IS_NULLABLE") or "YES").upper() != "NO",
                "position": self._g(r, "ORDINAL_POSITION")} for r in rows]
        return sorted(out, key=lambda c: c["position"] or 0)

    def table_exists(self, catalog: str, schema: str, table: str) -> bool:
        return table in self.list_tables(catalog, schema)

    # ------------------------------------------------------------ DDL
    @staticmethod
    def _col_ddl(c: DestColumn) -> str:
        return f"{ident(c.name)} {databricks_ddl_type(c.canonical)}"

    def create_table(self, catalog, schema, table, columns, if_not_exists=True) -> None:
        ddl = ", ".join(self._col_ddl(c) for c in columns)
        self._execute(f"CREATE TABLE {'IF NOT EXISTS ' if if_not_exists else ''}{fq(catalog, schema, table)} ({ddl}) USING DELTA",
                      what="create table")
        log.info("destination table ensured", extra={"table": f"{catalog}.{schema}.{table}"})

    def staging_name(self, table: str, job_id: str) -> str:
        return f"_dm_stg_{job_id.replace('-', '')[:10]}_{re.sub(r'[^A-Za-z0-9_]', '_', table)[:60]}"

    def create_staging_table(self, catalog, schema, table, columns, job_id) -> str:
        name = self.staging_name(table, job_id)
        ddl = ", ".join([self._col_ddl(c) for c in columns] + [f"{BATCH_COL} BIGINT"])
        self._execute(f"CREATE OR REPLACE TABLE {fq(catalog, schema, name)} ({ddl}) USING DELTA", what="create staging")
        self._staging_tables.append((catalog, schema, name))
        return name

    # ------------------------------------------------------------ loading
    def load_batch(self, catalog, schema, staging, columns, batch_no, rows, job_id) -> int:
        if not rows:
            return 0
        stg = fq(catalog, schema, staging)
        # Idempotency: clear any rows from a previous (possibly partial) attempt of this batch.
        self._execute(f"DELETE FROM {stg} WHERE {BATCH_COL} = :b", {"b": batch_no}, what="clear batch")
        if self.volume:
            self._load_via_volume(catalog, schema, staging, columns, batch_no, rows, job_id)
        else:
            self._load_via_insert(stg, columns, batch_no, rows)
        return len(rows)

    def _load_via_volume(self, catalog, schema, staging, columns, batch_no, rows, job_id):
        vc, vs, vn = self.volume
        local_dir = os.path.join(self._local_root(), job_id, staging)
        os.makedirs(local_dir, exist_ok=True)
        self._local_dirs.add(os.path.join(self._local_root(), job_id))
        fname = f"batch_{batch_no:08d}.parquet"
        local = os.path.join(local_dir, fname)
        arrays = [pa.array([r[i] for r in rows], type=arrow_type(c.canonical)) for i, c in enumerate(columns)]
        arrays.append(pa.array([batch_no] * len(rows), type=pa.int64()))
        table = pa.Table.from_arrays(arrays, names=[c.name for c in columns] + [BATCH_COL])
        pq.write_table(table, local, compression="snappy")
        vdir = f"/Volumes/{vc}/{vs}/{vn}/dm_staging/{job_id}/{staging}"
        vpath = f"{vdir}/{fname}"
        self._volume_dirs.add(vdir)
        try:
            self._execute(f"PUT '{local}' INTO '{vpath}' OVERWRITE", what="upload parquet")
            self._execute(
                f"COPY INTO {fq(catalog, schema, staging)} FROM '{vpath}' FILEFORMAT = PARQUET "
                f"COPY_OPTIONS ('force' = 'true')", what="copy into")
            try:
                self._execute(f"REMOVE '{vpath}'", what="remove staged file", retry=False)
            except Exception:  # noqa: BLE001
                log.warning("could not remove staged file", extra={"path": vpath})
        finally:
            try:
                os.remove(local)
            except OSError:
                pass

    @staticmethod
    def _param_value(c: DestColumn, v: Any):
        if v is None:
            return None
        k = c.canonical.kind
        if k == Kind.BINARY:
            return bytes(v).hex()
        if k == Kind.DECIMAL:
            return str(v if isinstance(v, Decimal) else Decimal(str(v)))
        if k in (Kind.TIMESTAMP, Kind.TIMESTAMP_NTZ):
            return v.isoformat(sep=" ")
        if k == Kind.DATE:
            return v.isoformat()
        return v

    def _placeholder(self, c: DestColumn, name: str) -> str:
        k = c.canonical.kind
        if k == Kind.BINARY:
            return f"UNHEX(:{name})"
        return f"CAST(:{name} AS {databricks_ddl_type(c.canonical)})"

    def _load_via_insert(self, stg: str, columns, batch_no, rows):
        per_row = len(columns) + 1
        step = max(1, MAX_PARAMS // per_row)
        col_list = ", ".join([ident(c.name) for c in columns] + [BATCH_COL])
        for start in range(0, len(rows), step):
            chunk = rows[start:start + step]
            params, tuples = {}, []
            for ri, r in enumerate(chunk):
                ph = []
                for ci, c in enumerate(columns):
                    n = f"p{ri}_{ci}"
                    params[n] = self._param_value(c, r[ci])
                    ph.append(self._placeholder(c, n))
                params[f"b{ri}"] = batch_no
                ph.append(f"CAST(:b{ri} AS BIGINT)")
                tuples.append("(" + ", ".join(ph) + ")")
            self._execute(f"INSERT INTO {stg} ({col_list}) VALUES {', '.join(tuples)}", params, what="insert batch")

    def count_staging_rows(self, catalog, schema, staging) -> int:
        return int(self._execute(f"SELECT COUNT(*) FROM {fq(catalog, schema, staging)}", fetch=True, what="count staging")[0][0])

    def count_rows(self, catalog, schema, table) -> int:
        return int(self._execute(f"SELECT COUNT(*) FROM {fq(catalog, schema, table)}", fetch=True, what="count")[0][0])

    # ------------------------------------------------------------ finalize
    def finalize(self, catalog, schema, table, staging, columns, mode, merge_keys=None) -> None:
        tgt, stg = fq(catalog, schema, table), fq(catalog, schema, staging)
        cols = [ident(c.name) for c in columns]
        collist = ", ".join(cols)
        if mode in ("full_load", "overwrite"):
            stmt = f"INSERT OVERWRITE {tgt} ({collist}) SELECT {collist} FROM {stg}"
        elif mode in ("append", "incremental"):
            stmt = f"INSERT INTO {tgt} ({collist}) SELECT {collist} FROM {stg}"
        elif mode in ("merge", "incremental_merge"):
            if not merge_keys:
                raise ValidationFailed("Merge requires at least one key column.")
            keys = [ident(k) for k in merge_keys]
            on = " AND ".join(f"t.{k} = s.{k}" for k in keys)
            sets = ", ".join(f"t.{c} = s.{c}" for c in cols if c not in keys)
            matched = f"WHEN MATCHED THEN UPDATE SET {sets} " if sets else ""
            ins_vals = ", ".join(f"s.{c}" for c in cols)
            stmt = (f"MERGE INTO {tgt} t USING (SELECT {collist} FROM {stg}) s ON {on} {matched}"
                    f"WHEN NOT MATCHED THEN INSERT ({collist}) VALUES ({ins_vals})")
        else:
            raise ValidationFailed(f"Unknown transfer mode '{mode}'.")
        log.info("finalizing table", extra={"table": f"{catalog}.{schema}.{table}", "mode": mode})
        # INSERT OVERWRITE and MERGE are idempotent -> safe to retry. Plain INSERT INTO is not.
        idempotent = mode in ("full_load", "overwrite", "merge", "incremental_merge")
        self._execute(stmt, retry=idempotent, what="finalize")

    # ------------------------------------------------------------ cleanup
    def drop_table(self, catalog, schema, table) -> None:
        self._execute(f"DROP TABLE IF EXISTS {fq(catalog, schema, table)}", what="drop table")

    def cleanup_job(self, job_id: str) -> None:
        for c, s, n in list(self._staging_tables):
            try:
                self.drop_table(c, s, n)
            except Exception as e:  # noqa: BLE001
                log.warning("could not drop staging table", extra={"table": n, "error": str(e)[:200]})
        self._staging_tables.clear()
        for vdir in list(self._volume_dirs):
            try:
                self._execute(f"REMOVE '{vdir}/'", what="remove staged dir", retry=False)
            except Exception:  # noqa: BLE001
                pass
        self._volume_dirs.clear()
        for d in list(self._local_dirs):
            shutil.rmtree(d, ignore_errors=True)
        self._local_dirs.clear()

    def close(self) -> None:
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._conn = None
