from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..connectors.base import list_source_types
from ..core.errors import NotFound, ValidationFailed
from ..db.models import ConnectionRecord, JobLog, TableRun, TransferJob
from ..db.models import MigrationAssistantMessage, MigrationSession
from ..db.session import get_session
from ..engine.plan import TransferRequest
from ..services import connections as svc
from ..services.jobs import ACTIVE, manager
from . import serializers as ser
from ..services import migration_intelligence as ai_svc

log = logging.getLogger("api")
router = APIRouter(prefix="/api")


# ---------------------------------------------------------------- models
class MySQLConfig(BaseModel):
    host: str = Field(max_length=253)
    port: int = Field(default=3306, ge=1, le=65535)
    username: str = Field(max_length=128)
    password: str = Field(max_length=512)
    database: Optional[str] = Field(default=None, max_length=255)
    ssl_mode: str = "disabled"
    ssl_ca_pem: Optional[str] = Field(default=None, max_length=20000)


class MySQLCreate(MySQLConfig):
    name: str = Field(min_length=1, max_length=120)


class DatabricksConfig(BaseModel):
    workspace_url: str = Field(max_length=300)
    http_path: str = Field(max_length=300)
    access_token: str = Field(max_length=2000)
    staging_volume: Optional[str] = Field(default=None, max_length=300)


class DatabricksCreate(DatabricksConfig):
    name: str = Field(min_length=1, max_length=120)


def _my(body: MySQLConfig):
    return svc.validate_mysql(body.model_dump(exclude={"password"}), body.password)


def _db(body: DatabricksConfig):
    return svc.validate_databricks(body.model_dump(exclude={"access_token"}), body.access_token)


def _result(res) -> dict:
    return {"ok": res.ok, "message": res.message, "server_version": res.server_version, "details": res.details}


# ---------------------------------------------------------------- meta
@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/connectors")
def connectors():
    return {"sources": [{"type": r.type_name, "label": r.label, "default_port": r.default_port,
                         "fields": r.config_fields} for r in list_source_types()],
            "destinations": [{"type": "databricks", "label": "Databricks"}]}


# ---------------------------------------------------------------- connections
@router.post("/connections/mysql/test")
def test_mysql_adhoc(body: MySQLConfig):
    cfg, sec = _my(body)
    c = svc.build_source("mysql", cfg, sec)
    try:
        return _result(c.test_connection())
    finally:
        c.close()


@router.post("/connections/mysql", status_code=201)
def create_mysql(body: MySQLCreate, s: Session = Depends(get_session)):
    cfg, sec = _my(body)
    rec = svc.create(s, "source", "mysql", body.name, cfg, sec)
    return svc.public(rec)


@router.post("/databricks/test")
def test_databricks_adhoc(body: DatabricksConfig):
    cfg, sec = _db(body)
    c = svc.build_destination(cfg, sec)
    try:
        return _result(c.test_connection())
    finally:
        c.close()


@router.post("/connections/databricks", status_code=201)
def create_databricks(body: DatabricksCreate, s: Session = Depends(get_session)):
    cfg, sec = _db(body)
    rec = svc.create(s, "destination", "databricks", body.name, cfg, sec)
    return svc.public(rec)


@router.get("/connections")
def list_connections(role: Optional[str] = Query(default=None, pattern="^(source|destination)$"),
                     s: Session = Depends(get_session)):
    return [svc.public(r) for r in svc.list_all(s, role)]


@router.get("/connections/{conn_id}")
def get_connection(conn_id: str, s: Session = Depends(get_session)):
    return svc.public(svc.get(s, conn_id))


@router.post("/connections/{conn_id}/test")
def test_saved(conn_id: str, s: Session = Depends(get_session)):
    rec = svc.get(s, conn_id)
    c = svc.source_for(rec) if rec.role == "source" else svc.destination_for(rec)
    try:
        res = c.test_connection()
    finally:
        c.close()
    svc.record_test(s, rec, res)
    return _result(res)


@router.delete("/connections/{conn_id}", status_code=204)
def delete_connection(conn_id: str, s: Session = Depends(get_session)):
    rec = svc.get(s, conn_id)
    active = s.scalar(select(func.count()).select_from(TransferJob).where(
        TransferJob.status.in_(ACTIVE),
        (TransferJob.source_connection_id == conn_id) | (TransferJob.destination_connection_id == conn_id)))
    if active:
        raise ValidationFailed("This connection is used by a running transfer.")
    s.delete(rec)


# ---------------------------------------------------------------- source discovery
def _source(conn_id: str, s: Session):
    rec = svc.get(s, conn_id, "source")
    return svc.source_for(rec)


@router.get("/mysql/databases")
@router.get("/sources/databases")
def databases(connection_id: str, s: Session = Depends(get_session)):
    with _source(connection_id, s) as c:
        return {"databases": c.list_databases()}


@router.get("/mysql/tables")
@router.get("/sources/tables")
def tables(connection_id: str, database: str, s: Session = Depends(get_session)):
    with _source(connection_id, s) as c:
        return {"tables": [ser.table_info(t) for t in c.list_tables(database)]}


@router.get("/mysql/tables/{table}/schema")
@router.get("/sources/tables/{table}/schema")
def table_schema(table: str, connection_id: str, database: str, s: Session = Depends(get_session)):
    with _source(connection_id, s) as c:
        return ser.table_schema(c.get_table_schema(database, table))


@router.get("/mysql/tables/{table}/metadata")
@router.get("/sources/tables/{table}/metadata")
def table_metadata(table: str, connection_id: str, database: str, s: Session = Depends(get_session)):
    with _source(connection_id, s) as c:
        info = c.get_table_metadata(database, table)
        ts = c.get_table_schema(database, table)
        return {**ser.table_info(info), "column_count": len(ts.columns), "primary_key": ts.primary_key,
                "unique_keys": ts.unique_keys}


# ---------------------------------------------------------------- databricks discovery
def _dest(conn_id: str, s: Session):
    return svc.destination_for(svc.get(s, conn_id, "destination"))


@router.get("/databricks/catalogs")
def catalogs(connection_id: str, s: Session = Depends(get_session)):
    d = _dest(connection_id, s)
    try:
        return {"catalogs": d.list_catalogs()}
    finally:
        d.close()


@router.get("/databricks/schemas")
def schemas(connection_id: str, catalog: str, s: Session = Depends(get_session)):
    d = _dest(connection_id, s)
    try:
        return {"schemas": d.list_schemas(catalog)}
    finally:
        d.close()


@router.get("/databricks/tables")
def dtables(connection_id: str, catalog: str, schema: str, s: Session = Depends(get_session)):
    d = _dest(connection_id, s)
    try:
        return {"tables": d.list_tables(catalog, schema)}
    finally:
        d.close()


@router.get("/databricks/tables/{table}/columns")
def dcolumns(table: str, connection_id: str, catalog: str, schema: str, s: Session = Depends(get_session)):
    d = _dest(connection_id, s)
    try:
        return {"columns": d.get_table_columns(catalog, schema, table)}
    finally:
        d.close()


# ---------------------------------------------------------------- transfers
@router.post("/transfers/validate")
def validate_transfer(req: TransferRequest):
    plan = manager.validate(req)
    return {"valid": all(not p.errors for p in plan), "tables": [p.to_dict() for p in plan]}


@router.post("/transfers", status_code=202)
def start_transfer(req: TransferRequest, s: Session = Depends(get_session)):
    if req.migration_session_id:
        ms = s.get(MigrationSession, req.migration_session_id)
        if not ms:
            raise NotFound("Migration session not found.")
        if not ms.approved:
            raise ValidationFailed("The migration plan must be approved before transfer execution.")
    job_id = manager.start(req)
    if req.migration_session_id:
        ms = s.get(MigrationSession, req.migration_session_id)
        ms.transfer_job_id = job_id
        ms.status = "executing"
    return ser.job(_job(s, job_id), with_tables=True)


@router.get("/transfers")
def list_transfers(status: Optional[str] = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                   s: Session = Depends(get_session)):
    q = select(TransferJob).order_by(TransferJob.created_at.desc())
    cnt = select(func.count()).select_from(TransferJob)
    if status:
        q, cnt = q.where(TransferJob.status == status), cnt.where(TransferJob.status == status)
    jobs = s.scalars(q.limit(limit).offset(offset)).all()
    return {"total": s.scalar(cnt), "items": [ser.job(j) for j in jobs]}


def _job(s: Session, job_id: str) -> TransferJob:
    j = s.get(TransferJob, job_id)
    if not j:
        raise NotFound("Transfer not found.")
    return j


@router.get("/transfers/{job_id}")
def get_transfer(job_id: str, s: Session = Depends(get_session)):
    return ser.job(_job(s, job_id), with_tables=True)


@router.post("/transfers/{job_id}/cancel")
def cancel_transfer(job_id: str, s: Session = Depends(get_session)):
    manager.cancel(job_id)
    s.expire_all()
    return ser.job(_job(s, job_id), with_tables=True)


@router.get("/transfers/{job_id}/logs")
def transfer_logs(job_id: str, after_id: int = 0, limit: int = Query(500, ge=1, le=2000),
                  level: Optional[str] = None, s: Session = Depends(get_session)):
    _job(s, job_id)
    q = select(JobLog).where(JobLog.job_id == job_id, JobLog.id > after_id).order_by(JobLog.id).limit(limit)
    if level:
        q = q.where(JobLog.level == level.upper())
    return {"items": [ser.log_entry(l) for l in s.scalars(q)]}


# ---------------------------------------------------------------- dashboard
@router.get("/dashboard")
def dashboard(s: Session = Depends(get_session)):
    def n(*where):
        return s.scalar(select(func.count()).select_from(TransferJob).where(*where)) or 0
    conns = s.scalars(select(ConnectionRecord)).all()
    recent = s.scalars(select(TransferJob).order_by(TransferJob.created_at.desc()).limit(8)).all()
    return {
        "connections_total": len(conns),
        "source_connections": sum(1 for c in conns if c.role == "source"),
        "destination_connections": sum(1 for c in conns if c.role == "destination"),
        "transfers_total": n(),
        "successful": n(TransferJob.status.in_(("succeeded", "completed_with_warnings"))),
        "failed": n(TransferJob.status.in_(("failed", "partial_failure"))),
        "running": n(TransferJob.status.in_(ACTIVE)),
        "rows_written_total": s.scalar(select(func.coalesce(func.sum(TransferJob.rows_written), 0))) or 0,
        "recent": [ser.job(j) for j in recent],
    }


# ---------------------------------------------------------------- migration intelligence
class MigrationSessionCreate(BaseModel):
    request: TransferRequest


class MigrationAssistantRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class RecommendationDecisionRequest(BaseModel):
    item_index: int = Field(ge=0)
    decision: str = Field(pattern="^(accepted|rejected|modified)$")
    note: Optional[str] = Field(default=None, max_length=2000)


def _migration_session(ms: MigrationSession) -> dict:
    return {
        "id": ms.id,
        "name": ms.name,
        "status": ms.status,
        "source_connection_id": ms.source_connection_id,
        "destination_connection_id": ms.destination_connection_id,
        "request": ms.request,
        "analysis": ms.analysis,
        "profiling": ms.profiling,
        "risks": ms.risks,
        "recommendations": ms.recommendations,
        "plan": ms.plan,
        "approved": ms.approved,
        "approved_at": ms.approved_at.isoformat() + "Z" if ms.approved_at else None,
        "transfer_job_id": ms.transfer_job_id,
        "report": ms.report,
        "created_at": ms.created_at.isoformat() + "Z",
        "updated_at": ms.updated_at.isoformat() + "Z",
    }


@router.post("/migration/sessions", status_code=201)
def create_migration_session(body: MigrationSessionCreate, s: Session = Depends(get_session)):
    ms = ai_svc.create_session(s, body.request)
    s.commit()
    s.refresh(ms)
    return _migration_session(ms)


@router.post("/migration/sessions/{session_id}/assess")
def assess_migration_session(session_id: str, s: Session = Depends(get_session)):
    ms = ai_svc.assess_session(s, session_id)
    s.commit()
    s.refresh(ms)
    return _migration_session(ms)


@router.get("/migration/sessions/{session_id}")
def get_migration_session(session_id: str, s: Session = Depends(get_session)):
    ms = s.get(MigrationSession, session_id)
    if not ms:
        raise NotFound("Migration session not found.")
    return _migration_session(ms)


@router.post("/migration/sessions/{session_id}/approve")
def approve_migration_session(session_id: str, s: Session = Depends(get_session)):
    ms = ai_svc.approve_session(s, session_id)
    s.commit()
    s.refresh(ms)
    return _migration_session(ms)


@router.post("/migration/sessions/{session_id}/recommendations/decision")
def decide_migration_recommendation(session_id: str, body: RecommendationDecisionRequest,
                                    s: Session = Depends(get_session)):
    ms = s.get(MigrationSession, session_id)
    if not ms:
        raise NotFound("Migration session not found.")
    recommendations = dict(ms.recommendations or {})
    items = recommendations.get("items", [])
    if body.item_index >= len(items):
        raise ValidationFailed("Recommendation item index does not exist.")
    decisions = dict(recommendations.get("item_decisions", {}))
    decisions[str(body.item_index)] = {
        "decision": body.decision,
        "note": body.note,
        "at": __import__("datetime").datetime.utcnow().isoformat() + "Z",
    }
    recommendations["item_decisions"] = decisions
    ms.recommendations = recommendations
    s.commit()
    s.refresh(ms)
    return _migration_session(ms)


@router.post("/migration/sessions/{session_id}/assistant")
def migration_assistant(session_id: str, body: MigrationAssistantRequest,
                        s: Session = Depends(get_session)):
    result = ai_svc.add_assistant_message(s, session_id, body.question)
    s.commit()
    return result


@router.get("/migration/sessions/{session_id}/assistant/history")
def migration_assistant_history(session_id: str, s: Session = Depends(get_session)):
    ms = s.get(MigrationSession, session_id)
    if not ms:
        raise NotFound("Migration session not found.")
    rows = s.scalars(
        select(MigrationAssistantMessage)
        .where(MigrationAssistantMessage.session_id == session_id)
        .order_by(MigrationAssistantMessage.id)
    ).all()
    return {"items": [
        {"id": r.id, "role": r.role, "content": r.content,
         "created_at": r.created_at.isoformat() + "Z"}
        for r in rows
    ]}


@router.get("/migration/ai/status")
def migration_ai_status():
    from ..services.ai_llm import provider_status
    return provider_status()


@router.get("/migration/sessions/{session_id}/report")
def migration_report(session_id: str, s: Session = Depends(get_session)):
    ms = s.get(MigrationSession, session_id)
    if not ms:
        raise NotFound("Migration session not found.")
    report = dict(ms.report or {})
    if ms.transfer_job_id:
        job = s.get(TransferJob, ms.transfer_job_id)
        if job:
            report = {
                "job_id": job.id,
                "status": job.status,
                "tables_processed": len(job.tables),
                "rows_extracted": job.rows_read,
                "rows_loaded": job.rows_written,
                "rows_rejected": job.failed_rows,
                "failed_operations": [
                    {"table": t.source_table, "error": t.error}
                    for t in job.tables if t.status == "failed"
                ],
                "table_results": [ser.table_run(t) for t in job.tables],
                "resolved_risks": [],
                "unresolved_risks": [
                    r for r in (ms.risks or [])
                    if r.get("severity") in ("Critical", "High")
                ],
                "summary": f"Migration job finished with status '{job.status}'.",
            }
            ms.report = report
            s.commit()
    return report
