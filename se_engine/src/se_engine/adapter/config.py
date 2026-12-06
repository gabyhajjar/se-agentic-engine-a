"""Settings loaded from environment (adapter-local).

Kept as an adapter-specific settings class rather than reusing ``se_engine.config``
(P2 final fold): the recv/send env — ``WEBEX_*``, ``SEND_*``, ``RECONNECT_*``,
``SEEN_*``, ``OUTGOING_GROUP``, ``REDIS_STREAM_INCOMING_MAXLEN`` — differs from the
agentic-core config, and ``POSTGRES_DSN`` is optional here (audit is minimal/optional,
``NullAuditWriter`` acceptable). Env var names, defaults, and behaviour are unchanged
from the standalone ``bot-adapter`` service.
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    WEBEX_BOT_TOKEN: str
    WEBEX_BOT_ID: str
    WEBEX_BOT_EMAIL: str = ""
    WEBEX_API_BASE: str = "https://webexapis.com/v1"

    REDIS_URL: str = "redis://redis:6379/0"
    POSTGRES_DSN: str = ""

    INCOMING_STREAM: str = "queue:incoming"
    OUTGOING_STREAM: str = "queue:outgoing"
    OUTGOING_GROUP: str = "bot-adapter"
    DLQ_OUTGOING: str = "dlq:queue:outgoing"
    # Messages older than this are dropped (ACKed, logged), not sent: a reply
    # or nudge queued while the bot was off, or behind a long outage, would
    # otherwise reach people as a burst of stale messages when it comes back.
    OUTGOING_MAX_AGE_SECONDS: int = 1800
    # Per-message dedup keys: f"{SEEN_KEY_PREFIX}{webex_message_id}". One key
    # PER id (not a shared set) — see Streams.seen_message for why.
    SEEN_KEY_PREFIX: str = "seen:webex:"
    SEEN_TTL_SECONDS: int = 3600

    # Stream retention caps. Producers pass these as MAXLEN ~ N on every XADD
    # so the admin-portal chat-history viewer has a bounded window without
    # streams growing unbounded. See architecture/02-data-model.md §
    # Stream retention.
    REDIS_STREAM_INCOMING_MAXLEN: int = 100_000
    REDIS_STREAM_OUTGOING_MAXLEN: int = 100_000
    REDIS_STREAM_DLQ_MAXLEN: int = 10_000

    SEND_RATE_PER_SECOND: int = 10
    SEND_RETRY_MAX: int = 3

    RECONNECT_MIN_SECONDS: float = 1.0
    RECONNECT_MAX_SECONDS: float = 60.0

    LOG_LEVEL: str = "INFO"
