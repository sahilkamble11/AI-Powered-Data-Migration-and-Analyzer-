"""REAL MySQL -> REAL Databricks end-to-end. Skipped unless DM_TEST_DATABRICKS_* and DM_TEST_MYSQL_* are set.

It creates tables prefixed `dm_it_` in DM_TEST_DATABRICKS_CATALOG.DM_TEST_DATABRICKS_SCHEMA and drops them afterwards.
Optional: DM_TEST_DATABRICKS_VOLUME=<catalog>.<schema>.<volume> to exercise the Parquet/Volume strategy.
"""
import os
import uuid

import pytest

from app.connectors.destinations.databricks import DatabricksConnector
from app.engine.plan import TableSpec, TransferOptions, TransferRequest, build_plan
from app.engine.transfer import TransferEngine
from tests.fakes import MemorySink

pytestmark = pytest.mark.databricks_live


@pytest.fixture(params=["insert", "volume"])
def dbx(request):
    vol = os.getenv("DM_TEST_DATABRICKS_VOLUME")
    if request.param == "volume" and not vol:
        pytest.skip("DM_TEST_DATABRICKS_VOLUME not set")
    d = DatabricksConnector({"workspace_url": os.environ["DM_TEST_DATABRICKS_URL"], "http_path": os.environ["DM_TEST_DATABRICKS_HTTP_PATH"],
                             "staging_volume": vol if request.param == "volume" else None},
                            {"access_token": os.environ["DM_TEST_DATABRICKS_TOKEN"]})
    yield d
    d.close()


def test_connection_and_discovery(dbx):
    assert dbx.test_connection().ok
    cat, sch = os.environ["DM_TEST_DATABRICKS_CATALOG"], os.environ["DM_TEST_DATABRICKS_SCHEMA"]
    assert cat in dbx.list_catalogs() and sch in dbx.list_schemas(cat)


def test_all_modes_end_to_end(mysql, dbx):
    cat, sch = os.environ["DM_TEST_DATABRICKS_CATALOG"], os.environ["DM_TEST_DATABRICKS_SCHEMA"]
    suffix = uuid.uuid4().hex[:6]
    name = f"dm_it_customers_{suffix}"
    try:
        def run(mode, **kw):
            req = TransferRequest(source_connection_id="s", destination_connection_id="d", source_database="shop",
                                  destination={"catalog": cat, "schema": sch},
                                  tables=[TableSpec(source_table="customers", dest_table=name, mode=mode, **kw)],
                                  options=TransferOptions(batch_size=1000))
            plan = build_plan(req, mysql, dbx)
            assert not plan[0].errors, plan[0].errors
            return TransferEngine(mysql, dbx, MemorySink(), uuid.uuid4().hex, req.options).run(plan)

        r = run("full_load"); assert r.status == "succeeded", r.tables[0].error
        assert dbx.count_rows(cat, sch, name) == 2500
        r = run("append"); assert r.status == "succeeded" and dbx.count_rows(cat, sch, name) == 5000
        r = run("overwrite"); assert r.status == "succeeded" and dbx.count_rows(cat, sch, name) == 2500
        r = run("merge"); assert r.status == "succeeded" and dbx.count_rows(cat, sch, name) == 2500   # idempotent upsert
        cols = {c["name"]: c["type"] for c in dbx.get_table_columns(cat, sch, name)}
        assert cols["balance"].upper().startswith("DECIMAL") and cols["created_at"].upper() == "TIMESTAMP_NTZ"
    finally:
        dbx.drop_table(cat, sch, name)


def test_types_zoo_roundtrip(mysql, dbx):
    cat, sch = os.environ["DM_TEST_DATABRICKS_CATALOG"], os.environ["DM_TEST_DATABRICKS_SCHEMA"]
    name = f"dm_it_zoo_{uuid.uuid4().hex[:6]}"
    try:
        req = TransferRequest(source_connection_id="s", destination_connection_id="d", source_database="shop",
                              destination={"catalog": cat, "schema": sch},
                              tables=[TableSpec(source_table="types_zoo", dest_table=name, mode="full_load")],
                              options=TransferOptions(batch_size=10))
        plan = build_plan(req, mysql, dbx)
        assert not plan[0].errors, plan[0].errors
        r = TransferEngine(mysql, dbx, MemorySink(), uuid.uuid4().hex, req.options).run(plan)
        assert r.status in ("succeeded", "completed_with_warnings"), r.tables[0].error
        rows = dbx._execute(f"SELECT big, txt, st, tm FROM `{cat}`.`{sch}`.`{name}` WHERE id = 18446744073709551615", fetch=True)
        assert rows[0][0] == "12345678901234567890123456789012345.12345" and rows[0][1] == "héllo ✓"
    finally:
        dbx.drop_table(cat, sch, name)
