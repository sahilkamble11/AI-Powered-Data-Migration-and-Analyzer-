"""Saved connections: validation, encrypted persistence, connector construction."""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..connectors.base import DestinationConnector, SourceConnector, TestResult, get_source_registration
from ..connectors.destinations.databricks import DatabricksConnector, normalize_host, validate_http_path, validate_volume
from ..core.errors import Conflict, NotFound, ValidationFailed
from ..core.security import decrypt_secrets, encrypt_secrets
from ..db.models import ConnectionRecord, utcnow

log = logging.getLogger("connections")
_HOST = re.compile(r"^[A-Za-z0-9._\-:\[\]]{1,253}$")


def validate_mysql(config: dict, password: Optional[str]) -> tuple[dict, dict]:
    host = (config.get("host") or "").strip()
    if not _HOST.match(host):
        raise ValidationFailed("Host is required and may only contain letters, digits, '.', '-', ':'.")
    port = int(config.get("port") or 3306)
    if not 1 <= port <= 65535:
        raise ValidationFailed("Port must be between 1 and 65535.")
    if not (config.get("username") or "").strip():
        raise ValidationFailed("Username is required.")
    if password is None or password == "":
        raise ValidationFailed("Password is required.")
    ssl_mode = (config.get("ssl_mode") or "disabled").lower()
    if ssl_mode not in ("disabled", "required", "verify_ca", "verify_identity"):
        raise ValidationFailed("Invalid SSL mode.")
    if ssl_mode in ("verify_ca", "verify_identity") and not config.get("ssl_ca_pem"):
        raise ValidationFailed("A CA certificate (PEM) is required for verify_ca / verify_identity.")
    clean = {"host": host, "port": port, "username": config["username"].strip(),
             "database": (config.get("database") or "").strip() or None, "ssl_mode": ssl_mode,
             "ssl_ca_pem": config.get("ssl_ca_pem") or None}
    return clean, {"password": password}


def validate_databricks(config: dict, token: Optional[str]) -> tuple[dict, dict]:
    host = normalize_host(config.get("workspace_url", ""))
    path = validate_http_path(config.get("http_path", ""))
    vol = (config.get("staging_volume") or "").strip() or None
    validate_volume(vol)
    if not token:
        raise ValidationFailed("Personal access token is required.")
    return {"workspace_url": f"https://{host}", "http_path": path, "staging_volume": vol}, {"access_token": token}


def build_source(rec_type: str, config: dict, secrets: dict) -> SourceConnector:
    return get_source_registration(rec_type).factory(config, secrets)


def build_destination(config: dict, secrets: dict) -> DestinationConnector:
    return DatabricksConnector(config, secrets)


def public(rec: ConnectionRecord) -> dict:
    """API representation. Secrets are never included (the CA cert is public data but also omitted)."""
    cfg = {k: v for k, v in (rec.config or {}).items() if k != "ssl_ca_pem"}
    cfg["has_ssl_ca"] = bool((rec.config or {}).get("ssl_ca_pem"))
    return {"id": rec.id, "role": rec.role, "type": rec.type, "name": rec.name, "config": cfg,
            "has_secret": bool(rec.secrets_enc),
            "created_at": rec.created_at.isoformat() + "Z", "updated_at": rec.updated_at.isoformat() + "Z",
            "last_test_ok": rec.last_test_ok,
            "last_test_at": rec.last_test_at.isoformat() + "Z" if rec.last_test_at else None,
            "last_test_message": rec.last_test_message}


def create(s: Session, role: str, type_: str, name: str, config: dict, secrets: dict) -> ConnectionRecord:
    name = (name or "").strip()
    if not 1 <= len(name) <= 120:
        raise ValidationFailed("Connection name is required (max 120 characters).")
    rec = ConnectionRecord(role=role, type=type_, name=name, config=config, secrets_enc=encrypt_secrets(secrets))
    s.add(rec)
    try:
        s.flush()
    except IntegrityError:
        s.rollback()
        raise Conflict(f"A {role} connection named '{name}' already exists.") from None
    log.info("connection saved", extra={"connection_id": rec.id, "role": role, "type": type_})
    return rec


def get(s: Session, conn_id: str, role: Optional[str] = None) -> ConnectionRecord:
    rec = s.get(ConnectionRecord, conn_id)
    if not rec or (role and rec.role != role):
        raise NotFound("Connection not found.")
    return rec


def list_all(s: Session, role: Optional[str] = None) -> list[ConnectionRecord]:
    q = select(ConnectionRecord).order_by(ConnectionRecord.created_at.desc())
    if role:
        q = q.where(ConnectionRecord.role == role)
    return list(s.scalars(q))


def source_for(rec: ConnectionRecord) -> SourceConnector:
    return build_source(rec.type, rec.config, decrypt_secrets(rec.secrets_enc))


def destination_for(rec: ConnectionRecord) -> DestinationConnector:
    return build_destination(rec.config, decrypt_secrets(rec.secrets_enc))


def record_test(s: Session, rec: ConnectionRecord, res: TestResult) -> None:
    rec.last_test_ok, rec.last_test_at, rec.last_test_message = res.ok, utcnow(), res.message[:1000]
