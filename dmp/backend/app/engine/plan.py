"""Transfer configuration models + the planner that validates them against real source/destination metadata."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from ..connectors.base import DestinationConnector, SourceConnector
from ..connectors.destinations.databricks_types import databricks_ddl_type
from ..connectors.sources.mysql import WATERMARK_KINDS
from ..connectors.types import DestColumn, TableSchema

Mode = Literal["full_load", "append", "overwrite", "incremental", "merge"]
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]{0,254}$")


class TableSpec(BaseModel):
    source_table: str = Field(min_length=1, max_length=255)
    dest_table: Optional[str] = Field(default=None, max_length=255)
    mode: Mode = "full_load"
    columns: Optional[list[str]] = None               # None => all columns
    merge_keys: Optional[list[str]] = None            # default: primary key
    incremental_column: Optional[str] = None
    incremental_write: Literal["append", "merge"] = "append"


class DestinationTarget(BaseModel):
    catalog: str = Field(min_length=1, max_length=255)
    schema_name: str = Field(min_length=1, max_length=255, alias="schema")
    model_config = {"populate_by_name": True}


class TransferOptions(BaseModel):
    batch_size: int = Field(default=10_000, ge=1, le=500_000)
    on_conversion_error: Literal["fail", "skip"] = "fail"
    continue_on_error: bool = True


class TransferRequest(BaseModel):
    migration_session_id: Optional[str] = None
    name: Optional[str] = Field(default=None, max_length=200)
    source_connection_id: str
    destination_connection_id: str
    source_database: str = Field(min_length=1, max_length=255)
    destination: DestinationTarget
    tables: list[TableSpec] = Field(min_length=1, max_length=500)
    options: TransferOptions = TransferOptions()

    @field_validator("tables")
    @classmethod
    def _unique(cls, v):
        names = [t.source_table for t in v]
        if len(set(names)) != len(names):
            raise ValueError("Each source table can only be selected once per transfer.")
        return v


@dataclass
class PlannedTable:
    spec: TableSpec
    source_database: str
    source_table: str
    catalog: str
    schema: str
    dest_table: str
    mode: str
    columns: list[DestColumn]
    merge_keys: list[str] = field(default_factory=list)       # destination names
    watermark_column: Optional[str] = None                    # source name
    dest_exists: bool = False
    dest_rows: Optional[int] = None
    source_schema: Optional[TableSchema] = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def destination(self) -> str:
        return f"{self.catalog}.{self.schema}.{self.dest_table}"

    @property
    def effective_finalize_mode(self) -> str:
        if self.mode == "incremental":
            return "incremental_merge" if self.spec.incremental_write == "merge" else "incremental"
        return self.mode

    def to_dict(self) -> dict:
        return {
            "source_table": self.source_table, "destination": self.destination, "dest_table": self.dest_table,
            "mode": self.mode, "merge_keys": self.merge_keys, "watermark_column": self.watermark_column,
            "dest_exists": self.dest_exists, "dest_rows": self.dest_rows,
            "approx_rows": self.source_schema.approx_rows if self.source_schema else None,
            "columns": [{"source": c.source_name, "name": c.name, "databricks_type": databricks_ddl_type(c.canonical),
                         "nullable": c.nullable} for c in self.columns],
            "errors": self.errors, "warnings": self.warnings, "valid": not self.errors,
        }


def sanitize(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if not s or not re.match(r"[A-Za-z_]", s[0]):
        s = "_" + s
    return s[:255]


def _base(t: str) -> str:
    return (t or "").upper().split("(")[0].strip()


def build_plan(req: TransferRequest, source: SourceConnector, dest: DestinationConnector) -> list[PlannedTable]:
    cat, sch = req.destination.catalog, req.destination.schema_name
    if sch not in dest.list_schemas(cat):
        raise_missing = f"Destination schema '{cat}.{sch}' does not exist or is not accessible."
        return [PlannedTable(t, req.source_database, t.source_table, cat, sch, t.dest_table or sanitize(t.source_table),
                             t.mode, [], errors=[raise_missing]) for t in req.tables]
    existing = {t.lower(): t for t in dest.list_tables(cat, sch)}
    planned: list[PlannedTable] = []
    used: set[str] = set()

    for spec in req.tables:
        dname = spec.dest_table or sanitize(spec.source_table)
        p = PlannedTable(spec, req.source_database, spec.source_table, cat, sch, dname, spec.mode, [])
        planned.append(p)
        if not _NAME.match(dname):
            p.errors.append(f"Destination table name '{dname}' is invalid (letters, digits, '_' or '-').")
        if dname.lower() in used:
            p.errors.append(f"Another selected table also targets '{dname}'.")
        used.add(dname.lower())
        try:
            ts = source.get_table_schema(req.source_database, spec.source_table)
        except Exception as e:  # noqa: BLE001
            p.errors.append(getattr(e, "message", None) or str(e))
            continue
        p.source_schema = ts
        by = {c.name: c for c in ts.columns}
        selected = spec.columns or [c.name for c in ts.columns]
        unknown = [c for c in selected if c not in by]
        if unknown:
            p.errors.append(f"Unknown column(s): {', '.join(unknown)}")
            continue
        seen: dict[str, str] = {}
        for cn in selected:
            col = by[cn]
            if col.unsupported or col.canonical is None:
                p.errors.append(f"Column '{cn}' has unsupported type {col.source_type}. Deselect it to continue.")
                continue
            dn = sanitize(cn)
            if dn.lower() in seen:
                p.errors.append(f"Columns '{seen[dn.lower()]}' and '{cn}' collide as '{dn}' in Databricks.")
                continue
            seen[dn.lower()] = cn
            if dn != cn:
                p.warnings.append(f"Column '{cn}' renamed to '{dn}'.")
            if col.warning and col.note:
                p.warnings.append(f"{cn}: {col.note}")
            p.columns.append(DestColumn(dn, cn, col.canonical, col.nullable))
        if not p.columns:
            p.errors.append("No columns selected.")
            continue
        name_of = {c.source_name: c.name for c in p.columns}

        # destination state
        p.dest_exists = dname.lower() in existing
        existing_cols = {}
        if p.dest_exists:
            try:
                existing_cols = {c["name"].lower(): c for c in dest.get_table_columns(cat, sch, existing[dname.lower()])}
                p.dest_rows = dest.count_rows(cat, sch, existing[dname.lower()])
            except Exception as e:  # noqa: BLE001
                p.errors.append(f"Cannot inspect destination table: {getattr(e, 'message', e)}")

        mode = spec.mode
        if mode == "full_load" and p.dest_exists and (p.dest_rows or 0) > 0:
            p.errors.append(f"Full Load requires an empty or new destination, but {p.destination} has {p.dest_rows:,} rows. "
                            "Use Overwrite, Append or Merge instead.")
        if p.dest_exists and existing_cols:
            for c in p.columns:
                ec = existing_cols.get(c.name.lower())
                if ec is None:
                    p.errors.append(f"Destination table is missing column '{c.name}'.")
                elif _base(ec["type"]) != _base(databricks_ddl_type(c.canonical)):
                    p.errors.append(f"Column '{c.name}' is {ec['type']} in Databricks but {databricks_ddl_type(c.canonical)} is required.")
            extra = [n for n in existing_cols if n not in {c.name.lower() for c in p.columns}]
            if extra and mode in ("full_load", "overwrite"):
                p.errors.append(f"Destination has extra columns ({', '.join(extra)}); overwrite would drop them. Use a new table or Append/Merge.")
        # keys
        needs_keys = mode == "merge" or (mode == "incremental" and spec.incremental_write == "merge")
        if needs_keys:
            keys = spec.merge_keys or ts.primary_key or (ts.unique_keys[0] if ts.unique_keys else [])
            if not keys:
                p.errors.append("Merge requires a primary or unique key; this table has none and no merge keys were provided.")
            else:
                miss = [k for k in keys if k not in name_of]
                if miss:
                    p.errors.append(f"Merge key column(s) not selected: {', '.join(miss)}.")
                else:
                    p.merge_keys = [name_of[k] for k in keys]
                    if spec.merge_keys and not (set(keys) == set(ts.primary_key) or any(set(keys) == set(u) for u in ts.unique_keys)):
                        p.warnings.append("Chosen merge keys are not a primary/unique key in MySQL; duplicate keys will make MERGE fail.")
        if mode == "incremental":
            wc = spec.incremental_column
            if not wc:
                p.errors.append("Incremental load requires a watermark column.")
            elif wc not in by:
                p.errors.append(f"Watermark column '{wc}' does not exist.")
            else:
                col = by[wc]
                if col.canonical is None or col.canonical.kind not in WATERMARK_KINDS:
                    p.errors.append(f"Column '{wc}' ({col.source_type}) cannot be a watermark (use an integer, decimal, date or timestamp column).")
                elif wc not in name_of:
                    p.errors.append("The watermark column must be one of the selected columns.")
                else:
                    p.watermark_column = wc
                    if col.nullable:
                        p.warnings.append(f"Watermark column '{wc}' is nullable; rows where it is NULL are never picked up incrementally.")
                    if not (col.is_primary_key or col.is_unique):
                        p.warnings.append("Rows updated without changing the watermark column, and rows committed late with an older value, are missed.")
                    if spec.incremental_write == "append":
                        p.warnings.append("Incremental append does not update changed rows; use incremental write = merge for upserts.")
        elif spec.incremental_column:
            p.warnings.append("Watermark column ignored (mode is not Incremental).")
        if (ts.approx_rows or 0) > 5_000_000:
            p.warnings.append("Large table: configure a Unity Catalog staging volume for much faster loading.")
    return planned
