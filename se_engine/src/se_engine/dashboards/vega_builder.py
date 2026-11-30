"""PlotlyChartSpec + rows → a Vega-Lite spec ready for vegaEmbed().

`compile_chart` maps every abstract chart kind (the closed enum the LLM used
before raw `vega_spec` blocks existed) onto the Vega-Lite grammar, so all
stored dashboards upgrade in place. `finalize` is the single seam where DATA
enters ANY spec — compiled or LLM-authored: it injects the secure_query rows
as inline values, stamps the platform theme config, and sets responsive
sizing. LLM fragments never carry data or config (see `vega_guard`).

Derived metrics stay in `plotly_builder.apply_derived` (pure-Python, renderer
calls it before this module sees the rows).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from .schemas import ALLOWED_LAYOUT_KEYS, PlotlyChartSpec

VL_SCHEMA = "https://vega.github.io/schema/vega-lite/v6.json"

# Cool Mist, ported from the Plotly template. Platform-owned: injected into
# every spec at finalize; authored fragments cannot carry their own config.
COOL_MIST_CONFIG: dict[str, Any] = {
    "background": "transparent",
    "font": "'IBM Plex Sans', system-ui, sans-serif",
    "range": {
        "category": ["#4f7fb0", "#3f9096", "#4f9a72", "#8f78ad", "#9a8a52", "#ab7d6b"],
        "heatmap": ["#eef4f7", "#9fb8c8", "#4f7fb0"],
        "ramp": ["#eef4f7", "#9fb8c8", "#4f7fb0"],
    },
    "axis": {
        "gridColor": "#eef3f6",
        "domainColor": "#e4ecf1",
        "tickColor": "#e4ecf1",
        "labelFont": "'IBM Plex Mono', monospace",
        "labelFontSize": 10,
        "labelColor": "#6b8a9e",
        "titleFont": "'IBM Plex Sans', sans-serif",
        "titleFontSize": 11,
        "titleColor": "#6b8a9e",
        "titleFontWeight": 500,
    },
    "legend": {
        "labelFont": "'IBM Plex Sans', sans-serif",
        "labelFontSize": 11,
        "labelColor": "#3a5261",
        "titleFont": "'IBM Plex Sans', sans-serif",
        "titleColor": "#6b8a9e",
    },
    "title": {
        "font": "'Newsreader', Georgia, serif",
        "fontSize": 16,
        "fontWeight": 500,
        "color": "#2b3c46",
        "anchor": "start",
    },
    "view": {"stroke": "transparent"},
    "bar": {"cornerRadiusEnd": 2},
    "line": {"strokeWidth": 2.2},
    "point": {"filled": True, "size": 55},
    "arc": {"innerRadius": 0},
}


def finalize(vl: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Inject data + theme into a compiled or guard-validated authored spec.
    This is the ONLY place a dashboard vega-lite spec acquires data."""
    out = dict(vl)
    out["$schema"] = VL_SCHEMA
    out["data"] = {"values": rows}
    out["config"] = COOL_MIST_CONFIG
    if _is_unit_or_layer(out):
        out.setdefault("width", "container")
        out.setdefault("height", 300)
    return out


def _is_unit_or_layer(vl: dict[str, Any]) -> bool:
    """width:'container' is only valid on unit and layer specs — never on
    concat/facet/repeat composites (vega-lite sizes those per sub-view)."""
    return not any(
        k in vl for k in ("facet", "repeat", "hconcat", "vconcat", "concat")
    )


def compile_chart(spec: PlotlyChartSpec, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Map an abstract chart spec onto Vega-Lite. Rows are needed only to
    infer encoding types (temporal/quantitative/nominal); data itself is
    injected later by `finalize`."""
    layout = {k: v for k, v in spec.layout.items() if k in ALLOWED_LAYOUT_KEYS}
    kind = spec.chart_kind

    if not rows:
        return {"mark": {"type": "bar"}, "title": layout.get("title", "(no data)")}

    if kind == "pie":
        vl = _pie(spec, rows)
    elif kind == "heatmap":
        vl = _heatmap(spec, rows)
    elif kind == "box":
        vl = _box(spec, rows)
    elif kind == "combo":
        vl = _combo(spec, rows)
    elif kind == "histogram":
        vl = _histogram(spec, rows)
    elif kind in ("stacked", "stacked100"):
        vl = _xy(spec, rows, mark="bar", stack=("normalize" if kind == "stacked100" else "zero"))
    elif kind == "bar":
        vl = _xy(spec, rows, mark="bar", stack=None)
    elif kind == "line":
        vl = _xy(spec, rows, mark={"type": "line", "point": True}, stack=None)
    elif kind == "area":
        vl = _xy(spec, rows, mark="area", stack=None)
    else:  # scatter
        vl = _xy(spec, rows, mark="point", stack=None)

    return _apply_layout(vl, spec, layout)


# ────────── kind builders ──────────


def _xy(
    spec: PlotlyChartSpec,
    rows: list[dict[str, Any]],
    mark: Any,
    stack: str | None,
) -> dict[str, Any]:
    """bar / line / area / scatter / stacked / stacked100, single- or multi-y,
    optionally color-grouped."""
    x_type = _field_type(rows, spec.x)
    y_cols = [spec.y] if isinstance(spec.y, str) else list(spec.y)

    enc: dict[str, Any] = {"x": {"field": spec.x, "type": x_type, "sort": None}}
    vl: dict[str, Any] = {"mark": mark, "encoding": enc}
    is_bar = mark == "bar"
    is_area = mark == "area" or (isinstance(mark, dict) and mark.get("type") == "area")

    if len(y_cols) > 1:
        # Multi-y → long form via a fold transform; series drives color.
        vl["transform"] = [{"fold": y_cols, "as": ["series", "value"]}]
        enc["y"] = {"field": "value", "type": "quantitative"}
        enc["color"] = {"field": "series", "type": "nominal", "title": None}
        if stack is None:
            if is_bar:
                # Plotly-parity grouped bars: vega-lite stacks colored bars by
                # DEFAULT, so unstacked must be explicit + offset per series.
                enc["y"]["stack"] = None
                enc["xOffset"] = {"field": "series"}
            elif is_area:
                # Unstacked areas overlap — explicit stack off + transparency,
                # or the later series fully hide the earlier ones.
                enc["y"]["stack"] = None
                vl["mark"] = {"type": "area", "opacity": 0.55, "line": True}
    else:
        enc["y"] = {"field": y_cols[0], "type": "quantitative"}
        if spec.color and spec.color != spec.x:
            enc["color"] = {"field": spec.color, "type": "nominal"}
            if stack is None and (is_bar or is_area):
                enc["y"]["stack"] = None  # same vega-lite default-stacking trap
            if stack is None and is_bar:
                # Plotly-parity: colored non-stacked bars render side-by-side.
                enc["xOffset"] = {"field": spec.color}

    if "xOffset" in enc and enc["x"]["type"] != "nominal":
        # vega-lite silently DROPS xOffset on continuous (quantitative or
        # temporal) x scales, collapsing grouped bars onto each other — a
        # grouped bar chart implies a discrete category axis.
        enc["x"]["type"] = "ordinal"

    if stack is not None:
        enc["y"]["stack"] = stack
        if stack == "normalize":
            enc["y"]["axis"] = {"format": ".0%"}
        if "color" not in enc:
            # A stack of one series is legal; keep the encoding explicit.
            enc["color"] = {"field": spec.x, "type": "nominal", "legend": None}

    enc["tooltip"] = _tooltips(enc)
    return vl


def _pie(spec: PlotlyChartSpec, rows: list[dict[str, Any]]) -> dict[str, Any]:
    y_col = spec.y if isinstance(spec.y, str) else spec.y[0]
    return {
        "mark": {"type": "arc", "outerRadius": 110},
        "encoding": {
            "theta": {"field": y_col, "type": "quantitative"},
            "color": {"field": spec.x, "type": "nominal"},
            "tooltip": [
                {"field": spec.x, "type": "nominal"},
                {"field": y_col, "type": "quantitative"},
            ],
        },
    }


def _heatmap(spec: PlotlyChartSpec, rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(spec.y, str):
        raise ValueError("heatmap requires a single y column")
    if not spec.color:
        raise ValueError("heatmap requires 'color' to name the z/value column")
    return {
        "mark": "rect",
        "encoding": {
            "x": {"field": spec.x, "type": "nominal", "sort": None},
            "y": {"field": spec.y, "type": "nominal", "sort": None},
            "color": {"field": spec.color, "type": "quantitative"},
            "tooltip": [
                {"field": spec.x, "type": "nominal"},
                {"field": spec.y, "type": "nominal"},
                {"field": spec.color, "type": "quantitative"},
            ],
        },
    }


def _box(spec: PlotlyChartSpec, rows: list[dict[str, Any]]) -> dict[str, Any]:
    y_col = spec.y if isinstance(spec.y, str) else spec.y[0]
    return {
        "mark": {"type": "boxplot", "extent": 1.5},
        "encoding": {
            "x": {"field": spec.x, "type": "nominal", "sort": None},
            "y": {"field": y_col, "type": "quantitative"},
            "color": {"field": spec.x, "type": "nominal", "legend": None},
        },
    }


def _combo(spec: PlotlyChartSpec, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """First y column as bars, the rest as lines, shared x."""
    y_cols = [spec.y] if isinstance(spec.y, str) else list(spec.y)
    x_type = _field_type(rows, spec.x)
    x_enc = {"field": spec.x, "type": x_type, "sort": None}
    layers: list[dict[str, Any]] = [
        {
            "mark": "bar",
            "encoding": {
                "x": x_enc,
                "y": {"field": y_cols[0], "type": "quantitative", "title": y_cols[0]},
                "tooltip": [x_enc, {"field": y_cols[0], "type": "quantitative"}],
            },
        }
    ]
    for y in y_cols[1:]:
        layers.append(
            {
                "mark": {"type": "line", "point": True, "color": "#ab7d6b"},
                "encoding": {
                    "x": x_enc,
                    "y": {"field": y, "type": "quantitative", "title": None},
                    "tooltip": [x_enc, {"field": y, "type": "quantitative"}],
                },
            }
        )
    return {"layer": layers, "resolve": {"scale": {"y": "shared"}}}


def _histogram(spec: PlotlyChartSpec, rows: list[dict[str, Any]]) -> dict[str, Any]:
    x_type = _field_type(rows, spec.x)
    if x_type != "quantitative":
        # Plotly histograms over string/temporal columns render category
        # counts; binning is only meaningful on a numeric axis.
        return {
            "mark": "bar",
            "encoding": {
                "x": {"field": spec.x, "type": "nominal", "sort": None},
                "y": {"aggregate": "count", "type": "quantitative"},
                "tooltip": [
                    {"field": spec.x, "type": "nominal"},
                    {"aggregate": "count", "type": "quantitative"},
                ],
            },
        }
    return {
        "mark": "bar",
        "encoding": {
            "x": {"field": spec.x, "type": "quantitative", "bin": True},
            "y": {"aggregate": "count", "type": "quantitative"},
            "tooltip": [{"aggregate": "count", "type": "quantitative"}],
        },
    }


# ────────── helpers ──────────


def _apply_layout(
    vl: dict[str, Any], spec: PlotlyChartSpec, layout: dict[str, Any]
) -> dict[str, Any]:
    if layout.get("title"):
        vl["title"] = layout["title"]
    if isinstance(layout.get("height"), (int, float)):
        vl["height"] = layout["height"]
    if isinstance(layout.get("width"), (int, float)):
        vl["width"] = layout["width"]
    enc = vl.get("encoding")
    if isinstance(enc, dict):
        if layout.get("xaxis_title") and "x" in enc:
            enc["x"]["title"] = layout["xaxis_title"]
        if layout.get("yaxis_title") and "y" in enc:
            enc["y"]["title"] = layout["yaxis_title"]
        if layout.get("showlegend") is False and "color" in enc:
            enc["color"]["legend"] = None
    return vl


def _tooltips(enc: dict[str, Any]) -> list[dict[str, Any]]:
    tips = []
    for channel in ("x", "y", "color", "xOffset"):
        e = enc.get(channel)
        if isinstance(e, dict) and "field" in e:
            tip = {"field": e["field"], "type": e.get("type", "nominal")}
            if tip not in tips:
                tips.append(tip)
    return tips


def _field_type(rows: list[dict[str, Any]], column: str) -> str:
    """Infer the Vega-Lite encoding type from the first non-null value.
    Rows are already JSON-able (dates arrive as ISO strings)."""
    for r in rows:
        v = r.get(column)
        if v is None:
            continue
        if isinstance(v, bool):
            return "nominal"
        if isinstance(v, (int, float)):
            return "quantitative"
        if isinstance(v, (date, datetime)):
            return "temporal"
        if isinstance(v, str):
            if _looks_temporal(v):
                return "temporal"
            return "nominal"
        return "nominal"
    return "nominal"


def _looks_temporal(v: str) -> bool:
    if len(v) < 8 or not v[:4].isdigit():
        return False
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False
