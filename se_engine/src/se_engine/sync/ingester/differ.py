"""Diff coerced rows against existing rows by PK + row_hash."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .schemas import ColumnSpec, CoercedRow


def _canonicalize_value(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, bool):
        return v
    return v


def row_hash(values: dict[str, Any], columns: list[ColumnSpec]) -> str:
    """Stable SHA-256 over the canonicalized row in declared column order."""
    canonical = {c.name: _canonicalize_value(values.get(c.name)) for c in columns}
    serialized = json.dumps(canonical, sort_keys=True, default=str).encode()
    return hashlib.sha256(serialized).hexdigest()


@dataclass
class ExistingRow:
    pk_value: Any
    row_hash: str


@dataclass
class DiffResult:
    inserts: list[CoercedRow]
    updates: list[CoercedRow]
    deletes: list[Any]  # pk values to delete


def diff_rows(
    existing: list[ExistingRow],
    new_rows: list[CoercedRow],
    pk_column: str,
    columns: list[ColumnSpec],
) -> DiffResult:
    """Compute inserts/updates/deletes by PK + hash."""
    by_pk = {er.pk_value: er for er in existing}
    new_pks: set[Any] = set()
    inserts: list[CoercedRow] = []
    updates: list[CoercedRow] = []

    for row in new_rows:
        pk = row.values.get(pk_column)
        new_pks.add(pk)
        h = row_hash(row.values, columns)
        row.row_hash = h
        existing_row = by_pk.get(pk)
        if existing_row is None:
            inserts.append(row)
        elif existing_row.row_hash != h:
            updates.append(row)
        # else identical → skip

    deletes = [er.pk_value for er in existing if er.pk_value not in new_pks]
    return DiffResult(inserts=inserts, updates=updates, deletes=deletes)
