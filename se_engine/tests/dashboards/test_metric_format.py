"""MetricSpec.format: compact-number opt-in round-trips; absent field defaults.

The actual compact rendering ("1.6M") is client-side JS in the templates and is
not executable from pytest — these tests pin the schema contract that feeds it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from se_engine.dashboards.schemas import DashboardSpec, MetricSpec

TEMPLATES = Path(__file__).parents[2] / "src" / "se_engine" / "dashboards" / "templates"

QUERY = {
    "table": "funnel",
    "group_by": [],
    "metrics": [{"column": "value", "agg": "sum", "alias": "total"}],
}


def _metric(**kw) -> dict:
    base = {"query": QUERY, "value_column": "total", "label": "Pipeline"}
    base.update(kw)
    return base


def test_format_compact_validates_and_serializes() -> None:
    spec = MetricSpec.model_validate(_metric(format="compact"))
    assert spec.format == "compact"
    dumped = spec.model_dump(mode="json", exclude_none=True)
    assert dumped["format"] == "compact"
    # Round trip: the stored JSON re-parses to the same value.
    assert MetricSpec.model_validate(dumped).format == "compact"


def test_absent_format_defaults_to_number() -> None:
    # Stored pre-existing specs have no `format` key — they must still validate.
    spec = MetricSpec.model_validate(_metric())
    assert spec.format == "number"


def test_unknown_format_value_rejected() -> None:
    with pytest.raises(ValidationError):
        MetricSpec.model_validate(_metric(format="scientific"))


def test_stored_dashboard_spec_without_format_reparses() -> None:
    # A full stored spec written before the field existed re-parses at render.
    stored = {
        "title": "Daily Brief",
        "rows": [
            {"blocks": [{"type": "metric", "metric_spec": _metric()}]},
        ],
    }
    spec = DashboardSpec.model_validate(stored)
    m = spec.rows[0].blocks[0].metric_spec
    assert m is not None and m.format == "number"


def test_stored_dashboard_spec_with_compact_reparses() -> None:
    stored = {
        "title": "Daily Brief",
        "rows": [
            {"blocks": [{"type": "metric", "metric_spec": _metric(format="compact")}]},
        ],
    }
    spec = DashboardSpec.model_validate(stored)
    m = spec.rows[0].blocks[0].metric_spec
    assert m is not None and m.format == "compact"


@pytest.mark.parametrize("template", ["dashboard_vega.html", "dashboard.html"])
def test_templates_carry_compact_formatter(template: str) -> None:
    # Smoke guard only — the JS itself runs in the browser, not here.
    src = (TEMPLATES / template).read_text()
    assert "fmtCompact" in src
    assert 'b.format === "compact"' in src
