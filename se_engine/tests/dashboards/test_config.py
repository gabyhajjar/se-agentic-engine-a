"""Dashboard settings: the renderer switch must fail loud, not roll back."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from se_engine.dashboards.config import Settings

REQUIRED = {
    "POSTGRES_DSN_APP_RO": "postgresql+asyncpg://ro@db/x",
    "DASHBOARD_URL_SECRET": "s",
}


def _settings(**kw) -> Settings:
    return Settings(_env_file=None, **REQUIRED, **kw)


def test_renderer_defaults_to_vega() -> None:
    assert _settings().DASHBOARDS_RENDERER == "vega"


def test_renderer_normalizes_case_and_whitespace() -> None:
    # every consumer branches on `!= "vega"`, so "Vega " must not silently
    # activate the plotly rollback
    assert _settings(DASHBOARDS_RENDERER=" Vega ").DASHBOARDS_RENDERER == "vega"
    assert _settings(DASHBOARDS_RENDERER="PLOTLY").DASHBOARDS_RENDERER == "plotly"


def test_renderer_rejects_unknown_values_at_startup() -> None:
    with pytest.raises(ValidationError):
        _settings(DASHBOARDS_RENDERER="vega2")
