"""Source-neutral data model shared by connectors, the transfer engine and the API."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class Kind(str, Enum):
    BOOLEAN = "BOOLEAN"
    TINYINT = "TINYINT"
    SMALLINT = "SMALLINT"
    INT = "INT"
    BIGINT = "BIGINT"
    DECIMAL = "DECIMAL"
    FLOAT = "FLOAT"
    DOUBLE = "DOUBLE"
    STRING = "STRING"
    DATE = "DATE"
    TIMESTAMP = "TIMESTAMP"          # absolute instant, values are UTC-aware datetimes
    TIMESTAMP_NTZ = "TIMESTAMP_NTZ"  # wall-clock, naive datetimes
    BINARY = "BINARY"


@dataclass(frozen=True)
class CanonicalType:
    kind: Kind
    precision: Optional[int] = None
    scale: Optional[int] = None

    def to_dict(self) -> dict:
        return {"kind": self.kind.value, "precision": self.precision, "scale": self.scale}


@dataclass
class ColumnSchema:
    name: str
    source_type: str                 # e.g. "bigint unsigned" / "decimal(10,2)"
    canonical: Optional[CanonicalType]  # None => unsupported
    nullable: bool = True
    position: int = 0
    is_primary_key: bool = False
    is_unique: bool = False
    note: Optional[str] = None       # lossy-mapping explanation, shown in UI
    warning: bool = False            # True => mapping is lossy/ambiguous
    unsupported: bool = False


@dataclass
class TableInfo:
    name: str
    schema: Optional[str] = None
    approx_rows: Optional[int] = None
    size_bytes: Optional[int] = None
    table_type: str = "BASE TABLE"


@dataclass
class TableSchema:
    table: str
    columns: list[ColumnSchema]
    primary_key: list[str] = field(default_factory=list)
    unique_keys: list[list[str]] = field(default_factory=list)
    approx_rows: Optional[int] = None

    def column(self, name: str) -> ColumnSchema:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(name)


@dataclass
class WatermarkFilter:
    column: str
    lower_exclusive: Any = None   # rows with col > lower_exclusive
    upper_inclusive: Any = None   # and col <= upper_inclusive (snapshot of MAX at start)


@dataclass
class RowError:
    row_index: int
    column: str
    message: str


@dataclass
class Batch:
    rows: list[tuple]                       # converted values, order == selected columns
    columns: list[str]
    source_rows: int                        # rows fetched from source for this batch
    errors: list[RowError] = field(default_factory=list)
    failed_rows: int = 0                    # rows skipped due to conversion errors
    max_watermark: Any = None


@dataclass
class DestColumn:
    """A column as it will exist in Databricks. `source_name` is the name read from the source."""
    name: str
    source_name: str
    canonical: CanonicalType
    nullable: bool = True
