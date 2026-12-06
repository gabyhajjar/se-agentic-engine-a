"""Drill-through: rebuild-from-stored-spec semantics."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from se_engine.dashboards.drill import (
    DrillError,
    build_drill_query,
    drill_meta,
    drill_payload,
    normalize_drill_value,
)
from se_engine.dashboards.schemas import (
    DashboardBlock,
    MetricSpec,
    PlotlyChartSpec,
    TableSpec,
    VegaChartSpec,
)
from se_engine.secure_query import AggregateInput, Filter, Metric, QueryTableInput

AGG = AggregateInput(
    table="funnel",
    group_by=["stage"],
    metrics=[Metric(column="value", agg="sum", alias="sum_value")],
    filters=[Filter(column="status", op="eq", value="open")],
)
RAW = QueryTableInput(table="funnel", filters=[Filter(column="status", op="eq", value="open")])


def _chart(query, **spec_kw) -> DashboardBlock:
    kw = dict(chart_kind="bar", query=query, x="stage", y="sum_value")
    kw.update(spec_kw)
    return DashboardBlock(type="chart", chart_spec=PlotlyChartSpec(**kw))


def _entry(**cols: str):
    """Fake registry entry: column name → sql_type."""
    return SimpleNamespace(
        columns=[SimpleNamespace(name=n, sql_type=t) for n, t in cols.items()]
    )


def test_aggregate_chart_drills_on_first_group_by() -> None:
    block = _chart(AGG)
    assert drill_meta(block) == {"enabled": True, "column": "stage", "columns": ["stage"]}
    q = build_drill_query(block, values={"stage": "negotiate"}, limit=201)
    assert isinstance(q, QueryTableInput)
    assert q.table == "funnel"
    assert q.limit == 201
    assert q.select == []
    # block's own filters are preserved, clicked value appended as eq
    assert [f.column for f in q.filters] == ["status", "stage"]
    assert q.filters[-1].op == "eq" and q.filters[-1].value == "negotiate"


def test_multi_group_by_prefers_charted_x_and_pins_all_columns() -> None:
    agg = AGG.model_copy(update={"group_by": ["region", "quarter"]})
    block = _chart(agg, x="quarter", color="region")
    meta = drill_meta(block)
    # charted x wins as the primary drill column, but BOTH group_by columns
    # are clickable keys so the drill matches the exact clicked segment
    assert meta == {
        "enabled": True,
        "column": "quarter",
        "columns": ["region", "quarter"],
    }
    q = build_drill_query(
        block, values={"quarter": "Q3", "region": "EMEA"}, limit=10
    )
    assert [(f.column, f.value) for f in q.filters] == [
        ("status", "open"), ("region", "EMEA"), ("quarter", "Q3"),
    ]


def test_values_must_be_drill_columns() -> None:
    block = _chart(AGG)
    with pytest.raises(DrillError, match="not drill columns"):
        build_drill_query(block, values={"owner_email": "x"}, limit=10)


def test_raw_row_chart_drills_on_x() -> None:
    block = _chart(RAW)
    assert drill_meta(block)["column"] == "stage"
    q = build_drill_query(block, values={"stage": "propose"}, limit=10)
    assert q.filters[-1].column == "stage"


def test_histogram_never_advertises_drill() -> None:
    # the binned mark's datum has no raw x value — a click could never fire,
    # and an eq filter on a bin bound would be wrong anyway
    for query in (AGG, RAW):
        block = _chart(query, chart_kind="histogram")
        assert drill_meta(block)["enabled"] is False
        with pytest.raises(DrillError):
            build_drill_query(block, values=None, limit=10)


def test_metric_drills_without_value() -> None:
    block = DashboardBlock(
        type="metric",
        metric_spec=MetricSpec(query=AGG, value_column="sum_value", label="Total"),
    )
    assert drill_meta(block) == {"enabled": True, "column": None, "columns": []}
    q = build_drill_query(block, values=None, limit=50)
    assert [f.column for f in q.filters] == ["status"]
    with pytest.raises(DrillError, match="no category column"):
        build_drill_query(block, values={"stage": "x"}, limit=50)


def test_table_and_text_do_not_drill() -> None:
    table = DashboardBlock(type="table", table_spec=TableSpec(query=RAW))
    assert drill_meta(table)["enabled"] is False
    with pytest.raises(DrillError):
        build_drill_query(table, values=None, limit=10)
    text = DashboardBlock(type="text", text="hello")
    assert drill_meta(text)["enabled"] is False


def test_vega_block_drills_only_when_aggregated() -> None:
    agg_block = DashboardBlock(
        type="chart",
        vega_spec=VegaChartSpec(query=AGG, vega_lite={"mark": "bar"}),
    )
    assert drill_meta(agg_block) == {
        "enabled": True, "column": "stage", "columns": ["stage"],
    }
    raw_block = DashboardBlock(
        type="chart",
        vega_spec=VegaChartSpec(query=RAW, vega_lite={"mark": "bar"}),
    )
    assert drill_meta(raw_block)["enabled"] is False


def test_aggregate_without_group_by_drills_unfiltered_only() -> None:
    agg = AGG.model_copy(update={"group_by": []})
    block = _chart(agg)
    meta = drill_meta(block)
    assert meta == {"enabled": True, "column": None, "columns": []}
    q = build_drill_query(block, values=None, limit=10)
    assert [f.column for f in q.filters] == ["status"]


# ── drill_payload: registry enrichment ──────────────────────────────────────


def test_payload_disables_unregistered_drill_column() -> None:
    # x is a Python-derived column: a click could never round-trip through
    # secure_query, so the template must not advertise drill at all
    block = _chart(RAW, x="win_rate")
    entry = _entry(stage="TEXT", value="NUMERIC")
    assert drill_payload(block, entry) == {
        "enabled": False, "column": None, "columns": [],
    }


def test_payload_marks_temporal_columns() -> None:
    agg = AGG.model_copy(update={"group_by": ["close_date"]})
    block = _chart(agg, x="close_date")
    entry = _entry(close_date="DATE", value="NUMERIC")
    p = drill_payload(block, entry)
    assert p["enabled"] is True
    assert p["value_kinds"] == {"close_date": "date"}
    entry_ts = _entry(close_date="TIMESTAMPTZ", value="NUMERIC")
    assert drill_payload(block, entry_ts)["value_kinds"] == {"close_date": "datetime"}


def test_payload_marks_date_shaped_text_columns() -> None:
    # TEXT columns whose values are ISO dates are ALSO rewritten to epoch-ms
    # by vega's temporal encoding; the client must convert those back too
    agg = AGG.model_copy(update={"group_by": ["month"]})
    block = _chart(agg, x="month")
    entry = _entry(month="TEXT", value="NUMERIC")
    rows = [{"month": "2026-07-01", "sum_value": 3}]
    assert drill_payload(block, entry, rows)["value_kinds"] == {"month": "date"}
    rows_free_text = [{"month": "July", "sum_value": 3}]
    assert "value_kinds" not in drill_payload(block, entry, rows_free_text)


def test_payload_without_entry_falls_back_to_meta() -> None:
    block = _chart(AGG)
    assert drill_payload(block, None) == drill_meta(block)


# ── normalize_drill_value: epoch-ms → ISO ───────────────────────────────────


def test_normalize_epoch_ms_for_date_column() -> None:
    entry = _entry(close_date="DATE")
    # 2026-07-01T00:00:00Z in epoch milliseconds
    assert normalize_drill_value(entry, "close_date", "1782864000000") == "2026-07-01"


def test_normalize_epoch_ms_for_timestamptz_column() -> None:
    entry = _entry(seen_at="TIMESTAMPTZ")
    out = normalize_drill_value(entry, "seen_at", "1782864000000")
    assert out.startswith("2026-07-01T00:00:00")


def test_normalize_passes_through_non_temporal_and_non_epoch() -> None:
    entry = _entry(stage="TEXT", close_date="DATE", n="BIGINT")
    assert normalize_drill_value(entry, "stage", "1782864000000") == "1782864000000"
    assert normalize_drill_value(entry, "close_date", "2026-07-01") == "2026-07-01"
    # 8-digit compact ISO date must NOT be mistaken for epoch-ms
    assert normalize_drill_value(entry, "close_date", "20260701") == "20260701"
    assert normalize_drill_value(entry, "n", "1782864000000") == "1782864000000"
    assert normalize_drill_value(None, "close_date", "1782864000000") == "1782864000000"
