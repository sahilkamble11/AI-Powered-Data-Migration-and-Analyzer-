"""Runs against a REAL MySQL/MariaDB seeded with seed_mysql.sql. Skipped unless DM_TEST_MYSQL_* is set."""
import pytest

from app.connectors.sources.mysql import MySQLConnector
from app.connectors.types import WatermarkFilter
from app.core.errors import ConversionError, NotFound
from app.engine.plan import TableSpec, TransferOptions, TransferRequest, build_plan
from app.engine.transfer import TransferEngine
from tests.fakes import FakeDestination, MemorySink
import os

pytestmark = pytest.mark.mysql_live


def test_connection_ok_and_failures(mysql):
    r = mysql.test_connection()
    assert r.ok and r.server_version
    bad = MySQLConnector({"host": mysql.host, "port": mysql.port, "username": mysql.username}, {"password": "definitely-wrong"})
    assert not bad.test_connection().ok and "password" in bad.test_connection().message.lower()
    dead = MySQLConnector({"host": "127.0.0.1", "port": 1, "username": "x"}, {"password": "x"})
    assert not dead.test_connection().ok


def test_discovery(mysql):
    assert "shop" in mysql.list_databases() and "information_schema" not in mysql.list_databases()
    tables = {t.name: t for t in mysql.list_tables("shop")}
    assert {"customers", "types_zoo", "events"} <= set(tables) and tables["customers"].approx_rows
    with pytest.raises(NotFound):
        mysql.list_tables("no_such_db")
    with pytest.raises(NotFound):
        mysql.get_table_schema("shop", "no_such_table")


def test_schema_and_keys(mysql):
    ts = mysql.get_table_schema("shop", "customers")
    assert ts.primary_key == ["id"] and ["email"] in ts.unique_keys
    by = {c.name: c for c in ts.columns}
    assert by["id"].is_primary_key and by["active"].canonical.kind.value == "BOOLEAN"
    assert by["balance"].canonical.precision == 12 and by["balance"].canonical.scale == 2


def test_identifier_injection_is_not_possible(mysql):
    with pytest.raises(NotFound):
        mysql.count_rows("shop", "customers`; DROP TABLE customers; --")
    assert mysql.count_rows("shop", "customers") == 2500


def test_streaming_batches_and_exact_count(mysql):
    cols = ["id", "email", "balance", "active", "created_at", "updated_at"]
    sizes = [b.source_rows for b in mysql.read_table("shop", "customers", cols, 1000)]
    assert sizes == [1000, 1000, 500] and mysql.count_rows("shop", "customers") == 2500


def test_type_fidelity(mysql):
    cols = [c.name for c in mysql.get_table_schema("shop", "types_zoo").columns]
    rows = {int(r[0]): r for b in mysql.read_table("shop", "types_zoo", cols, 10) for r in b.rows}
    full = dict(zip(cols, rows[18446744073709551615]))
    assert full["bu"] == 18446744073709551615 and full["t1u"] == 255 and full["t1"] == -5
    assert full["big"] == "12345678901234567890123456789012345.12345"          # >38 digits kept exactly as STRING
    assert full["txt"] == "héllo ✓" and full["st"] == "x,z" and full["j"] == '{"a":1}'
    assert full["tm"] == "-12:30:15.250000" and full["b1"] is True and full["bin"] == b"\x00\xff\x10"
    assert full["dt"].microsecond == 123456 and full["dt"].tzinfo is None and full["ts"].tzinfo is not None
    assert all(v is None for k, v in zip(cols, rows[2]) if k != "id")             # NULLs preserved


def test_zero_dates_fail_loudly_or_skip_visibly(mysql):
    with pytest.raises(ConversionError) as e:
        list(mysql.read_table("shop", "events", ["id", "happened"], 10))
    assert "happened" in e.value.message
    batches = list(mysql.read_table("shop", "events", ["id", "happened"], 10, on_conversion_error="skip"))
    assert batches[0].failed_rows == 1 and len(batches[0].rows) == 1 and batches[0].source_rows == 2


def test_watermark_filter(mysql):
    total = mysql.count_rows("shop", "customers")
    mid = mysql.get_max_value("shop", "customers", "id") - 500
    assert mysql.count_rows("shop", "customers", WatermarkFilter("id", mid, None)) == 500
    assert mysql.count_rows("shop", "customers", WatermarkFilter("id", None, mid)) == total - 500
    assert mysql.count_rows("shop", "customers", WatermarkFilter("id", mid, mid)) == 0


def test_end_to_end_into_inmemory_destination_with_incremental(mysql):
    """Real MySQL streaming + conversion + planner + engine; destination is the in-memory double."""
    dest = FakeDestination()
    req = TransferRequest(source_connection_id="s", destination_connection_id="d", source_database="shop",
                          destination={"catalog": "main", "schema": "default"},
                          tables=[TableSpec(source_table="customers", mode="incremental", incremental_column="id")],
                          options=TransferOptions(batch_size=400))
    plan = build_plan(req, mysql, dest)
    assert not plan[0].errors, plan[0].errors
    sink = MemorySink()
    r1 = TransferEngine(mysql, dest, sink, "job-aaaaaaaa", req.options, sleep=lambda s: None).run(plan)
    assert r1.status == "succeeded" and len(dest.tables["customers"]["rows"]) == 2500
    assert dest.load_calls == [1, 2, 3, 4, 5, 6, 7]
    # add rows in MySQL, then run again: only the 3 new rows move
    import pymysql
    c = pymysql.connect(host=mysql.host, port=mysql.port, user=mysql.username, password=mysql.password, database="shop", autocommit=True)
    try:
        c.cursor().execute("INSERT INTO customers (email,name,balance,active,created_at) VALUES ('n1@x','a',1,1,NOW()),('n2@x','b',2,0,NOW()),('n3@x','c',3,1,NOW())")
        r2 = TransferEngine(mysql, dest, sink, "job-bbbbbbbb", req.options, sleep=lambda s: None).run(plan)
        assert r2.tables[0].rows_written == 3 and len(dest.tables["customers"]["rows"]) == 2503
    finally:
        c.cursor().execute("DELETE FROM customers WHERE email IN ('n1@x','n2@x','n3@x')")
        c.close()
