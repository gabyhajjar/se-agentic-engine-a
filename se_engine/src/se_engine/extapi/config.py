"""Settings for the ``se_engine.extapi`` process (the public /v1 REST gateway).

Runs off the shared ``se_engine`` image as the ``api-gateway`` container under
the DEDICATED write-capable **``app_api``** DB role (migration 019 — app_mcp's
read/control plane + full DML on ``data.*`` + append-only audit), exposed
publicly only through ``edge-proxy`` at ``/v1/*``.

Auth is the same R5 static hashed bearer plane as the MCP gateway
(``app.api_tokens``, ``token_hash = sha256(pepper || raw)``), sharing
``MCP_TOKEN_PEPPER`` so one issuance path (the admin portal) serves both front
doors — surfaces are told apart by SCOPE (``api:read`` / ``api:write`` here vs
``mcp:read`` there). Rotating the shared pepper therefore invalidates BOTH
surfaces' keys at once (documented blast radius).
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

    # app_api DSN. Compose maps `POSTGRES_DSN: ${POSTGRES_DSN_APP_API}`.
    POSTGRES_DSN: str
    REDIS_URL: str = "redis://redis:6379/0"

    # Shared with the MCP gateway + the admin (issuing) role: one token store,
    # one pepper. MUST be set in prod.
    MCP_TOKEN_PEPPER: str = ""

    # Coarse surface gates a key's `scopes` must contain. Read-verb actions and
    # the metadata endpoints need the read scope; write/delete/create-verb
    # actions need the write scope. Per-call access is ALWAYS still decided by
    # the resolved user's authz globs (default deny).
    EXTAPI_READ_SCOPE: str = "api:read"
    EXTAPI_WRITE_SCOPE: str = "api:write"
    # A HIGHER bar for actions that reach outside the data store — the two that
    # create real Webex rooms / send real Webex messages (escalate_tac_case,
    # create_case_space). Off by default: a key needs this scope IN ADDITION to
    # the table role before it can trigger a real Webex side effect.
    EXTAPI_SIDE_EFFECT_SCOPE: str = "api:side-effects"

    # Per-call row cap enforced by clamping any larger `limit`. MUST stay BELOW
    # secure_query.MAX_LIMIT (10000) — clients page. Wider than the MCP cap
    # (100): sibling engines pull governed extracts, not chat snippets.
    EXTAPI_ROW_CAP: int = 1000

    # Per-key rate limit (requests/minute/key), enforced IN-APP against Redis
    # (`api:rl:` prefix — a budget SEPARATE from the MCP surface's `mcp:rl:`).
    # Keyed on the key HASH; over budget → 429 without dispatching; fails OPEN
    # if Redis is down; <= 0 disables.
    EXTAPI_RATE_LIMIT_PER_MINUTE: int = 120

    # Stream caps for ActionContext (write actions XADD queue:writeback /
    # queue:outgoing) — same env names + defaults as the worker's shared config
    # so all producers honor one retention policy.
    REDIS_STREAM_WRITEBACK_MAXLEN: int = 10_000
    REDIS_STREAM_OUTGOING_MAXLEN: int = 100_000

    AUTHZ_CACHE_TTL_SECONDS: int = 300
    LOG_LEVEL: str = "INFO"


__all__ = ["Settings"]
