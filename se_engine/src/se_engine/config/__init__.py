"""Typed settings (pydantic-settings) for the agentic core / ``worker`` role.

Moved verbatim from ``ai_engine.config`` (P2.B agentic-core relocation): the
settings read by ``se_engine.orchestrator`` and ``se_engine.actions`` now live
here so the shared package is self-contained and the future ``se_engine.worker``
entrypoint imports its config from one place. Env var names, defaults, and
behaviour are unchanged.

``se_engine.circuit`` and ``se_engine.sharepoint`` keep their own module-local
``Settings`` (they read OKTA_*/CIRCUIT_*/GRAPH_* env directly); consolidating
every service's settings into one class is a separate redesign and out of scope
here. Other services' ``config.py`` are left alone.
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict

from se_engine.prompt_store import DEFAULT_SYSTEM_PROMPT as _DEFAULT_SYSTEM_PROMPT


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    POSTGRES_DSN: str
    REDIS_URL: str = "redis://redis:6379/0"
    # CIRCUIT is reached in-process via se_engine.circuit (P1: the circuit-gateway
    # HTTP hop was removed). se_engine.circuit reads its own OKTA_*/CIRCUIT_* env.
    CIRCUIT_DEFAULT_MODEL: str = "gemini-3.1-flash-lite"

    INCOMING_STREAM: str = "queue:incoming"
    INCOMING_GROUP: str = "ai-engine"
    DLQ_INCOMING: str = "dlq:queue:incoming"
    OUTGOING_STREAM: str = "queue:outgoing"
    WRITEBACK_STREAM: str = "queue:writeback"

    # Stream retention caps. Producers pass these as MAXLEN ~ N on every XADD
    # so the admin-portal chat-history viewer has a bounded window without
    # streams growing unbounded. See architecture/02-data-model.md §
    # Stream retention.
    REDIS_STREAM_OUTGOING_MAXLEN: int = 100_000
    REDIS_STREAM_WRITEBACK_MAXLEN: int = 10_000
    REDIS_STREAM_DLQ_MAXLEN: int = 10_000

    SESSION_KEY_PREFIX: str = "session:webex:"
    SESSION_TTL_HOURS: int = 24

    # System prompt for the CIRCUIT LLM. The active value is loaded at runtime by
    # se_engine.prompt_store from SYSTEM_PROMPT_PATH (editable + hot-reloadable via
    # the admin portal); this is the bundled default used when no file is present.
    DEFAULT_SYSTEM_PROMPT: str = _DEFAULT_SYSTEM_PROMPT
    SYSTEM_PROMPT_PATH: str = "/srv/prompts/system_prompt.txt"
    CIRCUIT_TEMPERATURE: float = 0.2
    # 2048 (was 1024): the Daily Brief reply is a multi-section markdown brief
    # plus a signed dashboard URL — 1024 risked truncating the URL mid-token.
    CIRCUIT_MAX_TOKENS: int = 2048

    # Internal base URL of the bot-adapter (docker network). Used by the
    # create_case_space action — the adapter owns the Webex bot token, so room
    # creation/membership goes through its /internal/webex/* routes, never
    # from the worker directly.
    ADAPTER_INTERNAL_URL: str = "http://bot-adapter:8000"

    CONSUMER_CONCURRENCY: int = 3

    # Dashboard URL signing + base URL the bot returns to users. The path is
    # built as "{DASHBOARD_BASE_URL}/dash/{id}?t={token}". Before edge-proxy
    # exists, point this at the host port that maps to dashboard-service:8000
    # (default 8080). Switch to the public HTTPS domain in Step 9.
    DASHBOARD_URL_SECRET: str = ""
    DASHBOARD_BASE_URL: str = "http://localhost:8080"
    DASHBOARD_TOKEN_TTL_DAYS: int = 30
    DASHBOARD_DEFAULT_EPHEMERAL_DAYS: int = 7

    LOG_LEVEL: str = "INFO"


from functools import lru_cache  # noqa: E402


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide cached Settings — env is immutable within a process, so
    per-request ``Settings()`` construction is pure waste. Request-path code
    uses this; lifespans may still build their own instance."""
    return Settings()  # type: ignore[call-arg]


__all__ = ["Settings", "get_settings"]
