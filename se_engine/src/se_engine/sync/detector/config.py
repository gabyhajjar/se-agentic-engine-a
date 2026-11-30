"""Settings loaded from environment."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    POSTGRES_DSN: str
    REDIS_URL: str = "redis://redis:6379/0"
    # SharePoint/Graph is reached in-process via se_engine.sharepoint (P1: the
    # sharepoint-gateway HTTP hop was removed). se_engine.sharepoint reads its own
    # GRAPH_*/SHAREPOINT_* env.

    SYNC_STREAM: str = "queue:sync"

    POLL_INTERVAL_SECONDS: int = 60

    # Sample "no_change" audit rows at this rate to avoid log spam.
    NO_CHANGE_AUDIT_SAMPLE_EVERY: int = 20

    # Stream retention cap on every XADD queue:sync. See
    # architecture/02-data-model.md § Stream retention.
    REDIS_STREAM_SYNC_MAXLEN: int = 10_000

    LOG_LEVEL: str = "INFO"
