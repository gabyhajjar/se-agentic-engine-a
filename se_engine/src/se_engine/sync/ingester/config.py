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
    # Required: separate DSN used only for CREATE TABLE on first-time ingest.
    # Connects as app_owner. app_rw cannot CREATE in the data schema.
    POSTGRES_DSN_APP_OWNER: str = ""

    REDIS_URL: str = "redis://redis:6379/0"
    # SharePoint/Graph is reached in-process via se_engine.sharepoint (P1: the
    # sharepoint-gateway HTTP hop was removed). se_engine.sharepoint reads its own
    # GRAPH_*/SHAREPOINT_* env.

    SYNC_STREAM: str = "queue:sync"
    SYNC_GROUP: str = "sync-ingester"
    DLQ_SYNC: str = "dlq:queue:sync"

    INGEST_LOCAL_TZ: str = "Asia/Dubai"
    MAX_ROW_ERRORS_PER_FILE: int = 100
    INGESTER_CONCURRENCY: int = 2
    MAX_ATTEMPTS: int = 5

    # Stream retention caps. See architecture/02-data-model.md § Stream retention.
    REDIS_STREAM_SYNC_MAXLEN: int = 10_000
    REDIS_STREAM_DLQ_MAXLEN: int = 10_000

    LOG_LEVEL: str = "INFO"
