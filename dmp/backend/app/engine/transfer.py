"""Source-agnostic transfer orchestration. Knows nothing about MySQL or Databricks specifics."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Protocol

from ..connectors.base import DestinationConnector, SourceConnector
from ..connectors.types import WatermarkFilter
from ..core.config import get_settings
from ..core.errors import AppError, ConnectionFailed, TransferCancelled, AuthenticationFailed
from ..core.security import redact
from .plan import PlannedTable, TransferOptions

log = logging.getLogger("engine")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ProgressSink(Protocol):
    def log(self, level: str, message: str, table: Optional[str] = None) -> None: ...
    def table_update(self, key: str, **fields) -> None: ...
    def get_watermark(self, planned: PlannedTable) -> Optional[Any]: ...
    def set_watermark(self, planned: PlannedTable, value: Any) -> None: ...


@dataclass
class TableResult:
    source_table: str
    status: str = "pending"            # succeeded | completed_with_warnings | failed | cancelled
    rows_read: int = 0
    rows_written: int = 0
    failed_rows: int = 0
    error: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    verified: Optional[bool] = None


@dataclass
class JobResult:
    status: str
    tables: list[TableResult]
    error: Optional[str] = None


class TransferEngine:
    def __init__(self, source: SourceConnector, dest: DestinationConnector, sink: ProgressSink, job_id: str,
                 options: TransferOptions, is_cancelled: Callable[[], bool] = lambda: False,
                 sleep: Callable[[float], None] = time.sleep):
        self.src, self.dst, self.sink, self.job_id = source, dest, sink, job_id
        self.opt, self.is_cancelled, self.sleep = options, is_cancelled, sleep
        self.settings = get_settings()

    # ------------------------------------------------------------ job
    def run(self, plan: list[PlannedTable]) -> JobResult:
        results: list[TableResult] = []
        try:
            for i, p in enumerate(plan):
                if self.is_cancelled():
                    results += [TableResult(q.source_table, "cancelled") for q in plan[i:]]
                    self.sink.log("WARNING", "Transfer cancelled before starting remaining tables")
                    break
                r = self._run_table_with_retries(p)
                results.append(r)
                if r.status == "failed" and not self.opt.continue_on_error:
                    results += [TableResult(q.source_table, "cancelled", error="Skipped after earlier failure") for q in plan[i + 1:]]
                    break
        finally:
            try:
                self.dst.cleanup_job(self.job_id)
            except Exception as e:  # noqa: BLE001
                self.sink.log("WARNING", f"Staging cleanup incomplete: {redact(str(e))[:200]}")
        return JobResult(self._job_status(results), results)

    @staticmethod
    def _job_status(rs: list[TableResult]) -> str:
        st = [r.status for r in rs]
        if any(s == "cancelled" for s in st) and not any(s == "failed" for s in st):
            return "cancelled"
        if all(s == "succeeded" for s in st):
            return "succeeded"
        if all(s == "failed" for s in st):
            return "failed"
        if any(s == "failed" for s in st):
            return "partial_failure"
        return "completed_with_warnings"

    # ------------------------------------------------------------ table
    def _run_table_with_retries(self, p: PlannedTable) -> TableResult:
        attempts = max(1, self.settings.max_retries)
        for attempt in range(1, attempts + 1):
            r = self._run_table(p, attempt)
            if r.status != "failed" or not getattr(r, "_retryable", False) or attempt == attempts:
                return r
            delay = self.settings.retry_backoff_seconds * (2 ** (attempt - 1))
            self.sink.log("WARNING", f"Retrying table (attempt {attempt + 1}/{attempts}) in {delay:.0f}s: {r.error}", p.source_table)
            self.sleep(delay)
        return r  # pragma: no cover

    def _run_table(self, p: PlannedTable, attempt: int) -> TableResult:
        key, res = p.source_table, TableResult(p.source_table)
        res._retryable = False  # type: ignore[attr-defined]
        started = _now()
        self.sink.table_update(key, status="running", started_at=started, rows_read=0, rows_written=0,
                               failed_rows=0, error=None, batches=0)
        self.sink.log("INFO", f"Starting {p.mode} of {p.source_database}.{p.source_table} -> {p.destination} (attempt {attempt})", key)
        staging: Optional[str] = None
        finalized = False
        try:
            wm_filter, new_wm, wm_before = self._watermark(p)
            if p.mode == "incremental":
                self.sink.table_update(key, watermark_column=p.watermark_column,
                                       watermark_before=str(wm_before) if wm_before is not None else None)
            if p.mode == "incremental" and new_wm is None:
                return self._finish_empty(p, res, "Source table has no rows with a watermark value; nothing to transfer.")
            if p.mode == "incremental" and wm_before is not None and new_wm <= wm_before:
                return self._finish_empty(p, res, f"No rows newer than watermark {wm_before}; nothing to transfer.")

            if not self.dst.table_exists(p.catalog, p.schema, p.dest_table):
                self.dst.create_table(p.catalog, p.schema, p.dest_table, p.columns)
                self.sink.log("INFO", f"Created destination table {p.destination}", key)
            before = self.dst.count_rows(p.catalog, p.schema, p.dest_table)
            source_count = self.src.count_rows(p.source_database, p.source_table, wm_filter)
            self.sink.table_update(key, source_row_count=source_count, dest_row_count_before=before)
            self.sink.log("INFO", f"Source rows to transfer: {source_count:,}", key)

            staging = self.dst.create_staging_table(p.catalog, p.schema, p.dest_table, p.columns, self.job_id)
            read = written = failed = batches = 0
            for batch in self.src.read_table(p.source_database, p.source_table, [c.source_name for c in p.columns],
                                             self.opt.batch_size, wm_filter, self.opt.on_conversion_error):
                if self.is_cancelled():
                    raise TransferCancelled()
                batches += 1
                read += batch.source_rows
                failed += batch.failed_rows
                for e in batch.errors:
                    self.sink.log("WARNING", f"Skipped row {e.row_index} ({e.column}): {e.message}", key)
                if batch.rows:
                    written += self.dst.load_batch(p.catalog, p.schema, staging, p.columns, batches, batch.rows, self.job_id)
                self.sink.table_update(key, rows_read=read, rows_written=written, failed_rows=failed, batches=batches)
                self.sink.log("DEBUG", f"Batch {batches}: read {batch.source_rows:,}, loaded {len(batch.rows):,}", key)
            res.rows_read, res.rows_written, res.failed_rows = read, written, failed

            staged = self.dst.count_staging_rows(p.catalog, p.schema, staging)
            if staged != written:
                raise AppError(f"Staging verification failed: loaded {written:,} rows but staging holds {staged:,}. Target table was not modified.")
            if failed:
                res.warnings.append(f"{failed:,} row(s) skipped due to conversion errors.")
            if source_count != read:
                res.warnings.append(f"Source count was {source_count:,} before reading but {read:,} rows were read (source changed during transfer).")

            if self.is_cancelled():
                raise TransferCancelled()
            # ---- point of no return: single atomic statement on the target ----
            self.sink.log("INFO", "Finalizing (atomic write to target; cancellation is deferred)", key)
            self.dst.finalize(p.catalog, p.schema, p.dest_table, staging, p.columns, p.effective_finalize_mode, p.merge_keys)
            finalized = True

            after = self.dst.count_rows(p.catalog, p.schema, p.dest_table)
            res.verified, note = self._verify(p, before, after, written)
            self.sink.table_update(key, dest_row_count_after=after, verified=res.verified, verification_note=note)
            if res.verified is False:
                res.warnings.append(note)
            if p.mode == "incremental" and new_wm is not None:
                self.sink.set_watermark(p, new_wm)         # only after a successful finalize
                self.sink.table_update(key, watermark_after=str(new_wm))
            res.status = "succeeded" if not res.warnings else "completed_with_warnings"
            self.sink.log("INFO", f"Done: {written:,} rows -> {p.destination}. Verification: {note}", key)
            return self._finish(key, res)
        except TransferCancelled:
            res.status = "cancelled"
            self.sink.log("WARNING", "Cancelled; target table unchanged", key)
            return self._finish(key, res)
        except Exception as e:  # noqa: BLE001
            msg = getattr(e, "message", None) or str(e)
            res.status, res.error = "failed", redact(msg)[:2000]
            if finalized:
                res.error += " (target was already modified)"
            # Transient network problems before finalize leave the target untouched => safe to retry whole table.
            res._retryable = (isinstance(e, ConnectionFailed) and not isinstance(e, AuthenticationFailed)) and not finalized  # type: ignore[attr-defined]
            log.exception("table transfer failed", extra={"job_id": self.job_id, "table": key})
            self.sink.log("ERROR", f"Failed: {res.error}", key)
            return self._finish(key, res)
        finally:
            if staging:
                try:
                    self.dst.drop_table(p.catalog, p.schema, staging)
                except Exception as e:  # noqa: BLE001
                    self.sink.log("WARNING", f"Could not drop staging table {staging}: {redact(str(e))[:160]}", key)

    def _finish(self, key: str, res: TableResult) -> TableResult:
        self.sink.table_update(key, status=res.status, error=res.error, warnings=res.warnings,
                               finished_at=_now(), rows_read=res.rows_read,
                               rows_written=res.rows_written, failed_rows=res.failed_rows)
        return res

    def _finish_empty(self, p: PlannedTable, res: TableResult, note: str) -> TableResult:
        res.status, res.verified = "succeeded", True
        self.sink.log("INFO", note, p.source_table)
        self.sink.table_update(p.source_table, verified=True, verification_note=note)
        return self._finish(p.source_table, res)

    # ------------------------------------------------------------ helpers
    def _watermark(self, p: PlannedTable):
        if p.mode != "incremental":
            return None, None, None
        before = self.sink.get_watermark(p)
        upper = self.src.get_max_value(p.source_database, p.source_table, p.watermark_column)
        wf = WatermarkFilter(p.watermark_column, before, upper) if upper is not None else None
        return wf, upper, before

    @staticmethod
    def _verify(p: PlannedTable, before: int, after: int, written: int) -> tuple[bool, str]:
        m = p.mode
        if m in ("full_load", "overwrite"):
            ok = after == written
            return ok, (f"Destination holds {after:,} rows = rows loaded." if ok else
                        f"Destination holds {after:,} rows but {written:,} were loaded.")
        if m == "append" or (m == "incremental" and p.spec.incremental_write == "append"):
            ok = after == before + written
            return ok, (f"Destination grew by {after - before:,} rows = rows loaded." if ok else
                        f"Destination grew by {after - before:,} rows but {written:,} were loaded.")
        ok = after >= before and after - before <= written
        return ok, f"Upsert applied: {written:,} source rows merged; destination {before:,} -> {after:,} rows."
