"""Canonical type -> Databricks SQL / Arrow type, and the composed MySQL->Databricks view."""
from __future__ import annotations

import pyarrow as pa

from ..types import CanonicalType, Kind

_DDL = {
    Kind.BOOLEAN: "BOOLEAN", Kind.TINYINT: "TINYINT", Kind.SMALLINT: "SMALLINT", Kind.INT: "INT",
    Kind.BIGINT: "BIGINT", Kind.FLOAT: "FLOAT", Kind.DOUBLE: "DOUBLE", Kind.STRING: "STRING",
    Kind.DATE: "DATE", Kind.TIMESTAMP: "TIMESTAMP", Kind.TIMESTAMP_NTZ: "TIMESTAMP_NTZ", Kind.BINARY: "BINARY",
}


def databricks_ddl_type(t: CanonicalType) -> str:
    if t.kind == Kind.DECIMAL:
        return f"DECIMAL({t.precision},{t.scale})"
    return _DDL[t.kind]


def arrow_type(t: CanonicalType) -> pa.DataType:
    k = t.kind
    return {
        Kind.BOOLEAN: pa.bool_(), Kind.TINYINT: pa.int8(), Kind.SMALLINT: pa.int16(), Kind.INT: pa.int32(),
        Kind.BIGINT: pa.int64(), Kind.FLOAT: pa.float32(), Kind.DOUBLE: pa.float64(), Kind.STRING: pa.string(),
        Kind.DATE: pa.date32(), Kind.TIMESTAMP: pa.timestamp("us", tz="UTC"),
        Kind.TIMESTAMP_NTZ: pa.timestamp("us"), Kind.BINARY: pa.binary(),
    }.get(k) or pa.decimal128(t.precision, t.scale)


def mysql_to_databricks(data_type: str, column_type: str, precision=None, scale=None) -> dict:
    """Convenience: the full MySQL -> Databricks mapping for one column (used by docs/tests/UI preview)."""
    from ..sources.mysql_types import map_mysql_type
    canon, note, warn, unsup = map_mysql_type(data_type, column_type, precision, scale)
    return {"databricks_type": databricks_ddl_type(canon) if canon else None,
            "note": note, "warning": warn, "unsupported": unsup}
