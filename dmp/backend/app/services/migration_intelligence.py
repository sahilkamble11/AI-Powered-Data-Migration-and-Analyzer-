from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import NotFound, ValidationFailed
from ..db.models import MigrationAssistantMessage, MigrationSession, utcnow
from ..engine.plan import TransferRequest, build_plan
from . import connections as conn_svc
from .ai_llm import AIProviderError, assistant_answer, generate_structured, provider_status


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def create_session(db: Session, req: TransferRequest) -> MigrationSession:
    conn_svc.get(db, req.source_connection_id, "source")
    conn_svc.get(db, req.destination_connection_id, "destination")
    session = MigrationSession(
        name=req.name or "Migration assessment",
        source_connection_id=req.source_connection_id,
        destination_connection_id=req.destination_connection_id,
        request=req.model_dump(by_alias=True),
    )
    db.add(session)
    db.flush()
    return session


def assess_session(db: Session, session_id: str) -> MigrationSession:
    session = db.get(MigrationSession, session_id)
    if not session:
        raise NotFound("Migration session not found.")
    req = TransferRequest.model_validate(session.request)
    src_rec = conn_svc.get(db, req.source_connection_id, "source")
    dst_rec = conn_svc.get(db, req.destination_connection_id, "destination")
    source = conn_svc.source_for(src_rec)
    dest = conn_svc.destination_for(dst_rec)

    try:
        source.connect()
        dest.connect()
        planned = build_plan(req, source, dest)
        profiling: dict[str, Any] = {}
        compatibility: dict[str, Any] = {"tables": []}
        risks: list[dict] = []
        risk_number = 1

        for p in planned:
            table_profile = {"row_count": p.source_schema.approx_rows if p.source_schema else None,
                             "columns": {}, "duplicate_primary_key_groups": None}
            if hasattr(source, "profile_table"):
                try:
                    table_profile = _json_safe(source.profile_table(
                        req.source_database, p.source_table,
                        [c.source_name for c in p.columns] if p.columns else None))
                except Exception as e:
                    risks.append({
                        "id": f"RISK-{risk_number:03d}", "category": "profiling",
                        "severity": "Medium", "table": p.source_table, "column": None,
                        "description": "Data profiling could not complete.",
                        "evidence": getattr(e, "message", None) or str(e),
                        "recommended_resolution": "Verify source permissions and rerun profiling.",
                    })
                    risk_number += 1
            profiling[p.source_table] = table_profile

            columns = []
            for c in p.columns:
                source_col = p.source_schema.column(c.source_name) if p.source_schema else None
                if source_col:
                    compatibility_status = "warning" if source_col.warning else "compatible"
                    if source_col.unsupported:
                        compatibility_status = "incompatible"
                    columns.append({
                        "column": c.source_name,
                        "source_type": source_col.source_type,
                        "databricks_type": c.canonical.kind.value if c.canonical else None,
                        "nullable": source_col.nullable,
                        "is_primary_key": source_col.is_primary_key,
                        "compatibility": compatibility_status,
                        "recommendation": source_col.note or "No transformation required.",
                    })
            compatibility["tables"].append({
                "table": p.source_table,
                "destination": p.destination,
                "exists": p.dest_exists,
                "destination_row_count": p.dest_rows,
                "missing_destination_columns": [
                    e for e in p.errors if "missing column" in e.lower()
                ],
                "columns": columns,
            })

            for warning in p.warnings:
                severity = "Medium"
                if "nullable" in warning.lower() or "merge" in warning.lower():
                    severity = "High"
                risks.append({
                    "id": f"RISK-{risk_number:03d}", "category": "migration_configuration",
                    "severity": severity, "table": p.source_table, "column": None,
                    "description": warning,
                    "evidence": "Deterministic transfer plan warning.",
                    "recommended_resolution": "Review the warning and adjust the transfer configuration.",
                })
                risk_number += 1
            for error in p.errors:
                risks.append({
                    "id": f"RISK-{risk_number:03d}", "category": "compatibility",
                    "severity": "Critical", "table": p.source_table, "column": None,
                    "description": error,
                    "evidence": "Deterministic destination/schema validation.",
                    "recommended_resolution": "Resolve the destination or column mismatch before transfer.",
                })
                risk_number += 1

            profile = table_profile.get("columns", {})
            for name, stats in profile.items():
                if stats.get("null_percent", 0) and p.source_schema:
                    source_col = p.source_schema.column(name)
                    if not source_col.nullable:
                        risks.append({
                            "id": f"RISK-{risk_number:03d}", "category": "data_profile",
                            "severity": "Medium", "table": p.source_table, "column": name,
                            "description": f"{stats['null_percent']}% of values are NULL.",
                            "evidence": f"{stats['null_count']} of {stats['row_count']} rows are NULL.",
                            "recommended_resolution": "Define a default or fix source NULL values if the destination is non-nullable.",
                        })
                        risk_number += 1

        prepared_plan = {
            "source": {"connection_id": req.source_connection_id, "database": req.source_database},
            "destination": {
                "connection_id": req.destination_connection_id,
                "catalog": req.destination.catalog,
                "schema": req.destination.schema_name,
            },
            "tables": [p.to_dict() for p in planned],
            "execution_order": [
                p.source_table for p in sorted(
                    planned,
                    key=lambda x: (
                        bool([r for r in risks if r["table"] == x.source_table and r["severity"] == "Critical"]),
                        -(x.source_schema.approx_rows or 0) if x.source_schema else 0,
                    ),
                )
            ],
            "estimated_complexity": "High" if len(risks) >= 5 or sum(
                p.source_schema.approx_rows or 0 for p in planned if p.source_schema) > 5_000_000
                else "Medium" if risks else "Low",
            "manual_actions": sorted({r["recommended_resolution"] for r in risks}),
        }

        session.analysis = _json_safe(compatibility)
        session.profiling = _json_safe(profiling)
        session.risks = _json_safe(risks)
        session.plan = _json_safe(prepared_plan)
        session.status = "assessed"

        ai_context = {
            "deterministic_schema_compatibility": session.analysis,
            "data_profiling": {
                table: {
                    "row_count": profile.get("row_count"),
                    "duplicate_primary_key_groups": profile.get("duplicate_primary_key_groups"),
                    "columns": {
                        name: stats
                        for name, stats in profile.get("columns", {}).items()
                        if stats.get("null_count", 0) or stats.get("distinct_count") is not None
                    },
                }
                for table, profile in session.profiling.items()
            },
            "migration_risks": session.risks[:100],
            "migration_plan": {
                "tables": session.plan.get("tables", [])[:50],
                "execution_order": session.plan.get("execution_order", []),
                "estimated_complexity": session.plan.get("estimated_complexity"),
                "manual_actions": session.plan.get("manual_actions", [])[:50],
            },
            "provider": provider_status(),
        }
        prompt = (
            "Generate an evidence-based migration recommendation from this structured JSON. "
            "Return only JSON. Unknown data must remain unknown.\n"
            + __import__("json").dumps(ai_context, default=str)
        )
        try:
            rec = generate_structured(prompt)
            recommendation_data = rec.model_dump()
            recommendation_data["source"] = "ollama"
            recommendation_data["model"] = ai_context["provider"].get("model")
            recommendation_data["provider_status"] = ai_context["provider"]
            recommendation_data["item_decisions"] = {}
            session.recommendations = recommendation_data
        except AIProviderError as e:
            session.recommendations = {
                "summary": str(e),
                "explanations": [],
                "recommended_actions": [],
                "migration_strategy": "Use deterministic assessment and execute only after user approval.",
                "table_priority": prepared_plan["execution_order"],
                "human_attention": prepared_plan["manual_actions"],
                "items": [
                    {
                        "title": risk["description"],
                        "explanation": "Deterministic migration finding. AI-generated explanation is unavailable.",
                        "evidence": risk["evidence"],
                        "solution": risk["recommended_resolution"],
                        "priority": risk["severity"],
                        "table": risk["table"],
                        "column": risk["column"] or "unknown",
                        "action": "review",
                    }
                    for risk in risks[:25]
                ],
                "source": "deterministic",
                "provider_status": ai_context["provider"],
                "error": str(e),
                "item_decisions": {},
            }
        return session
    finally:
        source.close()
        dest.close()


def approve_session(db: Session, session_id: str) -> MigrationSession:
    session = db.get(MigrationSession, session_id)
    if not session:
        raise NotFound("Migration session not found.")
    if not session.analysis or not session.plan:
        raise ValidationFailed("Run migration assessment before approval.")
    if any(risk["severity"] == "Critical" for risk in (session.risks or [])):
        raise ValidationFailed("Critical migration risks must be resolved before approval.")
    session.approved = True
    session.approved_at = utcnow()
    session.status = "approved"
    return session


def session_context(session: MigrationSession) -> dict:
    return {
        "session": {"id": session.id, "name": session.name, "status": session.status,
                    "approved": session.approved},
        "request": {
            "source_connection_id": session.request.get("source_connection_id"),
            "destination_connection_id": session.request.get("destination_connection_id"),
            "source_database": session.request.get("source_database"),
            "destination": session.request.get("destination"),
            "tables": session.request.get("tables"),
        },
        "schema_compatibility": session.analysis,
        "data_profiling": session.profiling,
        "migration_risks": session.risks,
        "migration_plan": session.plan,
        "transfer_job_id": session.transfer_job_id,
        "report": session.report,
    }


def add_assistant_message(db: Session, session_id: str, question: str) -> dict:
    session = db.get(MigrationSession, session_id)
    if not session:
        raise NotFound("Migration session not found.")
    db.add(MigrationAssistantMessage(session_id=session_id, role="user", content=question))
    context = session_context(session)
    try:
        result = assistant_answer(context, question)
    except AIProviderError as e:
        result = {
            "answer": str(e),
            "explanations": [],
            "recommended_actions": [],
        }
    db.add(MigrationAssistantMessage(session_id=session_id, role="assistant", content=result["answer"]))
    return result
