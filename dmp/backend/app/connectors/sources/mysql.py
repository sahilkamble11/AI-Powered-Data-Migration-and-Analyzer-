"""MySQL / MariaDB source connector (PyMySQL)."""
from __future__ import annotations

import logging
import os
import tempfile
from typing import Any, Iterator, Optional, Sequence

import pymysql
from pymysql import err as myerr

from ...core.config import get_settings
from ...core.errors import (AuthenticationFailed, ConnectionFailed, ConnectorError, ConversionError,
                            NotFound, ValidationFailed)
from ...core.security import redact
from ..base import SourceConnector, TestResult, register_source
from ..types import (Batch, ColumnSchema, RowError, TableInfo, TableSchema, WatermarkFilter, Kind)
from .mysql_types import build_converter, map_mysql_type

log = logging.getLogger("connector.mysql")

SYSTEM_DBS = {"information_schema", "mysql", "performance_schema", "sys"}
WATERMARK_KINDS = {Kind.TINYINT, Kind.SMALLINT, Kind.INT, Kind.BIGINT, Kind.DECIMAL,
                   Kind.DATE, Kind.TIMESTAMP, Kind.TIMESTAMP_NTZ}


def q(identifier: str) -> str:
    """Quote an identifier. Only ever called with names verified against information_schema."""
    return "`" + identifier.replace("`", "``") + "`"


class MySQLConnector(SourceConnector):
    type_name = "mysql"

    def __init__(self, config: dict, secrets: dict):
        self.host = config.get("host") or ""
        self.port = int(config.get("port") or 3306)
        self.username = config.get("username") or ""
        self.default_database = config.get("database") or None
        self.ssl_mode = (config.get("ssl_mode") or "disabled").lower()
        self.ssl_ca_pem = config.get("ssl_ca_pem") or None
        self.password = secrets.get("password", "")
        self._conn: Optional[pymysql.connections.Connection] = None
        self._ca_file: Optional[str] = None
        self.settings = get_settings()

    # ------------------------------------------------------------ connection
    def _ssl_arg(self):
        if self.ssl_mode in ("", "disabled"):
            return None
        if self.ssl_mode == "required":
            return {"check_hostname": False, "verify_mode": False}
        if self.ssl_mode in ("verify_ca", "verify_identity"):
            ca = None
            if self.ssl_ca_pem:
                if not self._ca_file:
                    fd, self._ca_file = tempfile.mkstemp(suffix=".pem")
                    with os.fdopen(fd, "w") as fh:
                        fh.write(self.ssl_ca_pem)
                ca = self._ca_file
            return {"ca": ca, "check_hostname": self.ssl_mode == "verify_identity", "verify_mode": True}
        raise ValidationFailed(f"Unsupported ssl_mode '{self.ssl_mode}'")

    def _new_connection(self, database: Optional[str] = None, streaming: bool = False):
        s = self.settings
        try:
            return pymysql.connect(
                host=self.host, port=self.port, user=self.username, password=self.password,
                database=database, charset="utf8mb4",
                connect_timeout=s.source_connect_timeout,
                read_timeout=s.source_read_timeout, write_timeout=s.source_read_timeout,
                ssl=self._ssl_arg(),
                # Read TIMESTAMP values as UTC so conversion is deterministic.
                init_command="SET time_zone='+00:00', SESSION net_write_timeout=3600"
                if streaming else "SET time_zone='+00:00'",
                autocommit=True,
            )
        except myerr.OperationalError as e:
            raise self._translate(e) from None
        except (OSError, TimeoutError) as e:
            raise ConnectionFailed(f"Cannot reach MySQL at {self.host}:{self.port}: {type(e).__name__} (check host, port, firewall).") from None

    def _translate(self, e: Exception) -> Exception:
        code = e.args[0] if e.args and isinstance(e.args[0], int) else None
        msg = redact(str(e.args[1] if len(e.args) > 1 else e))
        if code == 1045:
            return AuthenticationFailed("Access denied: check the MySQL username and password.")
        if code == 1044:
            return AuthenticationFailed("The MySQL user has no permission on that database.")
        if code == 1049:
            return NotFound("The MySQL database does not exist.")
        if code in (2003, 2002, 2005, 2013, 2006):
            return ConnectionFailed(f"Cannot reach MySQL at {self.host}:{self.port} ({msg}). Check host, port, network/firewall and SSL settings.")
        if code == 1146:
            return NotFound("The MySQL table does not exist.")
        return ConnectorError(f"MySQL error {code}: {msg}")

    def connect(self) -> None:
        if self._conn is None or not self._conn.open:
            self._conn = self._new_connection(self.default_database)

    @property
    def conn(self):
        if self._conn is None or not self._conn.open:
            self._conn = self._new_connection(self.default_database)
        else:
            try:
                self._conn.ping(reconnect=False)
            except myerr.Error:
                self._conn = self._new_connection(self.default_database)
        return self._conn

    def _query(self, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
        try:
            with self.conn.cursor() as cur:
                cur.execute(sql, params)
                return list(cur.fetchall())
        except myerr.Error as e:
            raise self._translate(e) from None

    def test_connection(self) -> TestResult:
        log.info("mysql connection test", extra={"host": self.host, "port": self.port, "user": self.username})
        try:
            ver = self._query("SELECT VERSION()")[0][0]
            n = len(self.list_databases())
            log.info("mysql connection ok", extra={"version": ver})
            return TestResult(True, f"Connected to MySQL {ver}. {n} accessible database(s).", ver, {"databases": n})
        except (ConnectionFailed, ConnectorError, NotFound) as e:
            log.warning("mysql connection failed", extra={"error": e.message})
            return TestResult(False, e.message)

    # ------------------------------------------------------------ discovery
    def list_databases(self) -> list[str]:
        rows = self._query("SELECT SCHEMA_NAME FROM information_schema.SCHEMATA ORDER BY SCHEMA_NAME")
        return [r[0] for r in rows if r[0].lower() not in SYSTEM_DBS]

    def list_schemas(self, database: str) -> list[str]:
        return []  # MySQL: database == schema

    def _require_db(self, database: str) -> None:
        if not database:
            raise ValidationFailed("A database name is required.")
        if not self._query("SELECT 1 FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s", (database,)):
            raise NotFound(f"Database '{database}' does not exist or is not accessible.")

    def list_tables(self, database: str, schema: Optional[str] = None) -> list[TableInfo]:
        self._require_db(database)
        rows = self._query(
            "SELECT TABLE_NAME, TABLE_ROWS, DATA_LENGTH + INDEX_LENGTH FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME", (database,))
        log.info("mysql tables discovered", extra={"database": database, "tables": len(rows)})
        return [TableInfo(r[0], None, int(r[1]) if r[1] is not None else None, int(r[2]) if r[2] is not None else None) for r in rows]

    def get_table_metadata(self, database: str, table: str, schema: Optional[str] = None) -> TableInfo:
        self._require_db(database)
        rows = self._query(
            "SELECT TABLE_NAME, TABLE_ROWS, DATA_LENGTH + INDEX_LENGTH, TABLE_TYPE FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (database, table))
        if not rows:
            raise NotFound(f"Table '{database}.{table}' does not exist.")
        r = rows[0]
        return TableInfo(r[0], None, int(r[1]) if r[1] is not None else None,
                         int(r[2]) if r[2] is not None else None, r[3])

    def get_table_schema(self, database: str, table: str, schema: Optional[str] = None) -> TableSchema:
        info = self.get_table_metadata(database, table)
        cols = self._query(
            "SELECT COLUMN_NAME, DATA_TYPE, COLUMN_TYPE, IS_NULLABLE, ORDINAL_POSITION, NUMERIC_PRECISION, "
            "NUMERIC_SCALE, COLUMN_KEY FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s "
            "ORDER BY ORDINAL_POSITION", (database, table))
        idx = self._query(
            "SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME, SEQ_IN_INDEX FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s ORDER BY INDEX_NAME, SEQ_IN_INDEX", (database, table))
        pk: list[str] = []
        uniques: dict[str, list[str]] = {}
        for name, non_unique, col, _ in idx:
            if name == "PRIMARY":
                pk.append(col)
            elif int(non_unique) == 0:
                uniques.setdefault(name, []).append(col)
        columns: list[ColumnSchema] = []
        for name, dtype, ctype, nullable, pos, prec, scale, _key in cols:
            canon, note, warn, unsup = map_mysql_type(dtype, ctype, prec, scale)
            columns.append(ColumnSchema(
                name=name, source_type=ctype, canonical=canon, nullable=(nullable == "YES"),
                position=int(pos), is_primary_key=name in pk,
                is_unique=any(name in u and len(u) == 1 for u in uniques.values()),
                note=note, warning=warn, unsupported=unsup))
        return TableSchema(table, columns, pk, list(uniques.values()), info.approx_rows)

    # ------------------------------------------------------------ data access
    def _table_ref(self, database: str, table: str) -> tuple[str, TableSchema]:
        ts = self.get_table_schema(database, table)   # verifies db + table exist
        return f"{q(database)}.{q(table)}", ts

    def _watermark_sql(self, ts: TableSchema, wm: Optional[WatermarkFilter]) -> tuple[str, list]:
        if not wm:
            return "", []
        col = ts.column(wm.column)  # KeyError -> validated by caller
        if col.canonical is None or col.canonical.kind not in WATERMARK_KINDS:
            raise ValidationFailed(f"Column '{wm.column}' ({col.source_type}) cannot be used as a watermark.")
        parts, params = [], []
        if wm.lower_exclusive is not None:
            parts.append(f"{q(wm.column)} > %s"); params.append(wm.lower_exclusive)
        if wm.upper_inclusive is not None:
            parts.append(f"{q(wm.column)} <= %s"); params.append(wm.upper_inclusive)
        return (" WHERE " + " AND ".join(parts), params) if parts else ("", [])

    def count_rows(self, database, table, watermark=None, schema=None) -> int:
        ref, ts = self._table_ref(database, table)
        where, params = self._watermark_sql(ts, watermark)
        return int(self._query(f"SELECT COUNT(*) FROM {ref}{where}", params)[0][0])

    def get_max_value(self, database, table, column, schema=None):
        ref, ts = self._table_ref(database, table)
        try:
            ts.column(column)
        except KeyError:
            raise ValidationFailed(f"Column '{column}' does not exist in {database}.{table}.")
        return self._query(f"SELECT MAX({q(column)}) FROM {ref}")[0][0]

    def profile_table(self, database: str, table: str, columns: list[str] | None = None,
                      schema: str | None = None) -> dict:
        """Return SQL-aggregate profiling data without loading table contents into memory."""
        ref, ts = self._table_ref(database, table)
        selected = columns or [c.name for c in ts.columns]
        unknown = [c for c in selected if c not in {x.name for x in ts.columns}]
        if unknown:
            raise ValidationFailed(f"Unknown column(s): {', '.join(unknown)}")
        count = int(self._query(f"SELECT COUNT(*) FROM {ref}")[0][0])
        profile: dict[str, dict] = {}
        by_name = {c.name: c for c in ts.columns}
        for name in selected:
            col = by_name[name]
            expr = q(name)
            row = self._query(
                f"SELECT COUNT(*) - COUNT({expr}), COUNT(DISTINCT {expr}), "
                f"MIN({expr}), MAX({expr}), "
                f"{'MAX(CHAR_LENGTH(' + expr + '))' if col.canonical and col.canonical.kind == Kind.STRING else 'NULL'} "
                f"FROM {ref}"
            )[0]
            profile[name] = {
                "row_count": count,
                "null_count": int(row[0]),
                "null_percent": round(100.0 * int(row[0]) / count, 4) if count else 0.0,
                "distinct_count": int(row[1]),
                "min": str(row[2]) if row[2] is not None else None,
                "max": str(row[3]) if row[3] is not None else None,
                "max_string_length": int(row[4]) if row[4] is not None else None,
            }
        duplicates = 0
        if ts.primary_key:
            key_sql = ", ".join(q(k) for k in ts.primary_key)
            duplicates = int(self._query(
                f"SELECT COUNT(*) FROM (SELECT {key_sql} FROM {ref} "
                f"GROUP BY {key_sql} HAVING COUNT(*) > 1) dm_duplicates")[0][0])
        return {
            "table": table,
            "row_count": count,
            "duplicate_primary_key_groups": duplicates,
            "columns": profile,
        }

    def read_table(self, database, table, columns, batch_size, watermark=None,
                   on_conversion_error="fail", schema=None) -> Iterator[Batch]:
        ref, ts = self._table_ref(database, table)
        by_name = {c.name: c for c in ts.columns}
        missing = [c for c in columns if c not in by_name]
        if missing:
            raise ValidationFailed(f"Unknown column(s) in {database}.{table}: {', '.join(missing)}")
        if not columns:
            raise ValidationFailed("No columns selected.")
        bad = [c for c in columns if by_name[c].unsupported]
        if bad:
            raise ValidationFailed(f"Unsupported column type(s): {', '.join(bad)}. Exclude them from the transfer.")
        if not 1 <= batch_size <= self.settings.max_batch_size:
            raise ValidationFailed(f"batch_size must be between 1 and {self.settings.max_batch_size}.")
        if on_conversion_error not in ("fail", "skip"):
            raise ValidationFailed("on_conversion_error must be 'fail' or 'skip'.")

        # data_type (not column_type) drives converters like TIME/SET; recompute precisely:
        dtypes = {r[0]: r[1] for r in self._query(
            "SELECT COLUMN_NAME, DATA_TYPE FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
            (database, table))}
        convs = [build_converter(dtypes[c], by_name[c].source_type, by_name[c].canonical) for c in columns]
        wm_idx = list(columns).index(watermark.column) if watermark and watermark.column in columns else None

        where, params = self._watermark_sql(ts, watermark)
        sql = f"SELECT {', '.join(q(c) for c in columns)} FROM {ref}{where}"

        conn = self._new_connection(database, streaming=True)   # dedicated streaming connection
        cur = None
        row_base = 0
        try:
            cur = conn.cursor(pymysql.cursors.SSCursor)          # server-side cursor: constant memory
            try:
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            except myerr.Error:
                pass
            cur.execute(sql, params)
            while True:
                raw = cur.fetchmany(batch_size)
                if not raw:
                    break
                out, errors, failed = [], [], 0
                for i, row in enumerate(raw):
                    try:
                        out.append(tuple(cv(v) for cv, v in zip(convs, row)))
                    except ConversionError as e:
                        col = next((columns[j] for j, (cv, v) in enumerate(zip(convs, row))
                                    if _fails(cv, v)), "?")
                        msg = f"Row {row_base + i}, column '{col}': {e.message}"
                        if on_conversion_error == "fail":
                            raise ConversionError(msg, details={"row": row_base + i, "column": col}) from None
                        failed += 1
                        if len(errors) < 20:
                            errors.append(RowError(row_base + i, col, e.message))
                maxw = None
                if wm_idx is not None and out:
                    vals = [r[wm_idx] for r in out if r[wm_idx] is not None]
                    maxw = max(vals) if vals else None
                yield Batch(rows=out, columns=list(columns), source_rows=len(raw), errors=errors,
                            failed_rows=failed, max_watermark=maxw)
                row_base += len(raw)
        except myerr.Error as e:
            raise self._translate(e) from None
        finally:
            try:
                if cur is not None:
                    cur.close()
            finally:
                conn.close()

    def close(self) -> None:
        try:
            if self._conn is not None and self._conn.open:
                self._conn.close()
        finally:
            self._conn = None
            if self._ca_file and os.path.exists(self._ca_file):
                os.remove(self._ca_file)
                self._ca_file = None


def _fails(cv, v) -> bool:
    try:
        cv(v)
        return False
    except ConversionError:
        return True


def _factory(config: dict, secrets: dict) -> MySQLConnector:
    return MySQLConnector(config, secrets)


register_source(
    "mysql", "MySQL", _factory, default_port=3306,
    config_fields=[
        {"name": "host", "label": "Host", "type": "text", "required": True},
        {"name": "port", "label": "Port", "type": "number", "required": True, "default": 3306},
        {"name": "username", "label": "Username", "type": "text", "required": True},
        {"name": "password", "label": "Password", "type": "password", "required": True, "secret": True},
        {"name": "database", "label": "Default database (optional)", "type": "text", "required": False},
        {"name": "ssl_mode", "label": "SSL mode", "type": "select", "default": "disabled",
         "options": ["disabled", "required", "verify_ca", "verify_identity"]},
        {"name": "ssl_ca_pem", "label": "CA certificate (PEM)", "type": "textarea", "required": False},
    ],
)
