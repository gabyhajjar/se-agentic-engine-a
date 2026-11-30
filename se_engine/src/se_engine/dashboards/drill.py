"""Drill-through: from a clicked block value to the rows behind it.

The client sends ONLY a block id and clicked category values. Everything
else — table, columns, filters, the drill columns themselves — is rebuilt here
from the STORED, create-validated spec, then bound through secure_query on the
read-only role. No identifier or SQL fragment ever crosses the boundary; the
same invariant as dashboard params. Clicked values may only target the block's
own category columns (`drill_meta`'s ``columns``); anything else is rejected.

Aggregate blocks drill by dropping the aggregation: the raw-row query keeps
the block's filters and adds one equality filter per clicked group_by value.
`having` clauses are aggregate-level and cannot apply to raw rows, so they are
dropped — the drill shows the rows the aggregation STARTED from, which is the
honest answer to "what's behind this number".

DISCLOSURE (deliberate design, decided 2026-07-17): the drill projects ALL
registered columns of the block's table — not just the columns the chart
displays — and display-level shaping (`having`, sort, top-N limit) does not
bind it. Anyone entitled to view the dashboard (anonymous for public ones) can
read those full rows. The create_dashboard action description discloses this
to the author at creation time; do not "fix" the projection here without
revisiting that decision.

Temporal round-trip: vega-lite rewrites temporal fields to epoch-milliseconds
in the mark datum, so clicked values for DATE/TIMESTAMPTZ columns arrive as
digit strings the coercers reject. `normalize_drill_value` translates them
back to the ISO form secure_query coerces; the template also converts
client-side (via `drill_payload`'s ``value_kinds``) so the modal shows a
human-readable value.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from .schemas import DashboardBlock
from se_engine.secure_query import AggregateInput, Filter, QueryTableInput

# An epoch-milliseconds value is >= 12 digits for anything after ~1973; compact
# ISO dates ("20260701") are 8 digits, so the length gate keeps them apart.
_EPOCH_MS_MIN_DIGITS = 12

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class DrillError(ValueError):
    """Client-visible drill problem (bad block, non-drillable, missing value)."""


def drill_meta(block: DashboardBlock) -> dict[str, Any]:
    """What the template needs to wire click handlers: whether this block
    drills, the primary category column a bare click value filters, and the
    full set of category columns a click may pin (all group_by columns for
    aggregates, so the returned rows match the clicked segment exactly)."""
    disabled: dict[str, Any] = {"enabled": False, "column": None, "columns": []}
    spec = block.selected_spec()
    if spec is None or block.type == "text":
        return disabled
    query = spec.query
    if block.type == "metric":
        # A metric drills to the rows its aggregate counted — no click value.
        return {"enabled": True, "column": None, "columns": []}
    if block.type == "table":
        # Tables get client-side row detail; no server drill needed.
        return disabled
    # Histograms bin: the mark datum only carries bin bounds, never the raw x,
    # so a click can't produce a value (and eq on a bin bound would be wrong).
    if block.chart_spec is not None and block.chart_spec.chart_kind == "histogram":
        return disabled
    # Charts: categories come from group_by (aggregates) or the x column
    # (raw-row charts with an abstract spec).
    if isinstance(query, AggregateInput):
        if not query.group_by:
            return {"enabled": True, "column": None, "columns": []}
        # The charted x is the natural primary drill dimension when it is one
        # of the group_by columns; the remaining group_by columns let the
        # client pin the exact clicked segment (e.g. the color series).
        primary = query.group_by[0]
        if block.chart_spec is not None and block.chart_spec.x in query.group_by:
            primary = block.chart_spec.x
        return {"enabled": True, "column": primary, "columns": list(query.group_by)}
    if block.chart_spec is not None:
        return {
            "enabled": True,
            "column": block.chart_spec.x,
            "columns": [block.chart_spec.x],
        }
    # LLM vega block over a raw-row query: no unambiguous category column.
    return disabled


def drill_payload(
    block: DashboardBlock,
    entry: Any = None,
    rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """`drill_meta` enriched with registry knowledge for the template:

    * disables drill when a category column is not a registered column of the
      table (derived / Python-computed columns can't round-trip through
      secure_query — better no affordance than a 400 on click);
    * adds ``value_kinds`` so the client converts vega's epoch-ms datum values
      back to ISO for DATE/TIMESTAMPTZ columns (and for TEXT columns whose
      values are date-shaped, which vega also rewrites to epoch-ms).
    """
    meta = drill_meta(block)
    if not meta["enabled"] or entry is None:
        return meta
    registered = {c.name: c.sql_type for c in entry.columns}
    cols: list[str] = meta["columns"]
    if any(c not in registered for c in cols):
        return {"enabled": False, "column": None, "columns": []}
    kinds: dict[str, str] = {}
    for c in cols:
        t = registered[c]
        if t == "DATE":
            kinds[c] = "date"
        elif t == "TIMESTAMPTZ":
            kinds[c] = "datetime"
        elif t == "TEXT" and rows and _first_value_is_iso_date(rows, c):
            kinds[c] = "date"
    if kinds:
        meta = {**meta, "value_kinds": kinds}
    return meta


def _first_value_is_iso_date(rows: list[dict[str, Any]], column: str) -> bool:
    for r in rows:
        v = r.get(column)
        if v is None:
            continue
        return isinstance(v, str) and bool(_ISO_DATE_RE.match(v))
    return False


def normalize_drill_value(entry: Any, column: str, value: str) -> str:
    """Translate a vega epoch-milliseconds click value back to the ISO form
    secure_query coerces for DATE/TIMESTAMPTZ columns. Non-temporal columns
    and non-epoch-shaped values pass through untouched."""
    if entry is None:
        return value
    spec = next((c for c in entry.columns if c.name == column), None)
    if spec is None or spec.sql_type not in ("DATE", "TIMESTAMPTZ"):
        return value
    s = value.strip()
    digits = s[1:] if s.startswith("-") else s
    if not digits.isdigit() or len(digits) < _EPOCH_MS_MIN_DIGITS:
        return value
    dt = datetime.fromtimestamp(int(s) / 1000.0, tz=timezone.utc)
    return dt.date().isoformat() if spec.sql_type == "DATE" else dt.isoformat()


def build_drill_query(
    block: DashboardBlock,
    *,
    values: dict[str, str] | None,
    limit: int,
) -> QueryTableInput:
    """Rebuild the raw-row query for a block, optionally narrowed to the
    clicked category values (column → value; columns must be in the block's
    `drill_meta` columns). Raises DrillError for non-drillable shapes."""
    meta = drill_meta(block)
    if not meta["enabled"]:
        raise DrillError("this block does not support drill-through")

    spec = block.selected_spec()
    assert spec is not None  # enabled implies a spec
    query = spec.query

    filters: list[Filter] = list(query.filters)
    if values:
        allowed = set(meta["columns"])
        if not allowed:
            raise DrillError(
                "this block has no category column; call without a value"
            )
        unknown = sorted(set(values) - allowed)
        if unknown:
            raise DrillError(f"not drill columns of this block: {unknown}")
        for col in meta["columns"]:  # stored-spec order, deterministic
            if col in values:
                filters.append(Filter(column=col, op="eq", value=values[col]))

    return QueryTableInput(
        table=query.table,
        filters=filters,
        select=[],  # all registered columns — see DISCLOSURE in module docstring
        limit=limit,
    )
