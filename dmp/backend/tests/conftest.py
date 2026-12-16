import os

os.environ.setdefault("DM_APP_SECRET", "unit-test-secret-which-is-long-enough")
os.environ.setdefault("DM_RETRY_BACKOFF_SECONDS", "0")

import pytest  # noqa: E402

from app.db.session import init_db  # noqa: E402


@pytest.fixture()
def db(tmp_path):
    init_db(f"sqlite:///{tmp_path}/test.db")
    yield
