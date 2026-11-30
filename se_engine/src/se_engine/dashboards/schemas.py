"""Canonical dashboard spec Pydantic models.

Single home for the dashboard spec contract, shared by:
  * `ai-engine` create side  — `CreateDashboardInput` (the LLM/action input)
  * `dashboard-service` render side — `DashboardSpec` (the stored top-level spec)

Both processes import these models from here so the spec shape can never diverge
between create and render. The stored spec JSON is `CreateDashboardInput` minus
`parent_id` (a column, not part of the spec); `DashboardSpec` re-parses that JSON
at render time.

Dashboard-URL signing lives in `se_engine.tokens`, not here.

See architecture/04-action-registry.md §Dashboard.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from se_engine.secure_query.schemas import AggregateInput, QueryTableInput

# Existing kinds plus P4 richer kinds (stacked / 100%-stacked / heatmap / box / combo).
ALLOWED_CHART_KINDS = (
    "bar", "line", "pie", "scatter", "area", "histogram",
    "stacked", "stacked100", "heatmap", "box", "combo",
)
ALLOWED_BLOCK_TYPES = ("chart", "metric", "table", "text")
ALLOWED_LAYOUT_KEYS = frozenset(
    {
        "title", "height", "width",
        "xaxis_title", "yaxis_title",
        "showlegend", "barmode",
    }
)
# P4 Python-side derived metrics (computed over fetched rows; NO SQL expressions,
# so secure_query stays closed-set).
ALLOWED_DERIVED_KINDS = ("ratio", "running_total", "delta", "percent_of_total")

# Mirrors secure_query Filter.op — a param's op must be a closed-set operator.
ParamOp = Literal[
    "eq", "ne", "lt", "lte", "gt", "gte", "in", "like", "is_null", "is_not_null"
]


class DerivedColumn(BaseModel):
    """A column computed in Python over the fetched rows (post-query)."""
    model_config = ConfigDict(extra="forbid")
    name: str                                   # new output column name
    kind: Literal["ratio", "running_total", "delta", "percent_of_total"]
    of: str                                     # source column from the query output
    over: str | None = None                     # denominator column (ratio only)


class PlotlyChartSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chart_kind: Literal[
        "bar", "line", "pie", "scatter", "area", "histogram",
        "stacked", "stacked100", "heatmap", "box", "combo",
    ]
    query: AggregateInput | QueryTableInput
    x: str
    y: str | list[str]
    color: str | None = None
    derived: list[DerivedColumn] = Field(default_factory=list)
    layout: dict[str, Any] = Field(default_factory=dict)


class MetricSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: AggregateInput | QueryTableInput
    value_column: str
    label: str
    unit: str | None = None
    # "compact" renders 1_600_000 as "1.6M" / 2_500 as "2.5k"; default keeps the
    # full localized number. Optional so stored pre-existing specs still validate.
    format: Literal["number", "compact"] = "number"


class TableSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: AggregateInput | QueryTableInput
    columns: list[str] | None = None


class VegaChartSpec(BaseModel):
    """A chart whose VIEW is a raw Vega-Lite fragment authored by the LLM.

    The DATA path is identical to every other block: `query` goes through
    secure_query and the server injects the result rows as the spec's only
    data source. The `vega_lite` dict is validated by
    `se_engine.dashboards.vega_guard` at create AND at render — external
    data references (`url`, `data`, `datasets`, ...) are rejected outright."""
    model_config = ConfigDict(extra="forbid")
    query: AggregateInput | QueryTableInput
    vega_lite: dict[str, Any]
    derived: list[DerivedColumn] = Field(default_factory=list)


class DashboardBlock(BaseModel):
    """Exactly one of chart_spec / vega_spec / metric_spec / table_spec / text
    is set. `type` is "chart" for BOTH chart_spec (abstract kinds) and
    vega_spec (raw Vega-Lite grammar)."""

    model_config = ConfigDict(extra="forbid")
    type: Literal["chart", "metric", "table", "text"]
    title: str | None = None
    chart_spec: PlotlyChartSpec | None = None
    vega_spec: VegaChartSpec | None = None
    metric_spec: MetricSpec | None = None
    table_spec: TableSpec | None = None
    text: str | None = None
    # Layout hints on the row grid: a block's relative width in span units
    # (1..4, default 1 — a row's columns are the sum of its blocks' spans)
    # and whether the block renders double-height.
    span: int = Field(default=1, ge=1, le=4)
    tall: bool = False

    def selected_spec(
        self,
    ) -> PlotlyChartSpec | VegaChartSpec | MetricSpec | TableSpec | None:
        if self.type == "chart":
            return self.chart_spec or self.vega_spec
        if self.type == "metric":
            return self.metric_spec
        if self.type == "table":
            return self.table_spec
        return None


class DashboardRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    blocks: list[DashboardBlock] = Field(min_length=1, max_length=4)


class DashboardParam(BaseModel):
    """Declared interactive parameter. Identifiers (table/column/op) are fixed in
    the stored spec and validated AT CREATE; at render only the *value* arrives via
    `?p_<name>=...` and is coerced + bound by secure_query. No identifier or SQL
    fragment ever crosses the boundary."""
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)   # url key suffix: ?p_<name>=...
    table: str
    column: str
    op: ParamOp
    default: Any = None
    control: Literal["dropdown", "date_range", "text"] = "text"


class CreateDashboardInput(BaseModel):
    """Create-side input (ai-engine action). The stored spec JSON is this model
    minus `parent_id`."""
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    rows: list[DashboardRow] = Field(min_length=1, max_length=20)
    params: list[DashboardParam] = Field(default_factory=list, max_length=20)
    visibility: Literal["private", "public"] = "private"
    persistent: bool = False
    # Lineage: when set, this is an edit/clone of an existing dashboard. The new
    # row links to it via app.dashboards.parent_id and version = parent.version+1.
    # Excluded from the stored spec JSON (it is a column, not part of the spec).
    parent_id: str | None = None


class DashboardSpec(BaseModel):
    """Render-side top-level spec stored in app.dashboards.spec.

    This is the persisted shape `dashboard-service` re-parses at render time. It
    mirrors `CreateDashboardInput` without `parent_id` (which is a column, not part
    of the stored spec). Constraints are unified with the create side (stricter):
    `params` is capped at 20 and each `DashboardParam.name` is 1..64 chars."""
    model_config = ConfigDict(extra="forbid")
    title: str
    description: str = ""
    rows: list[DashboardRow] = Field(min_length=1, max_length=20)
    params: list[DashboardParam] = Field(default_factory=list, max_length=20)
    visibility: Literal["private", "public"] = "private"
    persistent: bool = False
