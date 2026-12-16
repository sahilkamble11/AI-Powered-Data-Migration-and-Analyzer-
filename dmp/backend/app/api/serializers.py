from __future__ import annotations

from ..connectors.destinations.databricks_types import databricks_ddl_type
from ..connectors.types import TableInfo, TableSchema
from ..db.models import JobLog, TableRun, TransferJob


def iso(d):
    return d.isoformat() + "Z" if d else None


def table_info(t: TableInfo) -> dict:
    return {"name": t.name, "approx_rows": t.approx_rows, "size_bytes": t.size_bytes, "type": t.table_type}


def table_schema(ts: TableSchema) -> dict:
    return {
        "table": ts.table, "approx_rows": ts.approx_rows, "primary_key": ts.primary_key, "unique_keys": ts.unique_keys,
        "columns": [{
            "name": c.name, "source_type": c.source_type, "nullable": c.nullable, "position": c.position,
            "is_primary_key": c.is_primary_key, "is_unique": c.is_unique,
            "databricks_type": databricks_ddl_type(c.canonical) if c.canonical else None,
            "note": c.note, "warning": c.warning, "unsupported": c.unsupported,
            "can_be_watermark": bool(c.canonical and c.canonical.kind.value in
                                     {"TINYINT", "SMALLINT", "INT", "BIGINT", "DECIMAL", "DATE", "TIMESTAMP", "TIMESTAMP_NTZ"}),
        } for c in ts.columns],
    }


def table_run(r: TableRun) -> dict:
    return {
        "id": r.id, "source_database": r.source_database, "source_table": r.source_table, "destination": r.destination,
        "mode": r.mode, "status": r.status, "rows_read": r.rows_read, "rows_written": r.rows_written,
        "failed_rows": r.failed_rows, "source_row_count": r.source_row_count,
        "dest_row_count_before": r.dest_row_count_before, "dest_row_count_after": r.dest_row_count_after,
        "batches": r.batches, "verified": r.verified, "verification_note": r.verification_note,
        "warnings": r.warnings or [], "error": r.error, "watermark_column": r.watermark_column,
        "watermark_before": r.watermark_before, "watermark_after": r.watermark_after,
        "started_at": iso(r.started_at), "finished_at": iso(r.finished_at),
        "progress": _pct(r),
    }


def _pct(r: TableRun):
    if r.status in ("succeeded", "completed_with_warnings"):
        return 100.0
    if r.source_row_count:
        return round(min(100.0, 100.0 * (r.rows_read or 0) / r.source_row_count), 1)
    return 0.0


def job(j: TransferJob, with_tables: bool = False) -> dict:
    from ..db.models import utcnow
    end = j.finished_at or (utcnow() if j.started_at else None)
    dur = (end - j.started_at).total_seconds() if j.started_at and end else None
    done = sum(1 for t in j.tables if t.status in ("succeeded", "completed_with_warnings", "failed", "cancelled")) if j.tables else 0
    prog = 0.0
    if j.total_tables:
        prog = sum(_pct(t) if t.status not in ("failed", "cancelled") else 100.0 for t in j.tables) / j.total_tables
    if j.status in ("succeeded", "completed_with_warnings"):
        prog = 100.0
    d = {
        "id": j.id, "name": j.name, "status": j.status, "source_name": j.source_name,
        "destination_name": j.destination_name, "source_connection_id": j.source_connection_id,
        "destination_connection_id": j.destination_connection_id,
        "total_tables": j.total_tables, "completed_tables": j.completed_tables, "failed_tables": j.failed_tables,
        "finished_tables": done, "current_table": j.current_table, "rows_read": j.rows_read,
        "rows_written": j.rows_written, "failed_rows": j.failed_rows, "progress": round(prog, 1),
        "error": j.error, "cancel_requested": j.cancel_requested, "created_at": iso(j.created_at),
        "started_at": iso(j.started_at), "finished_at": iso(j.finished_at), "duration_seconds": dur,
    }
    if with_tables:
        d["tables"] = [table_run(t) for t in j.tables]
        d["config"] = j.config
    return d


def log_entry(l: JobLog) -> dict:
    return {"id": l.id, "ts": iso(l.ts), "level": l.level, "table": l.table, "message": l.message}
