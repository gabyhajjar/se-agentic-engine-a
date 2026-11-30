"""Per-sql_type coercion. Inputs come from openpyxl, so types are loose
(str / int / float / datetime / bool / None)."""

from __future__ import annotations

from datetime import date, datetime, tzinfo
from decimal import Decimal, InvalidOperation
from typing import Any

from .errors import CoercionError
from .schemas import ColumnSpec, CoercedRow, RowError


def coerce_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, datetime):
        # Most spreadsheets render datetimes as their isoformat in TEXT columns.
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def coerce_bigint(v: Any) -> int:
    if v is None:
        raise CoercionError("BIGINT does not accept None")
    if isinstance(v, bool):
        raise CoercionError("BIGINT does not accept boolean")
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float):
        if not v.is_integer():
            raise CoercionError(f"BIGINT does not accept fractional {v}")
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            raise CoercionError("BIGINT does not accept empty string")
        try:
            return int(s)
        except ValueError as e:
            raise CoercionError(f"BIGINT cannot parse {v!r}") from e
    raise CoercionError(f"BIGINT cannot accept {type(v).__name__}")


def coerce_numeric(v: Any) -> Decimal:
    if v is None:
        raise CoercionError("NUMERIC does not accept None")
    if isinstance(v, bool):
        raise CoercionError("NUMERIC does not accept boolean")
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    if isinstance(v, str):
        s = v.strip()
        if not s:
            raise CoercionError("NUMERIC does not accept empty string")
        try:
            return Decimal(s)
        except InvalidOperation as e:
            raise CoercionError(f"NUMERIC cannot parse {v!r}") from e
    raise CoercionError(f"NUMERIC cannot accept {type(v).__name__}")


_TRUE_STRS = {"true", "t", "yes", "y", "1"}
_FALSE_STRS = {"false", "f", "no", "n", "0"}


def coerce_boolean(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        if v in (0, 1):
            return bool(v)
        raise CoercionError(f"BOOLEAN does not accept int {v}")
    if isinstance(v, str):
        s = v.strip().lower()
        if s in _TRUE_STRS:
            return True
        if s in _FALSE_STRS:
            return False
        raise CoercionError(f"BOOLEAN cannot parse {v!r}")
    raise CoercionError(f"BOOLEAN cannot accept {type(v).__name__}")


def coerce_date(v: Any) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        s = v.strip()
        if not s:
            raise CoercionError("DATE does not accept empty string")
        try:
            return date.fromisoformat(s)
        except ValueError:
            # Common US-format fallback: M/D/YYYY
            try:
                m, d, y = (int(p) for p in s.split("/"))
                return date(y if y > 99 else 2000 + y, m, d)
            except (ValueError, TypeError):
                raise CoercionError(f"DATE cannot parse {v!r}") from None
    raise CoercionError(f"DATE cannot accept {type(v).__name__}")


def coerce_timestamptz(v: Any, tz: tzinfo) -> datetime:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=tz)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=tz)
    if isinstance(v, str):
        s = v.strip().replace("Z", "+00:00")
        if not s:
            raise CoercionError("TIMESTAMPTZ does not accept empty string")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError as e:
            raise CoercionError(f"TIMESTAMPTZ cannot parse {v!r}") from e
        return dt if dt.tzinfo else dt.replace(tzinfo=tz)
    raise CoercionError(f"TIMESTAMPTZ cannot accept {type(v).__name__}")


_COERCERS = {
    "TEXT": lambda v, tz: coerce_text(v),
    "BIGINT": lambda v, tz: coerce_bigint(v),
    "NUMERIC": lambda v, tz: coerce_numeric(v),
    "BOOLEAN": lambda v, tz: coerce_boolean(v),
    "DATE": lambda v, tz: coerce_date(v),
    "TIMESTAMPTZ": lambda v, tz: coerce_timestamptz(v, tz),
}


def coerce_cell(spec: ColumnSpec, value: Any, tz: tzinfo) -> Any:
    """Coerce a single cell value. Nullable columns accept None (returned as None).
    Non-nullable columns reject None."""
    if value is None or (isinstance(value, str) and value == "" and spec.sql_type != "TEXT"):
        if spec.nullable:
            return None
        raise CoercionError(f"column {spec.name}: non-null required, got None")
    fn = _COERCERS.get(spec.sql_type)
    if fn is None:
        raise CoercionError(f"unsupported sql_type {spec.sql_type!r}")
    return fn(value, tz)


def coerce_row(
    source_row: int,
    raw: dict[str, Any],
    columns: list[ColumnSpec],
    tz: tzinfo,
) -> tuple[CoercedRow, list[RowError]]:
    """Coerce one row. Returns ``(CoercedRow, errors)``. On the first error in
    a non-nullable column, the row is marked invalid (caller decides whether
    to keep the partial coerced dict). For nullable columns, errors are
    collected but the column is set to None so the row can still be inserted."""
    errors: list[RowError] = []
    coerced: dict[str, Any] = {}
    for col in columns:
        v = raw.get(col.name)
        try:
            coerced[col.name] = coerce_cell(col, v, tz)
        except CoercionError as e:
            errors.append(
                RowError(
                    source_row=source_row,
                    column=col.name,
                    value_repr=repr(v),
                    message=str(e),
                )
            )
            coerced[col.name] = None
    return CoercedRow(source_row=source_row, values=coerced), errors
