"""MySQL/MariaDB -> canonical type mapping and value conversion.

Compose with destinations/databricks_types.py for the full MySQL -> Databricks mapping.
Nothing is silently dropped: lossy mappings carry a note + warning flag, and
unmappable types are flagged `unsupported` so the transfer can't start with them
selected (the user must exclude the column).
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Optional

from ...core.errors import ConversionError
from ..types import CanonicalType, Kind

_C = CanonicalType


def map_mysql_type(data_type: str, column_type: str, precision: Optional[int] = None,
                   scale: Optional[int] = None) -> tuple[Optional[CanonicalType], Optional[str], bool, bool]:
    """Returns (canonical | None, note, warning, unsupported)."""
    dt = (data_type or "").lower()
    ct = (column_type or "").lower()
    unsigned = "unsigned" in ct

    if dt == "tinyint":
        if re.match(r"tinyint\(1\)", ct) and not unsigned:
            return _C(Kind.BOOLEAN), "TINYINT(1) is treated as BOOLEAN (MySQL convention)", True, False
        return (_C(Kind.SMALLINT), "TINYINT UNSIGNED widened to SMALLINT", False, False) if unsigned else (_C(Kind.TINYINT), None, False, False)
    if dt == "smallint":
        return (_C(Kind.INT), "SMALLINT UNSIGNED widened to INT", False, False) if unsigned else (_C(Kind.SMALLINT), None, False, False)
    if dt == "mediumint":
        return _C(Kind.INT), "MEDIUMINT mapped to INT", False, False
    if dt in ("int", "integer"):
        return (_C(Kind.BIGINT), "INT UNSIGNED widened to BIGINT", False, False) if unsigned else (_C(Kind.INT), None, False, False)
    if dt == "bigint":
        if unsigned:
            return _C(Kind.DECIMAL, 20, 0), "BIGINT UNSIGNED mapped to DECIMAL(20,0) to avoid overflow", False, False
        return _C(Kind.BIGINT), None, False, False
    if dt in ("decimal", "numeric", "dec", "fixed"):
        p, s = (precision or 10), (scale or 0)
        if p > 38:
            return (_C(Kind.STRING),
                    f"DECIMAL({p},{s}) exceeds Databricks' max precision of 38; stored as STRING to avoid precision loss",
                    True, False)
        return _C(Kind.DECIMAL, p, s), None, False, False
    if dt == "float":
        return _C(Kind.FLOAT), None, False, False
    if dt in ("double", "real"):
        return _C(Kind.DOUBLE), None, False, False
    if dt in ("char", "varchar", "tinytext", "text", "mediumtext", "longtext"):
        return _C(Kind.STRING), None, False, False
    if dt == "enum":
        return _C(Kind.STRING), "ENUM stored as its string label", False, False
    if dt == "set":
        return _C(Kind.STRING), "SET stored as comma-separated string", False, False
    if dt == "json":
        return _C(Kind.STRING), "JSON stored as STRING (use parse_json()/from_json() in Databricks)", False, False
    if dt == "date":
        return _C(Kind.DATE), None, False, False
    if dt == "datetime":
        return _C(Kind.TIMESTAMP_NTZ), "DATETIME has no time zone; stored as TIMESTAMP_NTZ unchanged", False, False
    if dt == "timestamp":
        return _C(Kind.TIMESTAMP), "TIMESTAMP read in UTC (session time_zone='+00:00') and stored as TIMESTAMP", False, False
    if dt == "time":
        return _C(Kind.STRING), "Databricks has no TIME type; stored as 'HH:MM:SS[.ffffff]' STRING", True, False
    if dt == "year":
        return _C(Kind.SMALLINT), None, False, False
    if dt == "bit":
        m = re.search(r"bit\((\d+)\)", ct)
        n = int(m.group(1)) if m else 1
        if n == 1:
            return _C(Kind.BOOLEAN), None, False, False
        if n <= 63:
            return _C(Kind.BIGINT), f"BIT({n}) mapped to BIGINT", True, False
        return _C(Kind.BINARY), f"BIT({n}) mapped to BINARY", True, False
    if dt in ("binary", "varbinary", "tinyblob", "blob", "mediumblob", "longblob"):
        return _C(Kind.BINARY), None, False, False
    if dt in ("geometry", "point", "linestring", "polygon", "multipoint", "multilinestring",
              "multipolygon", "geometrycollection"):
        return _C(Kind.BINARY), "Spatial value stored as BINARY (MySQL internal WKB incl. 4-byte SRID prefix)", True, False
    return None, f"Type '{column_type}' has no Databricks mapping; exclude this column", True, True


# ---------------------------------------------------------------- value conversion
def _fmt_time(td: timedelta) -> str:
    total = td.total_seconds()
    sign = "-" if total < 0 else ""
    td = abs(td)
    secs = td.days * 86400 + td.seconds
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    out = f"{sign}{h:02d}:{m:02d}:{s:02d}"
    if td.microseconds:
        out += f".{td.microseconds:06d}"
    return out


def build_converter(data_type: str, column_type: str, canonical: CanonicalType) -> Callable[[Any], Any]:
    """Return fn(value)->python value matching `canonical`. Raises ConversionError (never guesses)."""
    dt = data_type.lower()
    k = canonical.kind

    def bad(v, why):
        raise ConversionError(f"{why}: {str(v)[:60]!r}")

    if k == Kind.BOOLEAN:
        def f(v):
            if isinstance(v, (bytes, bytearray)):
                return int.from_bytes(v, "big") != 0
            return bool(v)
    elif k in (Kind.TINYINT, Kind.SMALLINT, Kind.INT, Kind.BIGINT):
        def f(v):
            if isinstance(v, (bytes, bytearray)):
                return int.from_bytes(v, "big")
            return int(v)
    elif k == Kind.DECIMAL:
        f = lambda v: v if isinstance(v, Decimal) else Decimal(str(v))
    elif k in (Kind.FLOAT, Kind.DOUBLE):
        f = float
    elif k == Kind.DATE:
        def f(v):
            if isinstance(v, datetime):
                return v.date()
            if isinstance(v, date):
                return v
            return bad(v, "Invalid DATE (e.g. zero-date '0000-00-00')")
    elif k == Kind.TIMESTAMP_NTZ:
        def f(v):
            if isinstance(v, datetime):
                return v.replace(tzinfo=None)
            return bad(v, "Invalid DATETIME (e.g. zero-date '0000-00-00 00:00:00')")
    elif k == Kind.TIMESTAMP:
        def f(v):
            if isinstance(v, datetime):
                return v.replace(tzinfo=timezone.utc)  # session time_zone is UTC
            return bad(v, "Invalid TIMESTAMP (e.g. zero-date)")
    elif k == Kind.BINARY:
        def f(v):
            if isinstance(v, (bytes, bytearray)):
                return bytes(v)
            if isinstance(v, str):
                return v.encode("utf-8")
            return bad(v, "Unexpected non-binary value")
    elif k == Kind.STRING:
        if dt == "time":
            def f(v):
                if isinstance(v, timedelta):
                    return _fmt_time(v)
                if isinstance(v, time):
                    return v.isoformat()
                return str(v)
        elif dt == "set":
            f = lambda v: ",".join(sorted(v)) if isinstance(v, (set, frozenset)) else str(v)
        elif dt == "decimal" or dt in ("numeric", "dec", "fixed"):
            f = lambda v: str(v)
        else:
            def f(v):
                if isinstance(v, (bytes, bytearray)):
                    try:
                        return bytes(v).decode("utf-8")
                    except UnicodeDecodeError:
                        return bad(v, "Value is not valid UTF-8")
                return v if isinstance(v, str) else str(v)
    else:  # pragma: no cover
        raise ConversionError(f"No converter for {k}")

    def convert(v):
        return None if v is None else f(v)
    return convert
