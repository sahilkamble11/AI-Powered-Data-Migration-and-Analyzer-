from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from ..core.config import get_settings


class AIRecommendation(BaseModel):
    summary: str = ""
    explanations: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    migration_strategy: str = ""
    table_priority: list[str] = Field(default_factory=list)
    human_attention: list[str] = Field(default_factory=list)
    items: list[dict] = Field(default_factory=list)


class AIProviderError(RuntimeError):
    pass


def _ollama_status(s) -> tuple[bool, str]:
    try:
        url = s.ai_base_url.rstrip("/") + "/api/tags"
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=min(s.ai_timeout, 10)) as res:
            payload = json.loads(res.read().decode("utf-8"))
        names = {
            str(model.get("name", "")).strip()
            for model in payload.get("models", [])
            if isinstance(model, dict)
        }
        if s.ai_model not in names:
            return False, (
                f"Ollama is running, but model '{s.ai_model}' is not installed. "
                "Deterministic assessment remains available."
            )
        return True, f"Ollama is available with model '{s.ai_model}'."
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        return False, f"Ollama is unavailable at {s.ai_base_url}: {e}. Deterministic assessment remains available."


def provider_status() -> dict:
    s = get_settings()
    if s.ai_provider.lower() != "ollama":
        return {
            "provider": s.ai_provider,
            "model": s.ai_model,
            "configured": False,
            "message": "Unsupported provider. Configure DM_AI_PROVIDER=ollama.",
        }
    configured, message = _ollama_status(s)
    return {
        "provider": "ollama",
        "model": s.ai_model,
        "configured": configured,
        "message": message,
    }


def generate_structured(prompt: str) -> AIRecommendation:
    s = get_settings()
    if s.ai_provider.lower() != "ollama":
        raise AIProviderError("AI provider must be Ollama. Configure DM_AI_PROVIDER=ollama.")
    configured, message = _ollama_status(s)
    if not configured:
        raise AIProviderError(message)

    url = s.ai_base_url.rstrip("/") + "/api/chat"
    body = {
        "model": s.ai_model,
        "stream": False,
        "format": "json",
        "options": {
            "temperature": s.ai_temperature,
            "num_predict": s.ai_max_tokens,
            "num_gpu": 0,
            "num_ctx": 32768,
            "num_batch": 64,
        },
        "messages": [
            {"role": "system", "content": (
                "You are a migration analysis assistant. Use only the supplied structured evidence. "
                "Never invent schema, row counts, compatibility, validation, or success results. "
                "If a fact is unavailable, say unknown. Return valid JSON with keys summary, "
                "explanations, recommended_actions, migration_strategy, table_priority, human_attention, "
                "items. Each item must contain title, explanation, evidence, solution, priority "
                "(Critical/High/Medium/Low), table (or unknown), column (or unknown), and action "
                "(review/change_mode/transform/validate/remediate)."
            )},
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=s.ai_timeout) as res:
            payload = json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise AIProviderError(f"LLM provider returned HTTP {e.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise AIProviderError(f"LLM provider request failed: {e}") from None

    try:
        content = payload["message"]["content"]
        content = content.strip()
        if content.startswith("```"):
            content = content.strip("`")
            if content.lower().startswith("json"):
                content = content[4:].lstrip()
        parsed = json.loads(content)
        rec = AIRecommendation.model_validate(parsed)
        normalized_items = []
        for item in rec.items:
            if not isinstance(item, dict):
                continue
            priority = str(item.get("priority", "Medium")).title()
            if priority not in {"Critical", "High", "Medium", "Low"}:
                priority = "Medium"
            title = str(item.get("title", "")).strip()
            solution = str(item.get("solution", "")).strip()
            if not title or not solution:
                continue
            normalized_items.append({
                "title": title,
                "explanation": str(item.get("explanation", "No explanation provided.")),
                "evidence": str(item.get("evidence", "Unknown")),
                "solution": solution,
                "priority": priority,
                "table": str(item.get("table", "unknown")),
                "column": str(item.get("column", "unknown")),
                "action": str(item.get("action", "review")),
            })
        rec.items = normalized_items
        return rec
    except (KeyError, json.JSONDecodeError, ValidationError) as e:
        raise AIProviderError("LLM provider returned malformed or invalid JSON.") from e


def assistant_answer(context: dict[str, Any], question: str) -> dict:
    if not str(question).strip():
        raise AIProviderError("Question is required.")
    prompt = (
        "Answer the migration question using this JSON context only. "
        "Do not include credentials or secrets. If context is unknown, say unknown.\n"
        f"QUESTION:\n{question}\n\nCONTEXT:\n{json.dumps(context, default=str)}"
    )
    rec = generate_structured(prompt)
    return {
        "answer": rec.summary or "No answer was returned.",
        "explanations": rec.explanations,
        "recommended_actions": rec.recommended_actions,
    }
