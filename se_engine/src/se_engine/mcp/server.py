"""``python -m se_engine.mcp.server`` — the read-only MCP gateway process.

The ``mcp-gateway`` container runs this module off the shared ``se_engine`` image
under the dedicated **``app_mcp``** least-privilege DB role (SELECT on the read
surface + ``app.api_tokens``/authz reads + append-only ``audit.events`` INSERT;
SEPARATE from the public ``dashboard`` role's ``app_ro`` so it can never read
token hashes). It is a **second front door** over
the SAME ``se_engine.actions.dispatch()`` the ``worker`` calls in-process: MCP
clients reach it via ``edge-proxy`` ``/mcp/*``; the bot reaches dispatch via
``queue:incoming``. Schemas are shared, transport is not
(``architecture-redesign/06-mcp-gateway.md``).

The FastAPI *lifespan* is the composition root: it builds the app_mcp engine, the
Redis client, the async audit breadcrumb writer (``service="mcp-gateway"``), the
``Authz`` evaluator, and the table registry, then warms the registry. Read-only:
this process only reads ``data.*`` and appends audit rows (``app_mcp`` grants no
write on ``data``/``app``).

``import se_engine.mcp.server`` exposes the FastAPI ``app`` (used by tests /
edge-proxy); ``uvicorn`` is imported lazily inside :func:`main`.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

import structlog
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import se_engine.actions  # noqa: F401  # side-effect: populate the action REGISTRY
from se_engine.telemetry import add_trace_ids
from se_engine.audit import NullAuditWriter, PgAuditWriter
from se_engine.authz import Authz
from se_engine.runtime_settings import RuntimeSettings
from se_engine.secure_query.registry import TableRegistry

from .config import Settings
from .routes import router
from .tools import MCP_TOOLS, assert_read_only


def configure_logging(level: str) -> None:
    logging.basicConfig(level=level, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            add_trace_ids,  # trace_id/span_id on every log line (log<->trace join)
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        cache_logger_on_first_use=True,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = Settings()  # type: ignore[call-arg]
    configure_logging(settings.LOG_LEVEL)
    log = structlog.get_logger(__name__)

    # Fail fast if a write tool ever reached the surface (defense in depth; the
    # DB role is the real ceiling).
    assert_read_only()

    # app_mcp: read surface + append-only audit INSERT; no data/app writes.
    engine = create_async_engine(settings.POSTGRES_DSN, pool_size=5, max_overflow=2)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(settings.REDIS_URL)

    # Audit EVERY call via the async breadcrumb writer (reads/denied/errors). The
    # app_mcp role has append-only INSERT on audit.events (migration 006); no
    # same-tx mutation audit here — the read surface never mutates data.
    if settings.POSTGRES_DSN:
        audit: PgAuditWriter | NullAuditWriter = PgAuditWriter(
            settings.POSTGRES_DSN, service="mcp-gateway", max_queue=2000
        )
        await audit.start()
    else:  # pragma: no cover — POSTGRES_DSN is always set in compose
        audit = NullAuditWriter()

    authz = Authz(redis, session_factory, cache_ttl_seconds=settings.AUTHZ_CACHE_TTL_SECONDS)

    # Runtime settings, read-only here (W2): resolves the per-action kill
    # switches (actions.<name>.enabled) for tools/list filtering and the
    # dispatch()-level enforcement. Subscribes to the invalidation channel so
    # portal flips land without a restart; fails open to "enabled" when the
    # settings store is unreachable.
    runtime_settings = RuntimeSettings(session_factory, redis)
    runtime_settings.start()

    table_registry = TableRegistry()
    try:
        async with session_factory() as db:
            await table_registry.refresh(db)
    except Exception as e:  # noqa: BLE001 — warm on first call if this fails
        log.warning("table_registry_initial_refresh_failed", error=str(e))

    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.redis = redis
    app.state.audit = audit
    app.state.authz = authz
    app.state.table_registry = table_registry
    app.state.runtime_settings = runtime_settings

    log.info("mcp_gateway_ready", row_cap=settings.MCP_ROW_CAP, tools=len(MCP_TOOLS))
    try:
        yield
    finally:
        await runtime_settings.stop()
        await audit.aclose()
        await redis.aclose()
        await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(title="se-engine-mcp", lifespan=lifespan)
    app.include_router(router)
    return app


app = create_app()


def main() -> None:
    """Run the gateway under uvicorn. Binds the internal ``:8000`` — only
    ``edge-proxy`` is public."""
    import uvicorn

    uvicorn.run(
        app,
        host=os.getenv("HOST", "0.0.0.0"),  # noqa: S104 — internal network only; edge-proxy is the sole public face
        port=int(os.getenv("PORT", "8000")),
        log_config=None,  # structlog owns logging (configured in the lifespan)
    )


if __name__ == "__main__":
    main()
