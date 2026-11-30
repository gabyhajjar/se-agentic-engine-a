"""SELECT and aggregate builders. SQLAlchemy Core; bound parameters."""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, Select, func, select

from .errors import InputError
from .registry import RegistryEntry, TableRegistry
from .schemas import (
    MAX_FILTERS,
    MAX_GROUP_BY,
    MAX_IN_VALUES,
    MAX_LIMIT,
    AggregateInput,
    Filter,
    QueryTableInput,
)
from .validators import coerce_value, validate_column


def _sa_col(entry: RegistryEntry, registry: TableRegistry, column: str):  # type: ignore[no-untyped-def]
    """Return the SQLAlchemy Column for a validated column name."""
    sa_table = registry.reflect_table(entry)
    return sa_table.c[column]


def build_filter(
    entry: RegistryEntry, registry: TableRegistry, f: Filter
) -> ColumnElement:
    spec = validate_column(entry, f.column)
    sa_col = _sa_col(entry, registry, f.column)

    if f.op in ("is_null", "is_not_null"):
        return sa_col.is_(None) if f.op == "is_null" else sa_col.is_not(None)

    if f.op in ("in", "not_in"):
        if not isinstance(f.value, list):
            raise InputError(f"{f.op!r} requires a list value")
        if not f.value:
            raise InputError(f"{f.op!r} requires at least one value")
        if len(f.value) > MAX_IN_VALUES:
            raise InputError(f"{f.op!r} accepts at most {MAX_IN_VALUES} values")
        coerced = [coerce_value(spec, v) for v in f.value]
        return sa_col.in_(coerced) if f.op == "in" else sa_col.notin_(coerced)

    if f.value is None:
        raise InputError(f"op {f.op!r} requires a non-null value")

    v = coerce_value(spec, f.value)

    if f.op == "like":
        if not isinstance(v, str):
            raise InputError("'like' requires a string value")
        return sa_col.like(v)

    # Lazy dispatch: building all six expressions eagerly evaluates range
    # comparators (<, <=, >, >=) even for an "eq" filter, and SQLAlchemy
    # rejects those against True/False/None values — an eq filter on a
    # BOOLEAN column (e.g. communities.active) would raise ArgumentError
    # while the dict was being built.
    return {
        "eq": lambda: sa_col == v,
        "ne": lambda: sa_col != v,
        "lt": lambda: sa_col < v,
        "lte": lambda: sa_col <= v,
        "gt": lambda: sa_col > v,
        "gte": lambda: sa_col >= v,
    }[f.op]()


def build_select(input: QueryTableInput, registry: TableRegistry) -> Select:
    if len(input.filters) > MAX_FILTERS:
        raise InputError(f"too many filters (>{MAX_FILTERS})")
    entry = registry.get(input.table)
    sa_table = registry.reflect_table(entry)

    if input.select:
        for c in input.select:
            validate_column(entry, c)
        cols = [sa_table.c[c] for c in input.select]
    else:
        # Default: every registered (non-internal) column, in registry order.
        cols = [sa_table.c[c.name] for c in entry.columns]

    stmt = select(*cols).select_from(sa_table)
    if getattr(input, "distinct", False):
        stmt = stmt.distinct()
    for f in input.filters:
        stmt = stmt.where(build_filter(entry, registry, f))
    for s in input.sort:
        validate_column(entry, s.column)
        sa_c = sa_table.c[s.column]
        stmt = stmt.order_by(sa_c.asc() if s.dir == "asc" else sa_c.desc())
    stmt = stmt.limit(min(input.limit, MAX_LIMIT))
    return stmt


def _build_metric_expr(
    entry: RegistryEntry, registry: TableRegistry, metric  # type: ignore[no-untyped-def]
):
    if metric.agg == "count" and metric.column == "*":
        return func.count()
    spec = validate_column(entry, metric.column)
    sa_col = _sa_col(entry, registry, metric.column)
    if metric.agg in ("sum", "avg") and spec.sql_type not in ("BIGINT", "NUMERIC"):
        raise InputError(
            f"agg {metric.agg} requires a numeric column; "
            f"{metric.column} is {spec.sql_type}"
        )
    return {
        "count": func.count,
        "sum": func.sum,
        "avg": func.avg,
        "min": func.min,
        "max": func.max,
    }[metric.agg](sa_col)


def _apply_op_to_expr(expr: ColumnElement, f: Filter, registry: TableRegistry):  # type: ignore[no-untyped-def]
    """Used by HAVING when the filter references a metric alias."""
    if f.op in ("is_null", "is_not_null"):
        return expr.is_(None) if f.op == "is_null" else expr.is_not(None)
    if f.op == "in":
        if not isinstance(f.value, list):
            raise InputError("'in' requires a list value")
        return expr.in_(f.value)
    if f.value is None:
        raise InputError(f"op {f.op!r} requires a non-null value")
    return {
        "eq": expr == f.value,
        "ne": expr != f.value,
        "lt": expr < f.value,
        "lte": expr <= f.value,
        "gt": expr > f.value,
        "gte": expr >= f.value,
    }[f.op]


def build_aggregate(input: AggregateInput, registry: TableRegistry) -> Select:
    entry = registry.get(input.table)
    sa_table = registry.reflect_table(entry)

    if len(input.group_by) > MAX_GROUP_BY:
        raise InputError(f"too many group_by (>{MAX_GROUP_BY})")
    if not input.metrics:
        raise InputError("at least one metric required")
    if len(input.filters) > MAX_FILTERS:
        raise InputError(f"too many filters (>{MAX_FILTERS})")

    group_cols: list[ColumnElement] = []
    for c in input.group_by:
        validate_column(entry, c)
        group_cols.append(sa_table.c[c])

    select_exprs: list[ColumnElement] = list(group_cols)
    metric_aliases: dict[str, ColumnElement] = {}
    for m in input.metrics:
        expr = _build_metric_expr(entry, registry, m)
        alias = m.alias or f"{m.agg}_{m.column}"
        select_exprs.append(expr.label(alias))
        metric_aliases[alias] = expr

    stmt = select(*select_exprs).select_from(sa_table)
    for f in input.filters:
        stmt = stmt.where(build_filter(entry, registry, f))
    if group_cols:
        stmt = stmt.group_by(*group_cols)
    for f in input.having:
        if f.column in metric_aliases:
            stmt = stmt.having(_apply_op_to_expr(metric_aliases[f.column], f, registry))
        else:
            stmt = stmt.having(build_filter(entry, registry, f))
    for s in input.sort:
        if s.column in metric_aliases:
            expr = metric_aliases[s.column]
            stmt = stmt.order_by(expr.asc() if s.dir == "asc" else expr.desc())
        else:
            validate_column(entry, s.column)
            sa_c = sa_table.c[s.column]
            stmt = stmt.order_by(sa_c.asc() if s.dir == "asc" else sa_c.desc())
    stmt = stmt.limit(min(input.limit, MAX_LIMIT))
    return stmt


async def run(db, stmt: Select) -> list[dict[str, Any]]:  # type: ignore[no-untyped-def]
    """Convenience: execute and return list of dicts (column_name → value)."""
    result = await db.execute(stmt)
    rows = result.mappings().all()
    return [dict(r) for r in rows]
