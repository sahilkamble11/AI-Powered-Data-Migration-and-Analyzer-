import pytest

from app.core import security
from app.core.errors import AppError
from app.core.logging import RedactFilter
import logging


def test_roundtrip_and_not_plaintext():
    blob = security.encrypt_secrets({"password": "hunter2-very-secret"})
    assert "hunter2" not in blob
    assert security.decrypt_secrets(blob) == {"password": "hunter2-very-secret"}


def test_wrong_secret_cannot_decrypt(monkeypatch):
    blob = security.encrypt_secrets({"password": "x"})
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "app_secret", "a-different-secret-of-sufficient-length")
    with pytest.raises(AppError):
        security.decrypt_secrets(blob)


def test_missing_secret_refuses_to_encrypt(monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "app_secret", "")
    with pytest.raises(AppError):
        security.encrypt_secrets({"a": "b"})


@pytest.mark.parametrize("text", [
    "tokens C failed",
    "connect mysql://root:s3cretPW@host/db failed",
    "password=hunter2 refused",
    "access_token: abcdef123456",
])
def test_redaction(text):
    out = security.redact(text)
    for leaked in ("dapi0123", "s3cretPW", "hunter2", "abcdef123456"):
        assert leaked not in out


def test_log_filter_scrubs_extra_and_message():
    rec = logging.LogRecord("x", logging.INFO, "", 0, "pwd=topsecret1", (), None)
    rec.detail = "password=topsecret2"
    RedactFilter().filter(rec)
    assert "topsecret" not in rec.msg and "topsecret" not in rec.detail
