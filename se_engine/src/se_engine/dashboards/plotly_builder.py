"""PlotlyChartSpec + rows → JSON figure ready for Plotly.newPlot().

Single-trace, color-grouped multi-trace, and the richer P4 kinds
(stacked / 100%-stacked / heatmap / box / combo) are all supported.
The returned dict mirrors the plotly.js JSON contract: `{"data": [...], "layout": {...}}`.

Derived metrics (ratio / running_total / delta / percent_of_total) are computed
IN PYTHON over the fetched rows — no SQL expressions, so secure_query stays
closed-set.
"""

from __future__ import annotations

from typing import Any, Iterable

from .schemas import ALLOWED_LAYOUT_KEYS, DerivedColumn, PlotlyChartSpec


_PLOTLY_TRACE_TYPE = {
    "bar": "bar",
    "line": "scatter",
    "pie": "pie",
    "scatter": "scatter",
    "area": "scatter",
    "histogram": "histogram",
}


def build_chart(spec: PlotlyChartSpec, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a Plotly figure dict from the spec and the query result rows.

    Raises ValueError if the spec references columns that aren't in the result.
    """
    rows = apply_derived(rows, spec.derived)

    if not rows:
        return _empty_figure(spec)

    layout = {k: v for k, v in spec.layout.items() if k in ALLOWED_LAYOUT_KEYS}
    layout.setdefault("xaxis_title", spec.x)
    if isinstance(spec.y, str):
        layout.setdefault("yaxis_title", spec.y)

    kind = spec.chart_kind
    if kind == "pie":
        return _build_pie(spec, rows, layout)
    if kind == "heatmap":
        return _build_heatmap(spec, rows, layout)
    if kind == "box":
        return _build_box(spec, rows, layout)
    if kind == "combo":
        return _build_combo(spec, rows, layout)
    if kind in ("stacked", "stacked100"):
        return _build_stacked(spec, rows, layout, normalize=(kind == "stacked100"))

    # Default kinds: bar / line / scatter / area / histogram.
    trace_type = _PLOTLY_TRACE_TYPE[kind]

    # Color-grouped: split rows by spec.color, one trace per group.
    if spec.color and spec.color != spec.x and isinstance(spec.y, str):
        _require_columns(rows[0], [spec.x, spec.y, spec.color])
        groups: dict[Any, list[dict[str, Any]]] = {}
        for r in rows:
            groups.setdefault(r.get(spec.color), []).append(r)
        traces = [_trace_for(trace_type, spec, group, name) for name, group in groups.items()]
        return {"data": traces, "layout": _layout(spec, layout)}

    # Single trace, possibly multi-y.
    y_cols = [spec.y] if isinstance(spec.y, str) else spec.y
    _require_columns(rows[0], [spec.x] + y_cols)
    traces = [_trace_for(trace_type, spec, rows, y_name=y) for y in y_cols]
    if len(traces) == 1:
        traces[0].pop("name", None)
    return {"data": traces, "layout": _layout(spec, layout)}


# ────────── derived metrics (Python-side, no SQL) ──────────


def apply_derived(
    rows: list[dict[str, Any]], derived: list[DerivedColumn]
) -> list[dict[str, Any]]:
    """Append derived columns computed over the fetched rows (in row order)."""
    if not derived:
        return rows
    out = [dict(r) for r in rows]
    for d in derived:
        if d.kind == "running_total":
            acc = 0.0
            for r in out:
                acc += _num(r.get(d.of))
                r[d.name] = acc
        elif d.kind == "delta":
            prev: float | None = None
            for r in out:
                cur = _num(r.get(d.of))
                r[d.name] = (cur - prev) if prev is not None else 0.0
                prev = cur
        elif d.kind == "ratio":
            for r in out:
                den = _num(r.get(d.over)) if d.over else 0.0
                r[d.name] = (_num(r.get(d.of)) / den) if den else None
        elif d.kind == "percent_of_total":
            total = sum(_num(r.get(d.of)) for r in out)
            for r in out:
                r[d.name] = (_num(r.get(d.of)) / total * 100.0) if total else None
    return out


# ────────── richer kinds ──────────


def _build_pie(
    spec: PlotlyChartSpec, rows: list[dict[str, Any]], layout: dict[str, Any]
) -> dict[str, Any]:
    y_col = spec.y if isinstance(spec.y, str) else spec.y[0]
    _require_columns(rows[0], [spec.x, y_col])
    return {
        "data": [
            {
                "type": "pie",
                "labels": [r.get(spec.x) for r in rows],
                "values": [r.get(y_col) for r in rows],
            }
        ],
        "layout": _layout(spec, layout),
    }


def _build_stacked(
    spec: PlotlyChartSpec,
    rows: list[dict[str, Any]],
    layout: dict[str, Any],
    normalize: bool,
) -> dict[str, Any]:
    """Stacked (and 100%-stacked) bar chart. Series come from a color column
    (one stack member per group) or from multiple y columns."""
    if spec.color and spec.color != spec.x and isinstance(spec.y, str):
        _require_columns(rows[0], [spec.x, spec.y, spec.color])
        x_values = _ordered_unique(r.get(spec.x) for r in rows)
        grouped: dict[Any, dict[Any, Any]] = {}
        for r in rows:
            grouped.setdefault(r.get(spec.color), {})[r.get(spec.x)] = r.get(spec.y)
        series = {
            str(g): [vals.get(x, 0) for x in x_values] for g, vals in grouped.items()
        }
    else:
        y_cols = [spec.y] if isinstance(spec.y, str) else list(spec.y)
        _require_columns(rows[0], [spec.x] + y_cols)
        x_values = [r.get(spec.x) for r in rows]
        series = {y: [r.get(y) for r in rows] for y in y_cols}

    if normalize:
        n = len(x_values)
        totals = [0.0] * n
        for vals in series.values():
            for i in range(n):
                totals[i] += _num(vals[i])
        series = {
            name: [
                (_num(vals[i]) / totals[i] * 100.0 if totals[i] else 0.0)
                for i in range(n)
            ]
            for name, vals in series.items()
        }
        layout.setdefault("yaxis_title", "% of total")

    traces = [
        {"type": "bar", "x": x_values, "y": vals, "name": str(name)}
        for name, vals in series.items()
    ]
    layout["barmode"] = "stack"
    return {"data": traces, "layout": _layout(spec, layout)}


def _build_heatmap(
    spec: PlotlyChartSpec, rows: list[dict[str, Any]], layout: dict[str, Any]
) -> dict[str, Any]:
    """Heatmap: x = x-axis category, y = y-axis category, color = z/value column."""
    if not isinstance(spec.y, str):
        raise ValueError("heatmap requires a single y column")
    z_col = spec.color
    if not z_col:
        raise ValueError("heatmap requires 'color' to name the z/value column")
    _require_columns(rows[0], [spec.x, spec.y, z_col])
    xs = _ordered_unique(r.get(spec.x) for r in rows)
    ys = _ordered_unique(r.get(spec.y) for r in rows)
    cell = {(r.get(spec.x), r.get(spec.y)): r.get(z_col) for r in rows}
    z = [[_numn(cell.get((x, y))) for x in xs] for y in ys]
    return {
        "data": [{"type": "heatmap", "x": xs, "y": ys, "z": z}],
        "layout": _layout(spec, layout),
    }


def _build_box(
    spec: PlotlyChartSpec, rows: list[dict[str, Any]], layout: dict[str, Any]
) -> dict[str, Any]:
    """Box plot: one box per x-category over the y value column."""
    y_col = spec.y if isinstance(spec.y, str) else spec.y[0]
    _require_columns(rows[0], [spec.x, y_col])
    grouped: dict[Any, list[Any]] = {}
    for r in rows:
        grouped.setdefault(r.get(spec.x), []).append(r.get(y_col))
    traces = [{"type": "box", "y": vals, "name": str(g)} for g, vals in grouped.items()]
    return {"data": traces, "layout": _layout(spec, layout)}


def _build_combo(
    spec: PlotlyChartSpec, rows: list[dict[str, Any]], layout: dict[str, Any]
) -> dict[str, Any]:
    """Combo: first y column rendered as bars, remaining y columns as lines."""
    y_cols = [spec.y] if isinstance(spec.y, str) else list(spec.y)
    _require_columns(rows[0], [spec.x] + y_cols)
    x = [r.get(spec.x) for r in rows]
    traces: list[dict[str, Any]] = []
    for i, y in enumerate(y_cols):
        if i == 0:
            traces.append({"type": "bar", "x": x, "y": [r.get(y) for r in rows], "name": y})
        else:
            traces.append(
                {
                    "type": "scatter",
                    "mode": "lines+markers",
                    "x": x,
                    "y": [r.get(y) for r in rows],
                    "name": y,
                }
            )
    return {"data": traces, "layout": _layout(spec, layout)}


# ────────── helpers ──────────


def _trace_for(
    trace_type: str,
    spec: PlotlyChartSpec,
    rows: list[dict[str, Any]],
    name: Any = None,
    y_name: str | None = None,
) -> dict[str, Any]:
    if spec.chart_kind == "histogram":
        return {
            "type": "histogram",
            "x": [r.get(spec.x) for r in rows],
            "name": str(name) if name is not None else None,
        }

    y_col = y_name if y_name is not None else (spec.y if isinstance(spec.y, str) else spec.y[0])
    trace: dict[str, Any] = {
        "type": trace_type,
        "x": [r.get(spec.x) for r in rows],
        "y": [r.get(y_col) for r in rows],
        "name": str(name) if name is not None else y_col,
    }
    if spec.chart_kind == "line":
        trace["mode"] = "lines+markers"
    elif spec.chart_kind == "scatter":
        trace["mode"] = "markers"
    elif spec.chart_kind == "area":
        trace["mode"] = "lines"
        trace["fill"] = "tozeroy"
    return trace


def _layout(spec: PlotlyChartSpec, base: dict[str, Any]) -> dict[str, Any]:
    layout = dict(base)
    if spec.chart_kind == "bar" and "barmode" not in layout and spec.color:
        layout["barmode"] = "group"
    return layout


def _empty_figure(spec: PlotlyChartSpec) -> dict[str, Any]:
    layout = {k: v for k, v in spec.layout.items() if k in ALLOWED_LAYOUT_KEYS}
    layout["title"] = layout.get("title", "(no data)")
    return {"data": [], "layout": layout}


def _require_columns(sample: dict[str, Any], names: list[str]) -> None:
    missing = [n for n in names if n not in sample]
    if missing:
        raise ValueError(f"query result missing columns required by chart spec: {missing}")


def _ordered_unique(values: Iterable[Any]) -> list[Any]:
    seen: dict[Any, None] = {}
    for v in values:
        if v not in seen:
            seen[v] = None
    return list(seen.keys())


def _num(v: Any) -> float:
    if v is None or isinstance(v, str) and v == "":
        return 0.0
    if isinstance(v, bool):
        return float(v)
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _numn(v: Any) -> float | None:
    """Like _num but keeps None as None (heatmap gaps)."""
    if v is None:
        return None
    return _num(v)
