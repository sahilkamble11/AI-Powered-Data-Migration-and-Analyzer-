from app.engine.plan import TableSpec, TransferRequest, build_plan, sanitize
from app.connectors.types import Kind
from tests.fakes import FakeDestination, FakeSource, col, orders_source, schema_of


def req(*specs, schema="default"):
    return TransferRequest(source_connection_id="s", destination_connection_id="d", source_database="db",
                           destination={"catalog": "main", "schema": schema}, tables=list(specs))


def test_sanitize():
    assert sanitize("order items") == "order_items" and sanitize("1abc").startswith("_")


def test_missing_destination_schema_is_reported():
    plan = build_plan(req(TableSpec(source_table="orders"), schema="nope"), orders_source(), FakeDestination())
    assert "does not exist" in plan[0].errors[0]


def test_unknown_source_table_and_columns():
    p = build_plan(req(TableSpec(source_table="missing")), orders_source(), FakeDestination())[0]
    assert p.errors
    p = build_plan(req(TableSpec(source_table="orders", columns=["id", "zzz"])), orders_source(), FakeDestination())[0]
    assert any("Unknown column" in e for e in p.errors)


def test_unsupported_column_blocks_until_deselected():
    bad = col("weird"); bad.canonical = None; bad.unsupported = True; bad.source_type = "fancy"
    ts = schema_of("t", col("id", nullable=False, pk=True), bad, pk=("id",))
    src = FakeSource({"t": (ts, [])})
    assert build_plan(req(TableSpec(source_table="t")), src, FakeDestination())[0].errors
    assert not build_plan(req(TableSpec(source_table="t", columns=["id"])), src, FakeDestination())[0].errors


def test_duplicate_destination_names_detected():
    ts = schema_of("a", col("id", pk=True), pk=("id",)); ts2 = schema_of("b", col("id", pk=True), pk=("id",))
    src = FakeSource({"a": (ts, []), "b": (ts2, [])})
    plan = build_plan(req(TableSpec(source_table="a", dest_table="x"), TableSpec(source_table="b", dest_table="x")), src, FakeDestination())
    assert any("also targets" in e for e in plan[1].errors)


def test_type_mismatch_with_existing_destination():
    dest = FakeDestination({"orders": (["id", "amount", "updated"], [])})
    dest.tables["orders"]["types"]["amount"] = "STRING"
    p = build_plan(req(TableSpec(source_table="orders", mode="append")), orders_source(), dest)[0]
    assert any("amount" in e and "STRING" in e for e in p.errors)


def test_watermark_type_restricted():
    ts = schema_of("t", col("id", pk=True, nullable=False), col("name", Kind.STRING), pk=("id",))
    src = FakeSource({"t": (ts, [])})
    p = build_plan(req(TableSpec(source_table="t", mode="incremental", incremental_column="name")), src, FakeDestination())[0]
    assert any("cannot be a watermark" in e for e in p.errors)


def test_nullable_watermark_warns():
    p = build_plan(req(TableSpec(source_table="orders", mode="incremental", incremental_column="updated")), orders_source(), FakeDestination())[0]
    assert not p.errors
