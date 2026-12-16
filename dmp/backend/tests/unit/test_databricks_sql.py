"""SQL generation of the real DatabricksConnector, verified against a recording fake DB-API connection."""
import pytest

from app.connectors.destinations.databricks import BATCH_COL, DatabricksConnector, ident, normalize_host, validate_http_path
from app.connectors.types import CanonicalType, DestColumn, Kind
from app.core.errors import AuthenticationFailed, ConnectionFailed, ConnectorError, ValidationFailed


class Cur:
    def __init__(self, log, results):
        self.log, self.results, self.description = log, results, None
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, sql, params=None):
        self.log.append((" ".join(sql.split()), params))
    def fetchall(self):
        for needle, rows in self.results.items():
            if needle in self.log[-1][0]:
                return rows
        return [(0,)]


class Conn:
    def __init__(self): self.log, self.results = [], {}
    def cursor(self): return Cur(self.log, self.results)
    def close(self): pass


def connector(volume=None):
    d = DatabricksConnector({"workspace_url": "https://adb-1.azuredatabricks.net", "http_path": "/sql/1.0/warehouses/abc",
                             "staging_volume": volume}, {"access_token": "dapiXXXXXXXXXXXXXXXX"})
    d._conn = Conn()
    return d


COLS = [DestColumn("id", "id", CanonicalType(Kind.BIGINT), False),
        DestColumn("price", "price", CanonicalType(Kind.DECIMAL, 10, 2)),
        DestColumn("created", "created", CanonicalType(Kind.TIMESTAMP_NTZ)),
        DestColumn("blob", "blob", CanonicalType(Kind.BINARY))]


def test_host_and_path_validation():
    assert normalize_host("https://adb-1.azuredatabricks.net/") == "adb-1.azuredatabricks.net"
    assert normalize_host("adb-1.cloud.databricks.com") == "adb-1.cloud.databricks.com"
    for bad in ("http://x.com", "https://x.com/path", "", "https://x.com?a=b"):
        with pytest.raises(ValidationFailed):
            normalize_host(bad)
    with pytest.raises(ValidationFailed):
        validate_http_path("/etc/passwd")


def test_identifier_injection_rejected():
    for bad in ("a`; DROP TABLE x; --", "a b", "", "1x", "a.b"):
        with pytest.raises(ValidationFailed):
            ident(bad)
    assert ident("orders_2024") == "`orders_2024`"


def test_create_table_ddl():
    d = connector(); d.create_table("main", "default", "orders", COLS)
    sql = d._conn.log[0][0]
    assert sql == "CREATE TABLE IF NOT EXISTS `main`.`default`.`orders` (`id` BIGINT, `price` DECIMAL(10,2), `created` TIMESTAMP_NTZ, `blob` BINARY) USING DELTA"


def test_insert_strategy_is_parameterised_and_idempotent():
    d = connector()
    from datetime import datetime
    from decimal import Decimal
    rows = [(1, Decimal("9.99"), datetime(2024, 1, 2, 3, 4, 5), b"\x01\xff"), (2, None, None, None)]
    assert d.strategy == "insert"
    d.load_batch("main", "default", "stg", COLS, 7, rows, "job")
    log = d._conn.log
    assert log[0][0].startswith("DELETE FROM `main`.`default`.`stg` WHERE _dm_batch = :b") and log[0][1] == {"b": 7}
    sql, params = log[1]
    assert "INSERT INTO `main`.`default`.`stg`" in sql and BATCH_COL in sql
    assert "UNHEX(:p0_3)" in sql and "CAST(:p0_1 AS DECIMAL(10,2))" in sql
    assert params["p0_3"] == "01ff" and params["p0_1"] == "9.99" and params["p1_1"] is None
    assert "9.99" not in sql and "01ff" not in sql          # values only travel as parameters


def test_insert_chunks_respect_parameter_limit():
    d = connector()
    rows = [(i, None, None, None) for i in range(500)]
    d.load_batch("main", "default", "stg", COLS, 1, rows, "job")
    inserts = [(s, p) for s, p in d._conn.log if s.startswith("INSERT")]
    assert len(inserts) > 1 and all(len(p) <= 240 for _, p in inserts)


def test_finalize_statements():
    d = connector()
    d.finalize("main", "default", "t", "stg", COLS, "overwrite")
    d.finalize("main", "default", "t", "stg", COLS, "append")
    d.finalize("main", "default", "t", "stg", COLS, "merge", ["id"])
    s = [x[0] for x in d._conn.log]
    assert s[0].startswith("INSERT OVERWRITE `main`.`default`.`t`")
    assert s[1].startswith("INSERT INTO `main`.`default`.`t`")
    assert "MERGE INTO `main`.`default`.`t` t USING" in s[2] and "ON t.`id` = s.`id`" in s[2]
    assert "WHEN MATCHED THEN UPDATE SET t.`price` = s.`price`" in s[2] and "WHEN NOT MATCHED THEN INSERT" in s[2]
    assert "t.`id` = s.`id`," not in s[2]                 # key columns are not updated
    with pytest.raises(ValidationFailed):
        d.finalize("main", "default", "t", "stg", COLS, "merge", [])


def test_volume_strategy_uses_put_and_copy_into(tmp_path, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "staging_dir", str(tmp_path))
    d = connector("main.default.stage")
    assert d.strategy == "volume"
    from decimal import Decimal
    from datetime import datetime
    d.load_batch("main", "default", "stg", COLS, 3, [(1, Decimal("1.50"), datetime(2024, 1, 1), b"a")], "job-1")
    s = [x[0] for x in d._conn.log]
    assert s[0].startswith("DELETE FROM")
    assert s[1].startswith("PUT '") and "INTO '/Volumes/main/default/stage/dm_staging/job-1/stg/batch_00000003.parquet' OVERWRITE" in s[1]
    assert s[2].startswith("COPY INTO `main`.`default`.`stg` FROM '/Volumes/") and "FILEFORMAT = PARQUET" in s[2]
    assert s[3].startswith("REMOVE '/Volumes/")


def test_parquet_file_content_matches_schema(tmp_path, monkeypatch):
    import pyarrow.parquet as pq
    from decimal import Decimal
    from datetime import datetime
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "staging_dir", str(tmp_path))
    d = connector("main.default.stage")
    captured = {}
    orig = d._execute
    def spy(sql, params=None, **k):
        if sql.startswith("PUT"):
            import re
            captured["t"] = pq.read_table(re.search(r"PUT '([^']+)'", sql).group(1))
        return orig(sql, params, **k)
    d._execute = spy
    d.load_batch("main", "default", "stg", COLS, 1, [(1, Decimal("1.50"), datetime(2024, 1, 1), b"a"), (2, None, None, None)], "j")
    t = captured["t"]
    assert t.column_names == ["id", "price", "created", "blob", BATCH_COL]
    assert str(t.schema.field("price").type) == "decimal128(10, 2)" and t.num_rows == 2
    assert t.column("price").to_pylist() == [Decimal("1.50"), None]


def test_error_translation_hides_token():
    d = connector()
    e = d._translate(Exception("HTTP 401 Unauthorized access_token=dapi0123456789abcdef"))
    assert isinstance(e, AuthenticationFailed) and "dapi0123" not in e.message
    assert isinstance(d._translate(Exception("getaddrinfo failed")), ConnectionFailed)


def test_transient_errors_retried_then_surface(monkeypatch):
    d = connector()
    calls = {"n": 0}
    def flaky():
        calls["n"] += 1
        raise Exception("503 Service Unavailable")
    monkeypatch.setattr("time.sleep", lambda s: None)
    with pytest.raises(ConnectorError) as ei:
        d._retrying(flaky, "x", attempts=3)
    assert calls["n"] == 3 and "3 attempts" in ei.value.message


def test_non_idempotent_append_not_retried():
    d = connector()
    calls = {"n": 0}
    class Bad(Conn):
        def cursor(self):
            calls["n"] += 1
            raise Exception("503 Service Unavailable")
    d._conn = Bad()
    with pytest.raises(ConnectorError) as ei:
        d.finalize("main", "default", "t", "stg", COLS, "append")
    assert calls["n"] == 1 and "outcome of this statement is unknown" in ei.value.message


def test_cleanup_drops_staging_and_volume_files(tmp_path, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "staging_dir", str(tmp_path))
    d = connector("main.default.stage")
    stg = d.create_staging_table("main", "default", "orders", COLS, "job-abcdef12345")
    d.load_batch("main", "default", stg, COLS, 1, [(1, None, None, None)], "job-abcdef12345")
    d.cleanup_job("job-abcdef12345")
    s = [x[0] for x in d._conn.log]
    assert any(x.startswith("DROP TABLE IF EXISTS") for x in s) and any(x.startswith("REMOVE '/Volumes/main/default/stage/dm_staging/job-abcdef12345/") for x in s)
