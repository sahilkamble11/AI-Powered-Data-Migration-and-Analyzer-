"""Job lifecycle: persistence-backed progress sink, background execution, cancellation, crash recovery."""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select, update

from ..core.config import get_settings
from ..core.errors import AppError, Conflict, NotFound, ValidationFailed
from ..core.security import redact
from ..db import watermarks as wm
from ..db.models import JobLog, TableRun, TransferJob, utcnow
from ..db.session import session_scope
from ..engine.plan import PlannedTable, TransferRequest, build_plan
from ..engine.transfer import TransferEngine
from . import connections as conn_svc

log = logging.getLogger("jobs")
ACTIVE = ("queued", "running")


class DbSink:
    """ProgressSink persisting to the application database (short transactions, thread-safe)."""

    def __init__(self, job_id: str, source_connection_id: str):
        self.job_id, self.source_connection_id = job_id, source_connection_id
        self._runs: dict[str, int] = {}
        self._lock = threading.Lock()

    def register(self, runs: dict[str, int]) -> None:
        self._runs = runs

    def log(self, level: str, message: str, table: Optional[str] = None) -> None:
        getattr(log, level.lower(), log.info)(message, extra={"job_id": self.job_id, "table": table})
        with session_scope() as s:
            s.add(JobLog(job_id=self.job_id, level=level, table=table, message=redact(message)[:4000]))

    def table_update(self, key: str, **fields: Any) -> None:
        with self._lock, session_scope() as s:
            run = s.get(TableRun, self._runs[key])
            for k, v in fields.items():
                setattr(run, k, v)
            job = s.get(TransferJob, self.job_id)
            # roll job counters up from table rows
            runs = s.scalars(select(TableRun).where(TableRun.job_id == self.job_id)).all()
            job.rows_read = sum(r.rows_read or 0 for r in runs)
            job.rows_written = sum(r.rows_written or 0 for r in runs)
            job.failed_rows = sum(r.failed_rows or 0 for r in runs)
            job.completed_tables = sum(1 for r in runs if r.status in ("succeeded", "completed_with_warnings"))
            job.failed_tables = sum(1 for r in runs if r.status == "failed")
            if fields.get("status") == "running":
                job.current_table = run.source_table

    def get_watermark(self, p: PlannedTable):
        with session_scope() as s:
            return wm.get_watermark(s, self._key(p))

    def set_watermark(self, p: PlannedTable, value: Any) -> None:
        with session_scope() as s:
            wm.set_watermark(s, self._key(p), f"{p.source_database}.{p.source_table} -> {p.destination}",
                             p.watermark_column or "", value, self.job_id)
        self.log("INFO", f"Watermark advanced to {wm.display(value)}", p.source_table)

    def _key(self, p: PlannedTable) -> str:
        return wm.make_key(self.source_connection_id, p.source_database, p.source_table, p.destination, p.watermark_column or "")


class JobManager:
    def __init__(self):
        self._pool: Optional[ThreadPoolExecutor] = None
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    @property
    def pool(self) -> ThreadPoolExecutor:
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=get_settings().max_concurrent_jobs, thread_name_prefix="transfer")
        return self._pool

    # -------------------------------------------------- startup recovery
    def recover_orphans(self) -> int:
        with session_scope() as s:
            jobs = s.scalars(select(TransferJob).where(TransferJob.status.in_(ACTIVE))).all()
            for j in jobs:
                j.status, j.finished_at = "failed", utcnow()
                j.error = "Interrupted by an application restart. Target tables are unchanged unless a finalize had completed; check the job log."
                for r in j.tables:
                    if r.status in ("pending", "running"):
                        r.status, r.error, r.finished_at = "failed", "Interrupted by an application restart.", utcnow()
            return len(jobs)

    # -------------------------------------------------- validate / start
    def _open(self, req: TransferRequest):
        with session_scope() as s:
            src_rec = conn_svc.get(s, req.source_connection_id, "source")
            dst_rec = conn_svc.get(s, req.destination_connection_id, "destination")
            return src_rec, dst_rec

    def validate(self, req: TransferRequest) -> list[PlannedTable]:
        src_rec, dst_rec = self._open(req)
        source, dest = conn_svc.source_for(src_rec), conn_svc.destination_for(dst_rec)
        try:
            source.connect(); dest.connect()
            return build_plan(req, source, dest)
        finally:
            source.close(); dest.close()

    def start(self, req: TransferRequest) -> str:
        src_rec, dst_rec = self._open(req)
        plan = self.validate(req)
        problems = [f"{p.source_table}: {e}" for p in plan for e in p.errors]
        if problems:
            raise ValidationFailed("Transfer configuration is invalid.", details={"problems": problems})
        with session_scope() as s:
            busy = {t for (t,) in s.execute(select(TableRun.destination).join(TransferJob).where(TransferJob.status.in_(ACTIVE)))}
            clash = [p.destination for p in plan if p.destination in busy]
            if clash:
                raise Conflict(f"Another running transfer is already writing to: {', '.join(clash)}")
            job = TransferJob(
                name=req.name or f"{req.source_database} → {req.destination.catalog}.{req.destination.schema_name}",
                source_connection_id=src_rec.id, destination_connection_id=dst_rec.id,
                source_name=src_rec.name, destination_name=dst_rec.name,
                config=req.model_dump(by_alias=True), total_tables=len(plan),
                total_rows_estimate=sum((p.source_schema.approx_rows or 0) for p in plan if p.source_schema))
            s.add(job)
            s.flush()
            for p in plan:
                s.add(TableRun(job_id=job.id, source_database=p.source_database, source_table=p.source_table,
                               destination=p.destination, mode=p.mode, watermark_column=p.watermark_column,
                               warnings=list(p.warnings)))
            s.flush()
            job_id = job.id
        with self._lock:
            self._cancel[job_id] = threading.Event()
        self.pool.submit(self._execute, job_id, req, plan, src_rec, dst_rec)
        log.info("transfer queued", extra={"job_id": job_id, "tables": len(plan)})
        return job_id

    # -------------------------------------------------- worker
    def _execute(self, job_id: str, req: TransferRequest, plan: list[PlannedTable], src_rec, dst_rec) -> None:
        ev = self._cancel[job_id]
        sink = DbSink(job_id, src_rec.id)
        source = dest = None
        try:
            with session_scope() as s:
                job = s.get(TransferJob, job_id)
                job.status, job.started_at = "running", utcnow()
                if ev.is_set():
                    job.status, job.finished_at = "cancelled", utcnow()
                    for r in job.tables:
                        r.status, r.finished_at = "cancelled", utcnow()
                    return
                runs = {r.source_table: r.id for r in job.tables}
            sink.register(runs)
            sink.log("INFO", f"Job {job_id} started: {len(plan)} table(s)")
            source, dest = conn_svc.source_for(src_rec), conn_svc.destination_for(dst_rec)
            source.connect(); dest.connect()
            engine = TransferEngine(source, dest, sink, job_id, req.options, ev.is_set)
            result = engine.run(plan)
            with session_scope() as s:
                job = s.get(TransferJob, job_id)
                job.status, job.finished_at, job.current_table = result.status, utcnow(), None
                failed = [t for t in result.tables if t.status == "failed"]
                if failed:
                    job.error = "; ".join(f"{t.source_table}: {t.error}" for t in failed)[:4000]
            sink.log("INFO" if result.status in ("succeeded", "completed_with_warnings") else "ERROR",
                     f"Job finished with status '{result.status}'")
        except Exception as e:  # noqa: BLE001
            log.exception("job crashed", extra={"job_id": job_id})
            msg = redact(getattr(e, "message", None) or str(e))[:2000]
            with session_scope() as s:
                job = s.get(TransferJob, job_id)
                job.status, job.finished_at, job.error = "failed", utcnow(), msg
                for r in job.tables:
                    if r.status in ("pending", "running"):
                        r.status, r.error, r.finished_at = "failed", msg, utcnow()
            try:
                sink.log("ERROR", f"Job failed: {msg}")
            except Exception:  # noqa: BLE001
                pass
        finally:
            for c in (source, dest):
                try:
                    c and c.close()
                except Exception:  # noqa: BLE001
                    pass
            with self._lock:
                self._cancel.pop(job_id, None)

    # -------------------------------------------------- cancel
    def cancel(self, job_id: str) -> str:
        with session_scope() as s:
            job = s.get(TransferJob, job_id)
            if not job:
                raise NotFound("Transfer not found.")
            if job.status not in ACTIVE:
                raise Conflict(f"Transfer is already {job.status}.")
            job.cancel_requested = True
        ev = self._cancel.get(job_id)
        if ev:
            ev.set()
        else:   # queued/running but no live worker (shouldn't happen) -> mark cancelled
            with session_scope() as s:
                s.get(TransferJob, job_id).status = "cancelled"
        with session_scope() as s:
            s.add(JobLog(job_id=job_id, level="WARNING",
                         message="Cancellation requested. It takes effect between batches; a table already being finalized completes atomically."))
        return job_id


manager = JobManager()
