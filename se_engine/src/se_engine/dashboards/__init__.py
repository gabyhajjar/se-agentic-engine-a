"""dashboards: the single canonical dashboard spec contract.

Both `ai-engine` (create side: `CreateDashboardInput`) and `dashboard-service`
(render side: `DashboardSpec`) import these models from here, so the spec shape
can never diverge between the two processes. Dashboard-URL signing lives in
`se_engine.tokens` (not here).

See architecture/04-action-registry.md §Dashboard.
"""

from .schemas import (
    ALLOWED_BLOCK_TYPES,
    ALLOWED_CHART_KINDS,
    ALLOWED_DERIVED_KINDS,
    ALLOWED_LAYOUT_KEYS,
    CreateDashboardInput,
    DashboardBlock,
    DashboardParam,
    DashboardRow,
    DashboardSpec,
    DerivedColumn,
    MetricSpec,
    ParamOp,
    PlotlyChartSpec,
    TableSpec,
    VegaChartSpec,
)
from .vega_guard import VegaSpecError, validate_vega_lite

__all__ = [
    "ALLOWED_BLOCK_TYPES",
    "ALLOWED_CHART_KINDS",
    "ALLOWED_DERIVED_KINDS",
    "ALLOWED_LAYOUT_KEYS",
    "CreateDashboardInput",
    "DashboardBlock",
    "DashboardParam",
    "DashboardRow",
    "DashboardSpec",
    "DerivedColumn",
    "MetricSpec",
    "ParamOp",
    "PlotlyChartSpec",
    "TableSpec",
    "VegaChartSpec",
    "VegaSpecError",
    "validate_vega_lite",
]
