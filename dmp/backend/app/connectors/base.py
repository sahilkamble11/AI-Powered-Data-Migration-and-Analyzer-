"""Generic connector interfaces.

SourceConnector  - implement + register to add a new source system.
DestinationConnector - Databricks-specific contract (the only destination).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Optional, Sequence

from .types import Batch, TableInfo, TableSchema, WatermarkFilter


@dataclass
class TestResult:
    ok: bool
    message: str
    server_version: Optional[str] = None
    details: Optional[dict] = None


class SourceConnector(ABC):
    """Contract every source system implements. No transfer logic lives here."""

    #: registry key, e.g. "mysql"
    type_name: str = ""

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def test_connection(self) -> TestResult: ...

    @abstractmethod
    def list_databases(self) -> list[str]: ...

    @abstractmethod
    def list_schemas(self, database: str) -> list[str]:
        """Schemas inside a database. Systems without the concept return []."""

    @abstractmethod
    def list_tables(self, database: str, schema: Optional[str] = None) -> list[TableInfo]: ...

    @abstractmethod
    def get_table_metadata(self, database: str, table: str, schema: Optional[str] = None) -> TableInfo: ...

    @abstractmethod
    def get_table_schema(self, database: str, table: str, schema: Optional[str] = None) -> TableSchema: ...

    @abstractmethod
    def count_rows(self, database: str, table: str, watermark: Optional[WatermarkFilter] = None,
                   schema: Optional[str] = None) -> int:
        """Exact row count (used for verification and progress)."""

    @abstractmethod
    def get_max_value(self, database: str, table: str, column: str, schema: Optional[str] = None) -> Any: ...

    @abstractmethod
    def read_table(
        self,
        database: str,
        table: str,
        columns: Sequence[str],
        batch_size: int,
        watermark: Optional[WatermarkFilter] = None,
        on_conversion_error: str = "fail",   # "fail" | "skip"
        schema: Optional[str] = None,
    ) -> Iterator[Batch]:
        """Stream converted batches; must never materialise the whole table."""

    @abstractmethod
    def close(self) -> None: ...

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *exc):
        self.close()


class DestinationConnector(ABC):
    """Databricks destination contract (staging-then-finalize loading)."""

    @abstractmethod
    def connect(self) -> None: ...
    @abstractmethod
    def test_connection(self) -> TestResult: ...
    @abstractmethod
    def list_catalogs(self) -> list[str]: ...
    @abstractmethod
    def list_schemas(self, catalog: str) -> list[str]: ...
    @abstractmethod
    def list_tables(self, catalog: str, schema: str) -> list[str]: ...
    @abstractmethod
    def get_table_columns(self, catalog: str, schema: str, table: str) -> list[dict]: ...
    @abstractmethod
    def table_exists(self, catalog: str, schema: str, table: str) -> bool: ...
    @abstractmethod
    def create_table(self, catalog: str, schema: str, table: str, columns: list[Any],
                     if_not_exists: bool = True) -> None: ...
    @abstractmethod
    def create_staging_table(self, catalog: str, schema: str, table: str, columns: list[Any],
                             job_id: str) -> str:
        """Create a per-job staging table; returns its bare name."""
    @abstractmethod
    def load_batch(self, catalog: str, schema: str, staging: str, columns: list[Any],
                   batch_no: int, rows: list[tuple], job_id: str) -> int:
        """Idempotently load one batch (re-running the same batch_no never duplicates)."""
    @abstractmethod
    def count_staging_rows(self, catalog: str, schema: str, staging: str) -> int: ...
    @abstractmethod
    def finalize(self, catalog: str, schema: str, table: str, staging: str, columns: list[Any],
                 mode: str, merge_keys: Optional[list[str]] = None) -> None: ...
    @abstractmethod
    def count_rows(self, catalog: str, schema: str, table: str) -> int: ...
    @abstractmethod
    def drop_table(self, catalog: str, schema: str, table: str) -> None: ...
    @abstractmethod
    def cleanup_job(self, job_id: str) -> None: ...
    @abstractmethod
    def close(self) -> None: ...


# ---------------------------------------------------------------- registry
_SOURCES: dict[str, "SourceRegistration"] = {}


@dataclass
class SourceRegistration:
    type_name: str
    label: str
    factory: Callable[[dict, dict], SourceConnector]   # (config, secrets) -> connector
    config_fields: list[dict]                          # UI form description
    default_port: Optional[int] = None


def register_source(type_name: str, label: str, factory, config_fields: list[dict],
                    default_port: Optional[int] = None) -> None:
    """Register a source connector. Adding a source = implement SourceConnector + call this."""
    _SOURCES[type_name] = SourceRegistration(type_name, label, factory, config_fields, default_port)


def get_source_registration(type_name: str) -> SourceRegistration:
    from ..core.errors import ValidationFailed
    if type_name not in _SOURCES:
        raise ValidationFailed(f"Unknown source type '{type_name}'. Available: {sorted(_SOURCES)}")
    return _SOURCES[type_name]


def list_source_types() -> list[SourceRegistration]:
    return list(_SOURCES.values())
