"""ASGI app entrypoint.

Wires the lifespan-managed singletons (DB engine, Redis client, audit writer,
downstream client) onto ``app.state`` so route handlers can reach them via
``request.app.state.*``.

Middleware order matters:
  1. RequestContextMiddleware — must wrap everything so request_id flows.
  2. BasicAuthMiddleware — runs after request_id is stamped; rejects 401
     before audit/db work happens. /healthz and /metrics are exempt.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

import structlog
from fastapi import FastAPI

# Composition-root side-effect import (W2): registers every action in
# se_engine.actions.REGISTRY *and* their actions.<name>.enabled runtime-setting
# definitions, so /api/actions and /api/settings can list/validate the keys in
# this process.
import se_engine.actions  # noqa: F401

from se_engine.telemetry import add_trace_ids
from .audit import NullAuditWriter, PgAuditWriter
from .auth import SessionAuthMiddleware
from .config import Settings
from .db import make_engine, make_session_factory
from .downstream import Downstream, DownstreamError
from .errors import downstream_error_handler, http_exception_handler
from starlette.exceptions import HTTPException as StarletteHTTPException
from .middleware import RequestContextMiddleware
from .redis_client import make_redis
from .routes.actions import router as actions_router
from .routes.api_keys import router as api_keys_router
from .routes.audit import router as audit_router
from .routes.chat import router as chat_router
from .routes.dashboards import router as dashboards_router
from .routes.database import router as database_router
from .routes.demo import router as demo_router
from .routes.dictionary_keys import router as dictionary_keys_router
from .routes.fabric import router as fabric_router
from .routes.health import router as health_router
from .routes.health_aggregate import router as health_aggregate_router
from .routes.identity import router as identity_router
from .routes.import_maps import router as import_maps_router
from .routes.interactions import router as interactions_router
from .routes.internal_admin import router as internal_admin_router
from .routes.login import router as login_router
from .routes.mbr import router as mbr_router
from .routes.prompts import router as prompts_router
from .routes.queues import router as queues_router
from .routes.ragaas_flags import router as ragaas_flags_router
from .routes.rules import router as rules_router
from .routes.sessions import router as sessions_router
from .routes.settings import router as settings_router
from .routes.slas import router as slas_router
from .routes.spa import mount_spa
from .routes.tables import router as tables_router
from .routes.taxonomies import router as taxonomies_router
from .routes.tokens import router as tokens_router
from .routes.workflows import router as workflows_router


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

    engine = make_engine(settings.POSTGRES_DSN_APP_ADMIN)
    session_factory = make_session_factory(engine)

    redis = make_redis(settings.REDIS_URL)

    if settings.POSTGRES_DSN_APP_ADMIN:
        audit = PgAuditWriter(settings.POSTGRES_DSN_APP_ADMIN)
        await audit.start()
    else:
        audit = NullAuditWriter()  # type: ignore[assignment]

    downstream = Downstream(settings)

    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.redis = redis
    app.state.audit = audit
    app.state.downstream = downstream

    log.info(
        "admin_portal_ready",
        git_sha=settings.GIT_SHA,
        spa_dist=str(settings.SPA_DIST_DIR),
    )
    try:
        yield
    finally:
        await downstream.aclose()
        await audit.aclose()
        await redis.aclose()
        await engine.dispose()


app = FastAPI(title="admin-portal", lifespan=lifespan)

# Middleware: outermost first.
app.add_middleware(RequestContextMiddleware)

# Read settings once at import time for the auth middleware. The values can
# also be picked up by Settings() inside lifespan; that's the source of
# truth for everything else.
_boot_settings = Settings()  # type: ignore[call-arg]
app.add_middleware(
    SessionAuthMiddleware,
    secret=_boot_settings.ADMIN_SESSION_SECRET,
    cookie_name=_boot_settings.ADMIN_SESSION_COOKIE_NAME,
)

# Exception → JSON mapping. http_exception_handler unwraps HTTPException's
# `{detail: {...}}` envelope so the SPA always sees top-level {code, message}.
app.add_exception_handler(DownstreamError, downstream_error_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)

# Route mounting. Order doesn't matter for /api/* prefixed routers, but
# every /api/* router MUST be registered before mount_spa so the SPA's
# catch-all doesn't shadow them.
app.include_router(health_router)
app.include_router(login_router)
app.include_router(tables_router)
app.include_router(identity_router)
app.include_router(sessions_router)
app.include_router(prompts_router)
app.include_router(queues_router)
app.include_router(audit_router)
app.include_router(dashboards_router)
app.include_router(database_router)
app.include_router(health_aggregate_router)
app.include_router(chat_router)
app.include_router(tokens_router)
app.include_router(api_keys_router)
app.include_router(settings_router)
app.include_router(taxonomies_router)
# v0.3 wave-2 surfaces (dictionary group + actions & workflows group).
app.include_router(slas_router)
app.include_router(dictionary_keys_router)
app.include_router(fabric_router)
app.include_router(rules_router)
app.include_router(import_maps_router)
app.include_router(ragaas_flags_router)
app.include_router(actions_router)
app.include_router(workflows_router)
app.include_router(mbr_router)
app.include_router(interactions_router)
app.include_router(demo_router)
# Ops-script surface (basic-auth at edge): /internal/admin/* → forwards to worker.
app.include_router(internal_admin_router)
# SPA catch-all LAST.
mount_spa(app, _boot_settings.SPA_DIST_DIR)
