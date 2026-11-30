"""Settings for the ``se_engine.dashboards.server`` render process.

Pure ``app_ro`` (SELECT-only): there is no sweeper DSN here. The hourly ephemeral
TTL DELETE moved out to ``se_engine.worker`` (R2), so the old
``POSTGRES_DSN_DASHBOARD_SWEEPER`` / ``SWEEPER_INTERVAL_SECONDS`` settings are gone.
"""

from __future__ import annotations

from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    POSTGRES_DSN_APP_RO: str

    DASHBOARD_URL_SECRET: str
    PUBLIC_DOMAIN: str = "example.local"
    PLOTLY_CDN_URL: str = "https://cdn.plot.ly/plotly-2.35.2.min.js"

    DASHBOARD_TOKEN_TTL_DAYS: int = 30

    RENDER_BLOCK_CONCURRENCY: int = 8

    # Renderer selection: "vega" (self-hosted vega-lite, interactive, default)
    # or "plotly" (legacy template + CDN, kept as a rollback path). Everything
    # downstream branches on `!= "vega"`, so an unrecognized value would
    # silently activate the plotly rollback — fail at startup instead.
    DASHBOARDS_RENDERER: Literal["vega", "plotly"] = "vega"

    @field_validator("DASHBOARDS_RENDERER", mode="before")
    @classmethod
    def _normalize_renderer(cls, v: object) -> object:
        return v.strip().lower() if isinstance(v, str) else v
    # Row cap for the per-block drill-through endpoint.
    DRILL_ROW_LIMIT: int = 200

    # P4 Redis result cache for block queries. Key folds in
    # max(last_synced_at) so an ingest auto-invalidates; TTL is a backstop
    # (~ the sync poll interval). Shared redis, result-cache namespace.
    REDIS_URL: str = "redis://redis:6379/0"
    RESULT_CACHE_ENABLED: bool = True
    RESULT_CACHE_TTL_SECONDS: int = 300

    LOG_LEVEL: str = "INFO"
