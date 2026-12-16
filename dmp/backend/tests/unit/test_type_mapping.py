from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.connectors.destinations.databricks_types import databricks_ddl_type, mysql_to_databricks
from app.connectors.sources.mysql_types import build_converter, map_mysql_type
from app.connectors.types import CanonicalType, Kind
from app.core.errors import ConversionError


@pytest.mark.parametrize("dt,ct,p,s,expected", [
    ("int", "int(11)", 10, 0, "INT"),
    ("int", "int(10) unsigned", 10, 0, "BIGINT"),
    ("bigint", "bigint(20)", 19, 0, "BIGINT"),
    ("bigint", "bigint(20) unsigned", 20, 0, "DECIMAL(20,0)"),
    ("smallint", "smallint(6)", 5, 0, "SMALLINT"),
    ("tinyint", "tinyint(4)", 3, 0, "TINYINT"),
    ("tinyint", "tinyint(1)", 3, 0, "BOOLEAN"),
    ("tinyint", "tinyint(3) unsigned", 3, 0, "SMALLINT"),
    ("decimal", "decimal(12,2)", 12, 2, "DECIMAL(12,2)"),
    ("decimal", "decimal(40,5)", 40, 5, "STRING"),
    ("float", "float", 12, None, "FLOAT"),
    ("double", "double", 22, None, "DOUBLE"),
    ("varchar", "varchar(255)", None, None, "STRING"),
    ("char", "char(2)", None, None, "STRING"),
    ("text", "text", None, None, "STRING"),
    ("longtext", "longtext", None, None, "STRING"),
    ("date", "date", None, None, "DATE"),
    ("datetime", "datetime", None, None, "TIMESTAMP_NTZ"),
    ("timestamp", "timestamp", None, None, "TIMESTAMP"),
    ("time", "time", None, None, "STRING"),
    ("binary", "binary(4)", None, None, "BINARY"),
    ("varbinary", "varbinary(16)", None, None, "BINARY"),
    ("json", "json", None, None, "STRING"),
    ("bit", "bit(1)", 1, None, "BOOLEAN"),
    ("year", "year(4)", None, None, "SMALLINT"),
])
def test_type_matrix(dt, ct, p, s, expected):
    assert mysql_to_databricks(dt, ct, p, s)["databricks_type"] == expected


def test_lossy_mappings_are_flagged():
    assert mysql_to_databricks("decimal", "decimal(40,5)", 40, 5)["warning"]
    assert mysql_to_databricks("time", "time", None, None)["warning"]
    assert mysql_to_databricks("tinyint", "tinyint(1)", 3, 0)["warning"]


def test_unknown_type_is_unsupported_not_guessed():
    m = mysql_to_databricks("fancytype", "fancytype", None, None)
    assert m["unsupported"] and m["databricks_type"] is None


def conv(dt, ct, kind, p=None, s=None):
    return build_converter(dt, ct, CanonicalType(kind, p, s))


def test_null_passthrough():
    assert conv("int", "int", Kind.INT)(None) is None


def test_decimal_precision_preserved():
    assert conv("decimal", "decimal(12,2)", Kind.DECIMAL, 12, 2)(Decimal("123.45")) == Decimal("123.45")


def test_timestamp_gets_utc_and_datetime_stays_naive():
    d = datetime(2024, 1, 2, 3, 4, 5)
    assert conv("timestamp", "timestamp", Kind.TIMESTAMP)(d).tzinfo == timezone.utc
    assert conv("datetime", "datetime", Kind.TIMESTAMP_NTZ)(d).tzinfo is None


def test_zero_dates_raise_instead_of_corrupting():
    with pytest.raises(ConversionError):
        conv("date", "date", Kind.DATE)("0000-00-00")
    with pytest.raises(ConversionError):
        conv("datetime", "datetime", Kind.TIMESTAMP_NTZ)("0000-00-00 00:00:00")


def test_time_formatting():
    f = conv("time", "time", Kind.STRING)
    assert f(timedelta(hours=12, minutes=30, seconds=15, microseconds=250000)) == "12:30:15.250000"
    assert f(-timedelta(hours=1)) == "-01:00:00"


def test_binary_and_bit_and_set_and_json():
    assert conv("varbinary", "varbinary(4)", Kind.BINARY)(b"\x00\xff") == b"\x00\xff"
    assert conv("bit", "bit(1)", Kind.BOOLEAN)(b"\x01") is True
    assert conv("bit", "bit(1)", Kind.BOOLEAN)(b"\x00") is False
    assert conv("set", "set('a','b')", Kind.STRING)({"b", "a"}) == "a,b"
    assert conv("json", "json", Kind.STRING)('{"a": 1}') == '{"a": 1}'


def test_invalid_utf8_text_raises():
    with pytest.raises(ConversionError):
        conv("varchar", "varchar(5)", Kind.STRING)(b"\xff\xfe")


def test_ddl_helper():
    assert databricks_ddl_type(CanonicalType(Kind.DECIMAL, 10, 3)) == "DECIMAL(10,3)"
