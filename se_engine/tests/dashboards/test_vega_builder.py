"""vega_builder: every abstract chart kind compiles to a sane Vega-Lite spec."""

from __future__ import annotations

import pytest

from se_engine.dashboards.schemas import PlotlyChartSpec
from se_engine.dashboards.vega_builder import (
    COOL_MIST_CONFIG,
    VL_SCHEMA,
    compile_chart,
    finalize,
)
from se_engine.secure_query import AggregateInput, Metric

ROWS = [
    {"stage": "qualify", "sum_value": 100.0, "region": "north", "won": 3},
    {"stage": "propose", "sum_value": 250.0, "region": "south", "won": 5},
    {"stage": "negotiate", "sum_value": 80.0, "region": "north", "won": 1},
]

QUERY = AggregateInput(
    table="funnel",
    group_by=["stage"],
    metrics=[Metric(column="value", agg="sum", alias="sum_value")],
)


def _spec(kind: str, **kw) -> PlotlyChartSpec:
    base = dict(chart_kind=kind, query=QUERY, x="stage", y="sum_value")
    base.update(kw)
    return PlotlyChartSpec(**base)


@pytest.mark.parametrize("kind", ["bar", "line", "area", "scatter"])
def test_basic_xy_kinds(kind: str) -> None:
    vl = compile_chart(_spec(kind), ROWS)
    assert vl["encoding"]["x"]["field"] == "stage"
    assert vl["encoding"]["x"]["type"] == "nominal"
    assert vl["encoding"]["y"]["field"] == "sum_value"
    assert vl["encoding"]["y"]["type"] == "quantitative"
    assert vl["encoding"]["tooltip"]


def test_pie_maps_to_arc() -> None:
    vl = compile_chart(_spec("pie"), ROWS)
    assert vl["mark"]["type"] == "arc"
    assert vl["encoding"]["theta"]["field"] == "sum_value"
    assert vl["encoding"]["color"]["field"] == "stage"


def test_histogram_bins_numeric_x() -> None:
    vl = compile_chart(_spec("histogram", x="sum_value"), ROWS)
    assert vl["encoding"]["x"]["bin"] is True
    assert vl["encoding"]["y"]["aggregate"] == "count"


def test_histogram_over_text_x_counts_categories() -> None:
    # plotly rendered string-column histograms as category counts; binning a
    # nominal axis renders nothing, so the vega compile must not bin here
    vl = compile_chart(_spec("histogram", x="stage"), ROWS)
    assert vl["encoding"]["x"]["type"] == "nominal"
    assert "bin" not in vl["encoding"]["x"]
    assert vl["encoding"]["y"]["aggregate"] == "count"


def test_stacked_and_normalized() -> None:
    vl = compile_chart(_spec("stacked", color="region"), ROWS)
    assert vl["encoding"]["y"]["stack"] == "zero"
    assert vl["encoding"]["color"]["field"] == "region"
    vl100 = compile_chart(_spec("stacked100", color="region"), ROWS)
    assert vl100["encoding"]["y"]["stack"] == "normalize"
    assert vl100["encoding"]["y"]["axis"] == {"format": ".0%"}


def test_multi_y_bar_is_grouped_not_stacked() -> None:
    # vega-lite stacks colored bars by DEFAULT — the 'bar' kind must
    # explicitly disable stacking and offset the folded series side-by-side
    vl = compile_chart(_spec("bar", y=["sum_value", "won"]), ROWS)
    assert vl["transform"] == [{"fold": ["sum_value", "won"], "as": ["series", "value"]}]
    assert vl["encoding"]["y"]["stack"] is None
    assert vl["encoding"]["xOffset"] == {"field": "series"}


def test_multi_y_area_is_unstacked_and_translucent() -> None:
    vl = compile_chart(_spec("area", y=["sum_value", "won"]), ROWS)
    assert vl["encoding"]["y"]["stack"] is None
    assert vl["mark"]["opacity"] < 1


def test_single_y_colored_bar_is_grouped_not_stacked() -> None:
    vl = compile_chart(_spec("bar", color="region"), ROWS)
    assert vl["encoding"]["y"]["stack"] is None
    assert vl["encoding"]["xOffset"] == {"field": "region"}


def test_grouped_bar_coerces_continuous_x_to_ordinal() -> None:
    # vega-lite silently drops xOffset on continuous x scales — grouped bars
    # over a numeric category column would collapse onto each other
    rows = [
        {"fy": 2025, "sum_value": 10.0, "won": 2},
        {"fy": 2026, "sum_value": 20.0, "won": 4},
    ]
    vl = compile_chart(_spec("bar", x="fy", y=["sum_value", "won"]), rows)
    assert "xOffset" in vl["encoding"]
    assert vl["encoding"]["x"]["type"] == "ordinal"


def test_heatmap_requires_color_and_maps_to_rect() -> None:
    vl = compile_chart(_spec("heatmap", y="region", color="sum_value"), ROWS)
    assert vl["mark"] == "rect"
    assert vl["encoding"]["color"]["type"] == "quantitative"
    with pytest.raises(ValueError, match="requires 'color'"):
        compile_chart(_spec("heatmap", y="region", color=None), ROWS)


def test_box_and_combo() -> None:
    box = compile_chart(_spec("box"), ROWS)
    assert box["mark"]["type"] == "boxplot"
    combo = compile_chart(_spec("combo", y=["sum_value", "won"]), ROWS)
    assert "layer" in combo and len(combo["layer"]) == 2
    assert combo["layer"][0]["mark"] == "bar"


def test_multi_y_uses_fold_transform() -> None:
    vl = compile_chart(_spec("line", y=["sum_value", "won"]), ROWS)
    assert vl["transform"] == [{"fold": ["sum_value", "won"], "as": ["series", "value"]}]
    assert vl["encoding"]["color"]["field"] == "series"


def test_grouped_bar_gets_x_offset() -> None:
    vl = compile_chart(_spec("bar", color="region"), ROWS)
    assert vl["encoding"]["xOffset"] == {"field": "region"}


def test_layout_keys_apply() -> None:
    vl = compile_chart(
        _spec("bar", layout={"title": "T", "height": 260, "yaxis_title": "AED", "showlegend": False, "bogus": 1}),
        ROWS,
    )
    assert vl["title"] == "T"
    assert vl["height"] == 260
    assert vl["encoding"]["y"]["title"] == "AED"
    assert "bogus" not in vl


def test_temporal_x_inferred_from_iso_strings() -> None:
    rows = [{"day": "2026-07-01", "sum_value": 5}, {"day": "2026-07-02", "sum_value": 7}]
    vl = compile_chart(_spec("line", x="day"), rows)
    assert vl["encoding"]["x"]["type"] == "temporal"


def test_empty_rows_yield_no_data_placeholder() -> None:
    vl = compile_chart(_spec("bar"), [])
    assert vl["title"] == "(no data)"


def test_finalize_injects_data_theme_and_sizing() -> None:
    out = finalize(compile_chart(_spec("bar"), ROWS), ROWS)
    assert out["$schema"] == VL_SCHEMA
    assert out["data"] == {"values": ROWS}
    assert out["config"] is COOL_MIST_CONFIG
    assert out["width"] == "container"
    assert out["height"] == 300


def test_finalize_never_container_sizes_composites() -> None:
    out = finalize({"facet": {"field": "region"}, "spec": {"mark": "bar"}}, ROWS)
    assert "width" not in out
    # and an authored data/config can never survive finalize
    tampered = finalize({"mark": "bar", "data": {"url": "x"}, "config": {"a": 1}}, ROWS)
    assert tampered["data"] == {"values": ROWS}
    assert tampered["config"] is COOL_MIST_CONFIG
