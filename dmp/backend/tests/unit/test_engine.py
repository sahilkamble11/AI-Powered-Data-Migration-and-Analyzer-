from datetime import datetime

import pytest

from app.engine.plan import TableSpec, TransferOptions, TransferRequest, build_plan
from app.engine.transfer import TransferEngine
from tests.fakes import FakeDestination, FakeSource, MemorySink, col, orders_source, schema_of


def make(spec: dict, source=None, dest=None, batch=10, **opt):
    source = source or orders_source()
    dest = dest or FakeDestination()
    req = TransferRequest(source_connection_id="s", destination_connection_id="d", source_database="db",
                          destination={"catalog": "main", "schema": "default"},
                          tables=[TableSpec(source_table="orders", **spec)],
                          options=TransferOptions(batch_size=batch, **opt))
    plan = build_plan(req, source, dest)
    sink = MemorySink()
    eng = TransferEngine(source, dest, sink, "job-12345678", req.options, sleep=lambda s: None)
    return plan, eng, source, dest, sink


def run(spec, **kw):
    plan, eng, source, dest, sink = make(spec, **kw)
    assert not plan[0].errors, plan[0].errors
    return eng.run(plan), plan, source, dest, sink


def test_full_load_creates_table_and_loads_all_rows_in_batches():
    res, _, _, dest, sink = run({"mode": "full_load"}, batch=10)
    assert res.status == "succeeded"
    assert len(dest.tables["orders"]["rows"]) == 25
    assert dest.load_calls == [1, 2, 3]                       # 25 rows / batch 10
    t = res.tables[0]
    assert (t.rows_read, t.rows_written, t.failed_rows, t.verified) == (25, 25, 0, True)
    assert dest.cleaned and not dest.staging                   # staging dropped


def test_full_load_refuses_non_empty_destination():
    dest = FakeDestination({"orders": (["id", "amount", "updated"], [(1, 1, None)])})
    plan, *_ = make({"mode": "full_load"}, dest=dest)
    assert any("empty or new" in e for e in plan[0].errors)


def test_overwrite_replaces_rows():
    dest = FakeDestination({"orders": (["id", "amount", "updated"], [(999, 1, None)])})
    dest.tables["orders"]["types"] = {"id": "INT", "amount": "INT", "updated": "TIMESTAMP_NTZ"}
    res, *_ = run({"mode": "overwrite"}, dest=dest)
    assert res.status == "succeeded"
    assert len(dest.tables["orders"]["rows"]) == 25 and all(r[0] != 999 for r in dest.tables["orders"]["rows"])


def test_append_keeps_existing_rows():
    dest = FakeDestination({"orders": (["id", "amount", "updated"], [(999, 1, None)])})
    dest.tables["orders"]["types"] = {"id": "INT", "amount": "INT", "updated": "TIMESTAMP_NTZ"}
    res, *_ = run({"mode": "append"}, dest=dest)
    assert res.status == "succeeded" and len(dest.tables["orders"]["rows"]) == 26


def test_merge_upserts_by_primary_key():
    dest = FakeDestination({"orders": (["id", "amount", "updated"], [(1, -1, None), (500, 5, None)])})
    dest.tables["orders"]["types"] = {"id": "INT", "amount": "INT", "updated": "TIMESTAMP_NTZ"}
    res, plan, *_ = run({"mode": "merge"}, dest=dest)
    rows = {r[0]: r for r in dest.tables["orders"]["rows"]}
    assert res.status == "succeeded"
    assert plan[0].merge_keys == ["id"]
    assert rows[1][1] == 10 and 500 in rows and len(rows) == 26   # updated, inserted, untouched


def test_merge_blocked_without_key():
    ts = schema_of("orders", col("id", nullable=False), col("amount"), col("updated"))
    src = FakeSource({"orders": (ts, [(1, 1, 1)])})
    plan, *_ = make({"mode": "merge"}, source=src)
    assert any("primary or unique key" in e for e in plan[0].errors)


def test_incremental_first_run_then_only_new_rows_and_watermark_advances():
    plan, eng, source, dest, sink = make({"mode": "incremental", "incremental_column": "updated"}, batch=7)
    assert not plan[0].errors
    r1 = eng.run(plan)
    assert r1.tables[0].rows_written == 25 and len(dest.tables["orders"]["rows"]) == 25
    wm1 = sink.watermarks["orders"]
    assert wm1 == datetime(2024, 1, 1, 0, 25)

    # nothing new -> no-op, watermark unchanged
    r2 = TransferEngine(source, dest, sink, "job-2", TransferOptions(batch_size=7)).run(plan)
    assert r2.tables[0].rows_written == 0 and sink.watermarks["orders"] == wm1

    # new rows appear
    source.tables["orders"][1].extend([(26, 260, datetime(2024, 1, 1, 1, 0)), (27, 270, datetime(2024, 1, 1, 1, 5))])
    r3 = TransferEngine(source, dest, sink, "job-3", TransferOptions(batch_size=7)).run(plan)
    assert r3.tables[0].rows_written == 2 and len(dest.tables["orders"]["rows"]) == 27
    assert sink.watermarks["orders"] == datetime(2024, 1, 1, 1, 5)


def test_incremental_watermark_not_advanced_on_failure():
    plan, eng, source, dest, sink = make({"mode": "incremental", "incremental_column": "updated"}, batch=10)
    dest.corrupt_staging = True
    res = eng.run(plan)
    assert res.status == "failed" and "orders" not in sink.watermarks
    assert dest.tables["orders"]["rows"] == []          # target untouched


def test_incremental_merge_upserts_changed_rows():
    spec = {"mode": "incremental", "incremental_column": "updated", "incremental_write": "merge"}
    plan, eng, source, dest, sink = make(spec, batch=10)
    eng.run(plan)
    rows = source.tables["orders"][1]
    rows[0] = (1, 12345, datetime(2024, 2, 1))           # row 1 updated
    TransferEngine(source, dest, sink, "job-2", TransferOptions(batch_size=10)).run(plan)
    by = {r[0]: r for r in dest.tables["orders"]["rows"]}
    assert len(by) == 25 and by[1][1] == 12345


def test_incremental_requires_valid_watermark():
    plan, *_ = make({"mode": "incremental"})
    assert any("watermark column" in e.lower() for e in plan[0].errors)
    plan, *_ = make({"mode": "incremental", "incremental_column": "nope"})
    assert any("does not exist" in e for e in plan[0].errors)


def test_retry_of_failed_batch_does_not_duplicate():
    # The destination's load_batch fails once after a partial write; the transient failure is retried
    # at table level and the final data must contain every row exactly once.
    plan, eng, source, dest, sink = make({"mode": "full_load"}, batch=10)
    dest.fail_batch_once = 2
    res = eng.run(plan)
    assert res.status == "succeeded"
    ids = [r[0] for r in dest.tables["orders"]["rows"]]
    assert sorted(ids) == list(range(1, 26))
    assert any("Retrying" in m for _, m in sink.logs)


def test_source_connection_drop_is_retried_then_succeeds():
    src = orders_source()
    src.fail_after_rows = 10            # fail on 2nd batch...
    plan, eng, _, dest, sink = make({"mode": "full_load"}, source=src, batch=10)
    orig = src.read_table
    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] > 1:
            src.fail_after_rows = None   # recovers on retry
        return orig(*a, **k)
    src.read_table = flaky
    res = eng.run(plan)
    assert res.status == "succeeded" and len(dest.tables["orders"]["rows"]) == 25 and calls["n"] == 2


def test_persistent_failure_reports_failed_and_leaves_target_untouched():
    src = orders_source()
    src.fail_after_rows = 10
    plan, eng, _, dest, sink = make({"mode": "full_load"}, source=src, batch=10)
    res = eng.run(plan)
    assert res.status == "failed" and "simulated connection drop" in res.tables[0].error
    assert dest.finalize_calls == 0 and dest.tables["orders"]["rows"] == []


def test_staging_mismatch_never_reports_success():
    plan, eng, _, dest, _ = make({"mode": "full_load"})
    dest.corrupt_staging = True
    res = eng.run(plan)
    assert res.status == "failed" and "Staging verification failed" in res.tables[0].error
    assert dest.finalize_calls == 0


def test_cancellation_before_finalize_leaves_target_untouched():
    plan, eng, _, dest, _ = make({"mode": "full_load"}, batch=5)
    n = {"c": 0}

    def cancelled():
        n["c"] += 1
        return n["c"] > 3
    eng.is_cancelled = cancelled
    res = eng.run(plan)
    assert res.status == "cancelled" and dest.finalize_calls == 0 and dest.tables["orders"]["rows"] == []
    assert dest.cleaned


def test_multi_table_partial_failure_status():
    ts = schema_of("good", col("id", nullable=False, pk=True), pk=("id",))
    ts2 = schema_of("bad", col("id", nullable=False, pk=True), pk=("id",))
    src = FakeSource({"good": (ts, [(1,), (2,)]), "bad": (ts2, [(1,)])})
    dest = FakeDestination()
    req = TransferRequest(source_connection_id="s", destination_connection_id="d", source_database="db",
                          destination={"catalog": "main", "schema": "default"},
                          tables=[TableSpec(source_table="good"), TableSpec(source_table="bad")])
    plan = build_plan(req, src, dest)
    orig = dest.create_staging_table

    def boom(c, s, t, cols, j):
        if t == "bad":
            raise RuntimeError("boom password=hunter2")
        return orig(c, s, t, cols, j)
    dest.create_staging_table = boom
    res = TransferEngine(src, dest, MemorySink(), "job-x", req.options, sleep=lambda s: None).run(plan)
    assert res.status == "partial_failure"
    assert [t.status for t in res.tables] == ["succeeded", "failed"]
    assert "hunter2" not in res.tables[1].error          # secrets redacted from user-visible errors


def test_batch_size_one_and_large_equivalent():
    for bs in (1, 1000):
        res, _, _, dest, _ = run({"mode": "full_load"}, batch=bs)
        assert res.status == "succeeded" and len(dest.tables["orders"]["rows"]) == 25
