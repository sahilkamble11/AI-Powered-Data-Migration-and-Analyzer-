from app.services.ai_llm import AIRecommendation, AIProviderError, provider_status
from app.services.migration_intelligence import approve_session


def test_ai_recommendation_schema_accepts_only_structured_fields():
    rec = AIRecommendation.model_validate({
        "summary": "Review the decimal mapping.",
        "explanations": ["Source precision is wider."],
        "recommended_actions": ["Use DECIMAL(38,5)."],
        "migration_strategy": "Staged migration.",
        "table_priority": ["customers"],
        "human_attention": ["Confirm timezone semantics."],
    })
    assert rec.summary.startswith("Review")
    assert rec.table_priority == ["customers"]


def test_ai_provider_status_is_non_secret():
    status = provider_status()
    assert "provider" in status
    assert "model" in status
    assert "api_key" not in status
    assert "access_token" not in status


def test_approval_requires_assessment(db):
    from app.db.session import session_scope
    from app.db.models import MigrationSession
    with session_scope() as session:
        ms = MigrationSession(
            name="test",
            source_connection_id="source",
            destination_connection_id="destination",
        )
        session.add(ms)
        session.flush()
        try:
            approve_session(session, ms.id)
            assert False, "approval must fail before assessment"
        except Exception as exc:
            assert "assessment" in str(exc).lower()


def test_structured_recommendation_items_are_supported():
    rec = AIRecommendation.model_validate({
        "summary": "One table needs attention.",
        "items": [{
            "title": "NULL values in a required column",
            "explanation": "Profiling found NULL values.",
            "evidence": "25 of 100 rows are NULL.",
            "solution": "Remediate source values or provide a default.",
            "priority": "High",
            "table": "customers",
            "column": "email",
            "action": "remediate",
        }],
    })
    assert rec.items[0]["table"] == "customers"
    assert rec.items[0]["priority"] == "High"
