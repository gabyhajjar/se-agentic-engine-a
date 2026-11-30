"""Identifier and value validation."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .errors import CoercionError, IdentifierError
from .registry import INTERNAL_COLUMN_SPECS, RegistryEntry, TableColumnSpec, parse_timestamptz


def validate_column(entry: RegistryEntry, column: str) -> TableColumnSpec:
    """Return the column spec if `column` is registered or is an internal column.
    Raises `IdentifierError` otherwise.
    """
    for c in entry.columns:
        if c.name == column:
            return c
    if column in INTERNAL_COLUMN_SPECS:
        return INTERNAL_COLUMN_SPECS[column]
    raise IdentifierError(f"unknown column {column!r} on table {entry.internal_name!r}")


def coerce_value(spec: TableColumnSpec, value: object) -> object:
    """Pure-Python coercion of a JSON-decoded value to the registered sql_type.

    Raises `CoercionError` if the value cannot be coerced.
    """
    if value is None:
        return None

    t = spec.sql_type
    try:
        if t == "TEXT":
            return str(value)
        if t == "BIGINT":
            if isinstance(value, bool):
                raise CoercionError(
                    f"column {spec.name}: BIGINT does not accept boolean"
                )
            if isinstance(value, int):
                return value
            if isinstance(value, float):
                if not value.is_integer():
                    raise CoercionError(
                        f"column {spec.name}: BIGINT does not accept fractional {value}"
                    )
                return int(value)
            if isinstance(value, str):
                return int(value)
            raise CoercionError(
                f"column {spec.name}: cannot coerce {type(value).__name__} to BIGINT"
            )
        if t == "NUMERIC":
            if isinstance(value, bool):
                raise CoercionError(
                    f"column {spec.name}: NUMERIC does not accept boolean"
                )
            if isinstance(value, (int, float)):
                return Decimal(str(value))
            if isinstance(value, str):
                return Decimal(value)
            raise CoercionError(
                f"column {spec.name}: cannot coerce {type(value).__name__} to NUMERIC"
            )
        if t == "BOOLEAN":
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                lower = value.strip().lower()
                if lower in {"true", "t", "1", "yes", "y"}:
                    return True
                if lower in {"false", "f", "0", "no", "n"}:
                    return False
            raise CoercionError(
                f"column {spec.name}: cannot coerce {value!r} to BOOLEAN"
            )
        if t == "DATE":
            if isinstance(value, datetime):
                return value.date()
            if isinstance(value, date):
                return value
            if isinstance(value, str):
                return date.fromisoformat(value)
            raise CoercionError(
                f"column {spec.name}: cannot coerce {type(value).__name__} to DATE"
            )
        if t == "TIMESTAMPTZ":
            return parse_timestamptz(value)
    except (ValueError, InvalidOperation) as e:
        raise CoercionError(f"column {spec.name}: {e}") from e

    raise CoercionError(f"column {spec.name}: unsupported sql_type {t!r}")
