"""INSERT / UPDATE / DELETE builders. Parallel to builders.py."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Delete, Insert, Update, delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from .errors import IdentifierError, InputError
from .registry import RegistryEntry, TableRegistry
from .validators import coerce_value, validate_column


def _canon(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, bool):
        return v
    return v


def compute_row_hash(values: dict[str, Any], entry: RegistryEntry) -> str:
    """sha256 over the canonicalized row in registered-column order.

    Mirrors se_engine.sync.ingester.differ.row_hash so that an insert from the
    worker produces the same hash the ingester would compute on the next sync —
    avoiding a spurious 'changed' classification.
    """
    canonical = {c.name: _canon(values.get(c.name)) for c in entry.columns}
    serialized = json.dumps(canonical, sort_keys=True, default=str).encode()
    return hashlib.sha256(serialized).hexdigest()


def validate_row(
    entry: RegistryEntry,
    data: dict[str, Any],
    mode: Literal["insert", "update"] = "insert",
) -> dict[str, Any]:
    """Return a dict of {column_name: coerced_value} for the validated input.

    - mode='insert' requires all non-nullable columns to be present.
    - mode='update' allows partial dicts; the PK column is the lookup key
      (validated separately by the caller).
    """
    extra = set(data) - entry.column_names()
    if extra:
        raise IdentifierError(f"unknown columns: {sorted(extra)}")

    out: dict[str, Any] = {}
    for col_spec in entry.columns:
        if col_spec.name in data:
            out[col_spec.name] = coerce_value(col_spec, data[col_spec.name])
        elif mode == "insert" and not col_spec.nullable:
            # A surrogate PK is assigned server-side (see next_surrogate_pk),
            # so it may legitimately be absent from the caller's row here; the
            # action injects it before the bound INSERT. Every other
            # non-nullable column is still required.
            if col_spec.name == entry.pk_column and entry.is_surrogate_pk():
                continue
            raise InputError(f"missing required column {col_spec.name}")
    return out


async def next_surrogate_pk(
    db: AsyncSession, entry: RegistryEntry, registry: TableRegistry
) -> int:
    """Assign the next surrogate primary-key value for a `surrogate_seq` table.

    Strategy: a transaction-scoped Postgres advisory lock keyed on the table
    serializes concurrent inserts, then `max(pk)+1`. The lock auto-releases at
    commit/rollback, so the caller MUST run this and the INSERT in the same
    transaction. `max+1` (rather than a dedicated SEQUENCE) keeps numbering
    continuous with the `1..N` values the registration backfill wrote, with no
    sequence object to keep in sync.
    """
    if not entry.is_surrogate_pk():
        raise InputError(
            f"next_surrogate_pk called on non-surrogate table {entry.internal_name!r}"
        )
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"data.{entry.internal_name}:pk"},
    )
    sa_table = registry.reflect_table(entry)
    pk_col = sa_table.c[entry.pk_column]
    current_max = (
        await db.execute(select(func.coalesce(func.max(pk_col), 0)))
    ).scalar_one()
    return int(current_max) + 1


def build_insert(
    entry: RegistryEntry, registry: TableRegistry, data: dict[str, Any]
) -> Insert:
    coerced = validate_row(entry, data, mode="insert")
    # data.* tables created by sync-ingester carry an internal _row_hash column
    # with NOT NULL and no default. Compute it here so ai-engine inserts
    # satisfy the constraint; the value matches what sync-ingester would
    # produce on a re-ingest, so it's a no-op upsert from the differ's POV.
    row_hash = compute_row_hash(coerced, entry)
    coerced_with_hash = {**coerced, "_row_hash": row_hash}
    sa_table = registry.reflect_table(entry)
    return insert(sa_table).values(**coerced_with_hash)


def build_update(
    entry: RegistryEntry,
    registry: TableRegistry,
    pk_value: Any,
    changes: dict[str, Any],
) -> Update:
    if not changes:
        raise InputError("no changes provided for update")
    if entry.pk_column in changes:
        raise InputError(f"cannot update pk column {entry.pk_column!r}")
    coerced = validate_row(entry, changes, mode="update")
    pk_spec = validate_column(entry, entry.pk_column)
    pk_coerced = coerce_value(pk_spec, pk_value)
    sa_table = registry.reflect_table(entry)
    return (
        update(sa_table)
        .where(sa_table.c[entry.pk_column] == pk_coerced)
        .values(**coerced)
    )


def build_delete(
    entry: RegistryEntry, registry: TableRegistry, pk_value: Any
) -> Delete:
    pk_spec = validate_column(entry, entry.pk_column)
    pk_coerced = coerce_value(pk_spec, pk_value)
    sa_table = registry.reflect_table(entry)
    return delete(sa_table).where(sa_table.c[entry.pk_column] == pk_coerced)
