"""Serialisation + persistence of incremental watermarks."""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Watermark


def serialize(v: Any) -> str:
    if isinstance(v, datetime):
        return json.dumps({"t": "datetime", "v": v.isoformat()})
    if isinstance(v, date):
        return json.dumps({"t": "date", "v": v.isoformat()})
    if isinstance(v, Decimal):
        return json.dumps({"t": "decimal", "v": str(v)})
    if isinstance(v, int):
        return json.dumps({"t": "int", "v": v})
    return json.dumps({"t": "str", "v": str(v)})


def deserialize(s: str) -> Any:
    d = json.loads(s)
    t, v = d["t"], d["v"]
    return {"datetime": datetime.fromisoformat, "date": date.fromisoformat,
            "decimal": Decimal, "int": int, "str": str}[t](v)


def display(v: Any) -> str:
    return v.isoformat(sep=" ") if isinstance(v, (datetime,)) else str(v)


def make_key(source_connection_id: str, database: str, table: str, dest: str, column: str) -> str:
    raw = "|".join([source_connection_id, database, table, dest, column])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def get_watermark(s: Session, key: str) -> Optional[Any]:
    row = s.scalar(select(Watermark).where(Watermark.key == key))
    return deserialize(row.value) if row else None


def set_watermark(s: Session, key: str, description: str, column: str, value: Any, job_id: str) -> None:
    row = s.scalar(select(Watermark).where(Watermark.key == key))
    if row:
        row.value, row.job_id, row.column = serialize(value), job_id, column
    else:
        s.add(Watermark(key=key, description=description, column=column, value=serialize(value), job_id=job_id))
