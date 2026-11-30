"""``python -m se_engine.extapi`` — the public cross-engine /v1 REST gateway.

The ``api-gateway`` container runs this module off the shared ``se_engine``
image under the dedicated write-capable **``app_api``** DB role (migration 019:
the MCP gateway's read/control plane PLUS full DML on ``data.*`` — the
"distinct app_rw write profile" ``06-mcp-gateway.md`` § Mutations deferred to).
It is the THIRD front door over the SAME ``se_engine.actions.dispatch()`` the
worker calls in-process and the MCP gateway calls for reads: sibling engines
reach it via ``edge-proxy`` ``/v1/*`` with static hashed bearer keys.

The FastAPI *lifespan* is the composition root: app_api engine, Redis, the
async audit breadcrumb writer (``service="api-gateway"``), the ``Authz``
evaluator, runtime settings (kill switches, hot-reloaded), the table registry
(warmed), and the runtime dictionary validator (vocabulary conformance on /v1
writes). Unlike the MCP gateway there is NO ``assert_read_only()`` — this
surface exposes the mutating actions deliberately, behind default-deny RBAC.

``import se_engine.extapi.server`` exposes the FastAPI ``app``; ``uvicorn`` is
imported lazily inside :func:`main`.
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
from se_engine.dictionary import build_runtime_validator
from se_engine.runtime_settings import RuntimeSettings
from se_engine.secure_query.registry import TableRegistry

from .config import Settings
from .routes import router, system_router
from .surface import V1_ACTIONS, unexposed_actions, unregistered_actions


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

    # Surface sanity: every advertised action must be registered; registered
    # actions NOT on V1_ACTIONS are logged (visible, deliberate absence — the
    # allow-list never widens by import side effect).
    missing = unregistered_actions()
    if missing:
        raise RuntimeError(f"/v1 surface lists unregistered actions: {missing}")
    hidden = unexposed_actions()
    if hidden:
        log.info("extapi_actions_not_exposed", actions=hidden)

    # app_api: read/control plane + data.* DML + append-only audit INSERT.
    engine = create_async_engine(settings.POSTGRES_DSN, pool_size=5, max_overflow=2)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(settings.REDIS_URL)

    # Audit EVERY call: reads/denials/errors via the async breadcrumb writer;
    # the seven SAME_TX_AUDIT_ACTIONS write their audit row inside their own
    # handler transaction (R3) stamped audit_service="api-gateway".
    if settings.POSTGRES_DSN:
        audit: PgAuditWriter | NullAuditWriter = PgAuditWriter(
            settings.POSTGRES_DSN, service="api-gateway", max_queue=2000
        )
        await audit.start()
    else:  # pragma: no cover — POSTGRES_DSN is always set in compose
        audit = NullAuditWriter()

    authz = Authz(redis, session_factory, cache_ttl_seconds=settings.AUTHZ_CACHE_TTL_SECONDS)

    # Runtime settings: features.extapi_enabled + per-action kill switches,
    # hot-reloaded via the settings:invalidated channel; fails open.
    runtime_settings = RuntimeSettings(session_factory, redis)
    runtime_settings.start()

    table_registry = TableRegistry()
    try:
        async with session_factory() as db:
            await table_registry.refresh(db)
    except Exception as e:  # noqa: BLE001 — warm on first call if this fails
        log.warning("table_registry_initial_refresh_failed", error=str(e))

    # Vocabulary conformance on /v1 writes: taxonomy/key/format violations 422
    # before dispatch. 60s-TTL cached, fail-open (never takes writes down).
    dictionary_validator = build_runtime_validator(session_factory)

    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.redis = redis
    app.state.audit = audit
    app.state.authz = authz
    app.state.table_registry = table_registry
    app.state.runtime_settings = runtime_settings
    app.state.dictionary_validator = dictionary_validator

    log.info(
        "api_gateway_ready",
        actions=len(V1_ACTIONS),
        row_cap=settings.EXTAPI_ROW_CAP,
        rate_limit_per_minute=settings.EXTAPI_RATE_LIMIT_PER_MINUTE,
    )
    try:
        yield
    finally:
        await runtime_settings.stop()
        await audit.aclose()
        await redis.aclose()
        await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="se-engine-api",
        version="1.0.0",
        description=(
            "The SE Engine cross-engine REST API: governed table read/write, "
            "the full action catalog, dashboards, and the runtime vocabulary — "
            "behind per-key RBAC. See architecture-redesign/09-external-api.md."
        ),
        lifespan=lifespan,
        # The generated schema is the runtime contract (exported to
        # docs/openapi-v1.json via ops/export-openapi). No bundled docs UI —
        # Swagger/ReDoc pull assets from a CDN, and this stack is self-hosted.
        openapi_url="/v1/openapi.json",
        docs_url=None,
        redoc_url=None,
    )
    app.include_router(system_router)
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
