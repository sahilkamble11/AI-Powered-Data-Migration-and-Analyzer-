"""Encryption of saved credentials at rest + secret redaction helpers.

A Fernet key is derived from DM_APP_SECRET with PBKDF2-HMAC-SHA256. Secrets are
stored as an encrypted JSON blob and are never returned by the API.
"""
import base64
import json
import re

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .config import get_settings
from .errors import AppError

_SALT = b"dm-platform/credential-vault/v1"
_fernet_cache: dict[str, Fernet] = {}


def _fernet() -> Fernet:
    secret = get_settings().app_secret
    if len(secret) < 16:
        raise AppError(
            "DM_APP_SECRET is not set (min 16 characters). Set it in the environment "
            "before saving credentials. Generate one with: python -c \"import secrets;print(secrets.token_urlsafe(32))\""
        )
    if secret not in _fernet_cache:
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=_SALT, iterations=390_000)
        _fernet_cache[secret] = Fernet(base64.urlsafe_b64encode(kdf.derive(secret.encode())))
    return _fernet_cache[secret]


def encrypt_secrets(secrets: dict) -> str:
    return _fernet().encrypt(json.dumps(secrets).encode()).decode()


def decrypt_secrets(blob: str) -> dict:
    try:
        return json.loads(_fernet().decrypt(blob.encode()))
    except InvalidToken:
        raise AppError("Saved credentials cannot be decrypted. DM_APP_SECRET changed since they were saved; re-create the connection.")


_PATTERNS = [
    re.compile(r"(dapi[a-f0-9]{8,})", re.I),                       # Databricks PAT
    re.compile(r"(password|passwd|pwd|token|secret|access_token)(['\"]?\s*[=:]\s*['\"]?)([^\s,'\"&;)]+)", re.I),
    re.compile(r"(://[^:/\s]+:)([^@\s]+)(@)"),                      # user:pass@host
]


def redact(text: str, extra: list[str] | None = None) -> str:
    """Best-effort scrub of credentials from arbitrary text (errors, logs)."""
    if not text:
        return text
    out = str(text)
    for s in extra or []:
        if s and len(s) >= 4:
            out = out.replace(s, "***")
    out = _PATTERNS[0].sub("***", out)
    out = _PATTERNS[1].sub(lambda m: f"{m.group(1)}{m.group(2)}***", out)
    out = _PATTERNS[2].sub(lambda m: f"{m.group(1)}***{m.group(3)}", out)
    return out
