"""In-memory connector doubles used ONLY by tests. They implement the real interfaces faithfully
(staging, atomic finalize, idempotent batches) so the engine can be exercised without external systems."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from app.connectors.base import DestinationConnector, SourceConnector, TestResult
from app.connectors.types import (Batch, CanonicalType, ColumnSchema, Kind, TableInfo, TableSchema, WatermarkFilter)
from app.core.errors import ConnectionFailed, NotFound
from app.connectors.destinations.databricks_types import databricks_ddl_type


def col(name, kind=Kind.INT, pk=False, nullable=True, **kw):
    return ColumnSchema(name, kind.value.lower(), CanonicalType(kind, kw.get("precision"), kw.get("scale")),
                        nullable, 0, pk)


class FakeSource(SourceConnector):
    type_name = "fake"

    def __init__(self, tables: dict[str, tuple[TableSchema, list[tuple]]], fail_after_rows: Optional[int] = None):
        self.tables, self.fail_after_rows = tables, fail_after_rows
        self.reads = 0

    def connect(self): ...
    def close(self): ...
    def test_connection(self): return TestResult(True, "ok")
    def list_databases(self): return ["db"]
    def list_schemas(self, database): return []
    def list_tables(self, database, schema=None): return [TableInfo(n, None, len(r)) for n, (_, r) in self.tables.items()]

    def get_table_metadata(self, database, table, schema=None):
        if table not in self.tables:
            raise NotFound(f"Table '{table}' does not exist.")
        return TableInfo(table, None, len(self.tables[table][1]))

    def get_table_schema(self, database, table, schema=None):
        self.get_table_metadata(database, table)
        return self.tables[table][0]

    def _filtered(self, table, wm: Optional[WatermarkFilter]):
        ts, rows = self.tables[table]
        if not wm:
            return rows
        i = [c.name for c in ts.columns].index(wm.column)
        return [r for r in rows if r[i] is not None
                and (wm.lower_exclusive is None or r[i] > wm.lower_exclusive)
                and (wm.upper_inclusive is None or r[i] <= wm.upper_inclusive)]

    def count_rows(self, database, table, watermark=None, schema=None):
        return len(self._filtered(table, watermark))

    def get_max_value(self, database, table, column, schema=None):
        ts, rows = self.tables[table]
        i = [c.name for c in ts.columns].index(column)
        vals = [r[i] for r in rows if r[i] is not None]
        return max(vals) if vals else None

    def read_table(self, database, table, columns, batch_size, watermark=None, on_conversion_error="fail", schema=None):
        ts, _ = self.tables[table]
        names = [c.name for c in ts.columns]
        idx = [names.index(c) for c in columns]
        rows = self._filtered(table, watermark)
        sent = 0
        for s in range(0, len(rows), batch_size):
            chunk = rows[s:s + batch_size]
            if self.fail_after_rows is not None and sent >= self.fail_after_rows:
                raise ConnectionFailed("simulated connection drop")
            sent += len(chunk)
            yield Batch([tuple(r[i] for i in idx) for r in chunk], list(columns), len(chunk))


class FakeDestination(DestinationConnector):
    def __init__(self, existing: Optional[dict[str, tuple[list[str], list[tuple]]]] = None, schemas=("main.default",)):
        self.schemas = set(schemas)
        self.tables: dict[str, dict] = {}
        for n, (cols, rows) in (existing or {}).items():
            self.tables[n] = {"cols": cols, "types": {c: "INT" for c in cols}, "rows": list(rows)}
        self.staging: dict[str, dict] = {}
        self.statements: list[str] = []
        self.fail_batch_once: Optional[int] = None
        self.corrupt_staging = False
        self.finalize_calls = 0
        self.cleaned = False
        self.load_calls: list[int] = []

    def connect(self): ...
    def close(self): ...
    def test_connection(self): return TestResult(True, "ok")
    def list_catalogs(self): return sorted({s.split(".")[0] for s in self.schemas})
    def list_schemas(self, catalog): return [s.split(".")[1] for s in self.schemas if s.startswith(catalog + ".")]
    def list_tables(self, catalog, schema): return list(self.tables)
    def table_exists(self, catalog, schema, table): return table in self.tables
    def get_table_columns(self, catalog, schema, table):
        t = self.tables[table]
        return [{"name": c, "type": t["types"][c], "nullable": True, "position": i} for i, c in enumerate(t["cols"])]

    def create_table(self, catalog, schema, table, columns, if_not_exists=True):
        self.tables[table] = {"cols": [c.name for c in columns],
                              "types": {c.name: databricks_ddl_type(c.canonical) for c in columns}, "rows": []}

    def create_staging_table(self, catalog, schema, table, columns, job_id):
        name = f"_dm_stg_{table}"
        self.staging[name] = {"cols": [c.name for c in columns], "batches": {}}
        return name

    def load_batch(self, catalog, schema, staging, columns, batch_no, rows, job_id):
        self.load_calls.append(batch_no)
        if self.fail_batch_once == batch_no:
            self.fail_batch_once = None
            self.staging[staging]["batches"][batch_no] = list(rows[: len(rows) // 2])  # partial write
            raise ConnectionFailed("simulated transient failure")
        self.staging[staging]["batches"][batch_no] = list(rows)   # idempotent: replaces prior attempt
        return len(rows)

    def count_staging_rows(self, catalog, schema, staging):
        n = sum(len(b) for b in self.staging[staging]["batches"].values())
        return n + 1 if self.corrupt_staging else n

    def finalize(self, catalog, schema, table, staging, columns, mode, merge_keys=None):
        self.finalize_calls += 1
        t, rows = self.tables[table], [r for _, b in sorted(self.staging[staging]["batches"].items()) for r in b]
        self.statements.append(mode)
        if mode in ("full_load", "overwrite"):
            t["rows"] = rows
        elif mode in ("append", "incremental"):
            t["rows"] += rows
        else:
            ki = [t["cols"].index(k) for k in merge_keys]
            for r in rows:
                key = tuple(r[i] for i in ki)
                for j, ex in enumerate(t["rows"]):
                    if tuple(ex[i] for i in ki) == key:
                        t["rows"][j] = r
                        break
                else:
                    t["rows"].append(r)

    def count_rows(self, catalog, schema, table): return len(self.tables[table]["rows"])
    def drop_table(self, catalog, schema, table): self.staging.pop(table, None)
    def cleanup_job(self, job_id): self.cleaned = True


class MemorySink:
    def __init__(self):
        self.logs: list[tuple[str, str]] = []
        self.tables: dict[str, dict] = {}
        self.watermarks: dict[str, Any] = {}

    def log(self, level, message, table=None): self.logs.append((level, message))
    def table_update(self, key, **f): self.tables.setdefault(key, {}).update(f)
    def get_watermark(self, p): return self.watermarks.get(p.source_table)
    def set_watermark(self, p, v): self.watermarks[p.source_table] = v


def schema_of(name, *cols, pk=()):
    for i, c in enumerate(cols):
        c.position = i
        c.is_primary_key = c.name in pk
    return TableSchema(name, list(cols), list(pk), [], None)


def orders_source(n=25):
    ts = schema_of("orders", col("id", Kind.INT, pk=True, nullable=False), col("amount", Kind.INT),
                   col("updated", Kind.TIMESTAMP_NTZ, nullable=False), pk=("id",))
    rows = [(i, i * 10, datetime(2024, 1, 1, 0, i)) for i in range(1, n + 1)]
    return FakeSource({"orders": (ts, rows)})
