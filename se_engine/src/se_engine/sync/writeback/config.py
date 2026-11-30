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

    WRITEBACK_STREAM: str = "queue:writeback"
    WRITEBACK_GROUP: str = "sync-writeback"
    DLQ_WRITEBACK: str = "dlq:queue:writeback"
    DELAYED_QUEUE: str = "delayed:queue:writeback"

    WRITEBACK_CONCURRENCY: int = 2
    WRITEBACK_MAX_ATTEMPTS: int = 5
    # Minimum defer-delay applied on top of Retry-After.
    MIN_DEFER_SECONDS: int = 30
    DELAYED_SWEEP_INTERVAL_SECONDS: int = 5

    # Stream retention caps. See architecture/02-data-model.md § Stream retention.
    REDIS_STREAM_WRITEBACK_MAXLEN: int = 10_000
    REDIS_STREAM_DLQ_MAXLEN: int = 10_000

    LOG_LEVEL: str = "INFO"
