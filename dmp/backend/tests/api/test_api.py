"""HTTP-level tests. Connectors are swapped for in-memory doubles; everything else (API, DB, job manager,
engine, encryption, validation) is the real application code."""
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import connections as svc
from tests.fakes import FakeDestination, orders_source


@pytest.fixture()
def env(db, monkeypatch):
    src, dst = orders_source(40), FakeDestination()
    monkeypatch.setattr(svc, "source_for", lambda rec: src)
    monkeypatch.setattr(svc, "destination_for", lambda rec: dst)
    client = TestClient(create_app())
    return client, src, dst


def make_conns(c):
    a = c.post("/api/connections/mysql", json={"name": "src", "host": "db.local", "port": 3306, "username": "u",
                                                "password": "SuperSecret!"})
    b = c.post("/api/connections/databricks", json={"name": "dbx", "workspace_url": "https://adb-1.azuredatabricks.net",
                                                    "http_path": "/sql/1.0/warehouses/abc", "access_token": "dapi0123456789abcdef"})
    assert a.status_code == 201 and b.status_code == 201, (a.text, b.text)
    return a.json(), b.json()


def wait(c, job_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        j = c.get(f"/api/transfers/{job_id}").json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def body(a, b, **t):
    return {"source_connection_id": a["id"], "destination_connection_id": b["id"], "source_database": "db",
            "destination": {"catalog": "main", "schema": "default"}, "tables": [{"source_table": "orders", **t}],
            "options": {"batch_size": 15}}


def test_health_and_connectors(env):
    c, *_ = env
    assert c.get("/api/health").json() == {"status": "ok"}
    assert [s["type"] for s in c.get("/api/connectors").json()["sources"]] == ["mysql"]


def test_secrets_never_returned_or_stored_in_plaintext(env, db):
    c, *_ = env
    a, b = make_conns(c)
    for resp in (a, b, c.get("/api/connections").text, c.get(f"/api/connections/{a['id']}").text):
        txt = str(resp)
        assert "SuperSecret" not in txt and "dapi0123" not in txt and "secrets_enc" not in txt
    from app.db.session import session_scope
    from app.db.models import ConnectionRecord
    from sqlalchemy import select
    with session_scope() as s:
        for r in s.scalars(select(ConnectionRecord)):
            assert "SuperSecret" not in r.secrets_enc and "dapi0123" not in r.secrets_enc and r.secrets_enc
            assert "SuperSecret" not in str(r.config)


def test_validation_errors_use_consistent_envelope(env):
    c, *_ = env
    r = c.post("/api/connections/mysql", json={"name": "x", "host": "bad host!", "username": "u", "password": "p"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    r = c.post("/api/connections/mysql", json={"name": "x"})
    assert r.status_code == 422 and "fields" in r.json()["error"]["details"]
    r = c.post("/api/connections/databricks", json={"name": "x", "workspace_url": "http://evil", "http_path": "/sql/1.0/warehouses/a", "access_token": "t"})
    assert r.status_code == 422
    assert c.get("/api/connections/nope").status_code == 404


def test_duplicate_name_conflict(env):
    c, *_ = env
    make_conns(c)
    r = c.post("/api/connections/mysql", json={"name": "src", "host": "h", "username": "u", "password": "p"})
    assert r.status_code == 409


def test_discovery_endpoints(env):
    c, *_ = env
    a, b = make_conns(c)
    assert c.get("/api/mysql/databases", params={"connection_id": a["id"]}).json() == {"databases": ["db"]}
    t = c.get("/api/mysql/tables", params={"connection_id": a["id"], "database": "db"}).json()["tables"]
    assert t[0]["name"] == "orders" and t[0]["approx_rows"] == 40
    sc = c.get("/api/mysql/tables/orders/schema", params={"connection_id": a["id"], "database": "db"}).json()
    assert sc["primary_key"] == ["id"] and sc["columns"][0]["databricks_type"] == "INT"
    assert c.get("/api/mysql/tables/nope/schema", params={"connection_id": a["id"], "database": "db"}).status_code == 404
    assert c.get("/api/databricks/catalogs", params={"connection_id": b["id"]}).json() == {"catalogs": ["main"]}
    assert c.get("/api/databricks/schemas", params={"connection_id": b["id"], "catalog": "main"}).json() == {"schemas": ["default"]}


def test_validate_endpoint_reports_blockers(env):
    c, *_ = env
    a, b = make_conns(c)
    r = c.post("/api/transfers/validate", json=body(a, b, mode="incremental")).json()
    assert r["valid"] is False and r["tables"][0]["errors"]
    r = c.post("/api/transfers/validate", json=body(a, b, mode="merge")).json()
    assert r["valid"] and r["tables"][0]["merge_keys"] == ["id"]


def test_invalid_transfer_is_rejected_with_422(env):
    c, *_ = env
    a, b = make_conns(c)
    r = c.post("/api/transfers", json=body(a, b, mode="incremental"))
    assert r.status_code == 422 and r.json()["error"]["details"]["problems"]


def test_full_flow_and_history(env):
    c, src, dst = env
    a, b = make_conns(c)
    r = c.post("/api/transfers", json=body(a, b, mode="full_load"))
    assert r.status_code == 202
    job = wait(c, r.json()["id"])
    assert job["status"] == "succeeded" and job["rows_written"] == 40 and job["progress"] == 100
    t = job["tables"][0]
    assert t["status"] == "succeeded" and t["verified"] is True and t["batches"] == 3 and t["dest_row_count_after"] == 40
    assert len(dst.tables["orders"]["rows"]) == 40
    logs = c.get(f"/api/transfers/{job['id']}/logs").json()["items"]
    assert any("Starting full_load" in l["message"] for l in logs) and any("Job finished" in l["message"] for l in logs)
    hist = c.get("/api/transfers").json()
    assert hist["total"] == 1 and hist["items"][0]["id"] == job["id"]
    dash = c.get("/api/dashboard").json()
    assert dash["successful"] == 1 and dash["failed"] == 0 and dash["running"] == 0 and dash["connections_total"] == 2
    assert dash["rows_written_total"] == 40


def test_incremental_via_api_persists_watermark_between_jobs(env):
    c, src, dst = env
    a, b = make_conns(c)
    j1 = wait(c, c.post("/api/transfers", json=body(a, b, mode="incremental", incremental_column="updated")).json()["id"])
    assert j1["tables"][0]["rows_written"] == 40 and j1["tables"][0]["watermark_after"]
    j2 = wait(c, c.post("/api/transfers", json=body(a, b, mode="incremental", incremental_column="updated")).json()["id"])
    assert j2["tables"][0]["rows_written"] == 0 and j2["status"] == "succeeded"
    assert j2["tables"][0]["watermark_before"] == j1["tables"][0]["watermark_after"]


def test_failed_job_surfaces_error_and_status(env):
    c, src, dst = env
    a, b = make_conns(c)
    dst.corrupt_staging = True
    job = wait(c, c.post("/api/transfers", json=body(a, b, mode="full_load")).json()["id"])
    assert job["status"] == "failed" and "Staging verification failed" in job["error"]
    assert c.get("/api/dashboard").json()["failed"] == 1


def test_cancel_conflict_when_finished_and_404(env):
    c, *_ = env
    a, b = make_conns(c)
    job = wait(c, c.post("/api/transfers", json=body(a, b, mode="full_load")).json()["id"])
    assert c.post(f"/api/transfers/{job['id']}/cancel").status_code == 409
    assert c.post("/api/transfers/nope/cancel").status_code == 404


def test_orphaned_jobs_marked_failed_on_restart(env):
    c, *_ = env
    a, b = make_conns(c)
    from app.db.models import TransferJob
    from app.db.session import session_scope
    from app.services.jobs import manager
    with session_scope() as s:
        s.add(TransferJob(id="orphan", status="running", source_connection_id=a["id"], destination_connection_id=b["id"]))
    assert manager.recover_orphans() == 1
    assert c.get("/api/transfers/orphan").json()["status"] == "failed"


def test_delete_connection(env):
    c, *_ = env
    a, b = make_conns(c)
    assert c.delete(f"/api/connections/{a['id']}").status_code == 204
    assert c.get(f"/api/connections/{a['id']}").status_code == 404
