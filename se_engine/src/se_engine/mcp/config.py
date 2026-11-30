"""Settings for the ``se_engine.mcp.server`` process (the read-only MCP gateway).

Runs off the shared ``se_engine`` image under the DEDICATED **``app_mcp``** DB role
(distinct from the public ``dashboard`` role's ``app_ro``, so that role stays pure),
exposed publicly only through ``edge-proxy`` at ``/mcp/*`` (see
``architecture-redesign/06-mcp-gateway.md`` and ``03-topology-and-compose.md``).

Auth is R5 static hashed bearer tokens: ``token_hash = sha256(pepper || raw)``.
The pepper lives in ``.env`` and never leaves the process.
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

    # app_mcp DSN. Compose maps `POSTGRES_DSN: ${POSTGRES_DSN_APP_MCP}` so this
    # reads the same injected env name every app role reads, but points at the
    # dedicated read-only MCP role (SELECT-only; distinct from the dashboard app_ro).
    POSTGRES_DSN: str
    REDIS_URL: str = "redis://redis:6379/0"

    # Secret mixed into the token hash. MUST be set in prod; an empty pepper still
    # hashes (sha256 of the raw token) but is discouraged.
    MCP_TOKEN_PEPPER: str = ""

    # Coarse surface gate a token's `scopes` must contain to use the MCP surface.
    # (Per-call access is still decided by the resolved user's authz globs.)
    MCP_REQUIRED_SCOPE: str = "mcp:read"

    # Per-call row cap advertised to clients and enforced by clamping any larger
    # `limit`. MUST stay BELOW secure_query.MAX_LIMIT (10000) — clients page.
    MCP_ROW_CAP: int = 100

    # Per-token rate limit (requests/minute/token), enforced IN-APP by this gateway
    # (`mcp/ratelimit.py`) against its Redis — the shipped edge runs stock
    # `caddy:2-alpine`, which has NO `rate_limit` plugin (that Caddyfile block is
    # left commented). Keyed on the token HASH; over the budget → HTTP 429 without
    # dispatching; fails OPEN if Redis is down (this surface is read-only). Set to
    # <= 0 to disable the throttle.
    MCP_RATE_LIMIT_PER_MINUTE: int = 120

    AUTHZ_CACHE_TTL_SECONDS: int = 300
    LOG_LEVEL: str = "INFO"


__all__ = ["Settings"]
