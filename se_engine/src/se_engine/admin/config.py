"""Settings loaded from environment.

Single source of truth for the portal's configuration. Everything below has a
sensible default so the service can boot in a dev compose without a full .env.
See architecture/07-admin-portal.md § Configuration for the canonical list.
"""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # DB role used by the portal. Created by ops/db-init/03_roles.sh on fresh
    # stacks or by alembic migration 002_app_admin_role.py on existing ones.
    POSTGRES_DSN_APP_ADMIN: str

    # Redis: streams (chat-history viewer + queue inspection), session hash,
    # authz cache. The portal never XADDs to queue:incoming / queue:outgoing —
    # it only reads them.
    REDIS_URL: str = "redis://redis:6379/0"

    # Admin credentials. Hash is bcrypt — generate with `caddy hash-password`.
    # Used by /api/login (this service) and by edge-proxy's /internal/admin/*
    # (ops scripts). The portal's /portal/* uses session cookies instead.
    ADMIN_BASIC_AUTH_USER: str = "admin"
    ADMIN_BASIC_AUTH_PASS_HASH: str = ""

    # HMAC secret for signing the session cookie issued by /api/login. Must be
    # set in production; refusing to start would be too noisy for dev, so the
    # /api/login handler raises a 500 on use when this is empty.
    # Generate with: openssl rand -hex 32
    ADMIN_SESSION_SECRET: str = ""
    ADMIN_SESSION_TTL_SECONDS: int = 28800  # 8 hours
    ADMIN_SESSION_COOKIE_NAME: str = "se_admin_session"

    # Login brute-force throttle (B4). After MAX failed attempts from one client
    # IP within WINDOW seconds, /api/login returns 429 until the window elapses.
    # Set MAX to 0 to disable. Successful logins clear the counter.
    ADMIN_LOGIN_MAX_ATTEMPTS: int = 5
    ADMIN_LOGIN_WINDOW_SECONDS: int = 900  # 15 minutes
    # By default the throttle keys on the trusted socket peer (the edge proxy),
    # NOT the client-controllable X-Forwarded-For header — so a spoofed XFF
    # cannot mint fresh buckets to evade the limit. Set true ONLY behind a
    # trusted proxy that sets a reliable XFF (and configure Caddy trusted_proxies)
    # if you want per-real-client-IP granularity.
    ADMIN_LOGIN_TRUST_XFF: bool = False

    # Worker internal HTTP surface. The admin process calls the single worker
    # for the Graph-backed registration trio (hard-rule 7: admin never touches
    # MS Graph itself), for prompt-reload / authz-cache-flush, AND for the sync
    # controls (poll-now / reingest / DLQ-replay). Formerly split across
    # sharepoint-gateway + ai-engine + sync-detector/ingester/writeback.
    WORKER_INTERNAL_URL: str = "http://worker:8000"

    # /healthz probe targets for the current 8+1 topology (the health-aggregate
    # screen). All intra-docker hostnames; never reach the internet. The folded
    # legacy hosts (ai-engine, circuit-gateway, sharepoint-gateway, the three
    # sync-* services) are gone — their /healthz lives on `worker` now.
    ADMIN_URL: str = "http://admin:8000"
    DASHBOARD_URL: str = "http://dashboard:8000"
    BOT_ADAPTER_URL: str = "http://bot-adapter:8000"
    MCP_GATEWAY_URL: str = "http://mcp-gateway:8000"
    EDGE_PROXY_URL: str = "http://edge-proxy"

    # Chat-history viewer tuning. See architecture/07-admin-portal.md.
    ADMIN_PORTAL_THREAD_CACHE_TTL_S: int = 60
    ADMIN_PORTAL_REQUEST_ID_OUTGOING_LOOKAHEAD_S: int = 30

    # SPA bundle location inside the runtime image. Set by the Dockerfile;
    # overridable for local dev.
    SPA_DIST_DIR: Path = Path("/app/dist")

    # Stream names (mirror of the same constants in producing services).
    INCOMING_STREAM: str = "queue:incoming"
    OUTGOING_STREAM: str = "queue:outgoing"
    SYNC_STREAM: str = "queue:sync"
    WRITEBACK_STREAM: str = "queue:writeback"
    DLQ_PREFIX: str = "dlq:"

    # Build banner: populated at image build by `--build-arg GIT_SHA=...`.
    GIT_SHA: str = "dev"

    LOG_LEVEL: str = "INFO"
