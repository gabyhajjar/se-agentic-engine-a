"""The worker ASGI app: internal HTTP surface + lifespan-driven background tasks.

``python -m se_engine.worker`` runs this app under uvicorn. The FastAPI *lifespan*
is the process's composition root: it builds the shared engine (``app_rw``), Redis
client, and audit writer, hands them to :func:`build_supervisor`, warms the table
registry, and starts every background role (orchestrator consumer, the three sync
roles + delayed queue, and the hourly dashboard sweep). On shutdown it stops the
supervisor (which also tears down the single in-process CIRCUIT/Graph singletons —
R4) and disposes the engine/Redis/audit it owns.
"""

from __future__ import annotations

import logging
import os
import socket
from contextlib import asynccontextmanager
from typing import AsyncIterator

import structlog
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import se_engine.actions  # noqa: F401  # side-effect: register the action registry
from se_engine.telemetry import add_trace_ids
from se_engine.audit import NullAuditWriter, PgAuditWriter
from se_engine.config import Settings
from se_engine.dictionary import build_runtime_validator, seed_dictionary
from se_engine.internal_auth import InternalAuthMiddleware
from se_engine.runtime_settings import RuntimeSettings
from se_engine.sync.importer import Importer
from se_engine.sync.mbr import MbrDigest

from .routes import router
from .supervisor import build_supervisor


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

    engine = create_async_engine(
        settings.POSTGRES_DSN, pool_size=10, max_overflow=5, future=True
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(settings.REDIS_URL)

    # One audit writer for the whole process: the emitting service is now "worker".
    if settings.POSTGRES_DSN:
        audit: PgAuditWriter | NullAuditWriter = PgAuditWriter(
            settings.POSTGRES_DSN, service="worker", max_queue=2000
        )
        await audit.start()
    else:
        audit = NullAuditWriter()

    # Runtime settings (P8-10): DB overrides > env baseline > code default,
    # hot-invalidated via Redis pub/sub. Fails open to baselines if the store
    # is unreachable, so it can never take the worker down.
    runtime_settings = RuntimeSettings(session_factory, redis)
    runtime_settings.start()

    sweep_interval = int(os.getenv("DASHBOARD_SWEEP_INTERVAL_SECONDS", "3600"))
    supervisor = build_supervisor(
        settings,
        redis,
        session_factory,
        audit,
        sweep_interval_seconds=sweep_interval,
        consumer_name=socket.gethostname(),
        runtime_settings=runtime_settings,
    )

    # Warm the table registry once at startup; refreshed on demand by actions.
    if supervisor.table_registry is not None:
        try:
            async with session_factory() as db:
                await supervisor.table_registry.refresh(db)
        except Exception as e:
            log.warning("table_registry_initial_refresh_failed", error=str(e))

    # Seed dictionary vocabulary (P8-1): taxonomies + SLAs from the YAML pack.
    # ON CONFLICT DO NOTHING — portal edits always win over the seed.
    try:
        await seed_dictionary(session_factory)
    except Exception as e:
        log.warning("dictionary_seed_failed", error=str(e))

    # On-demand SFDC-export importer (P8-3), triggered via /internal/import/run.
    app.state.importer = Importer(
        session_factory, audit, validator=build_runtime_validator(session_factory),
        redis=redis,
    )

    # MBR exception ledger (playbook #14), triggered via /internal/mbr/run.
    # Reuses the supervisor's running rules engine for the findings.
    # circuit=None: the orchestrator's CIRCUIT client is not surfaced on the
    # supervisor, so the digest ships the plain compose (the CIRCUIT summary is
    # fail-open by contract); wire a client here once the supervisor exposes it.
    app.state.mbr_digest = MbrDigest(
        session_factory, redis, audit, runtime_settings, supervisor.rules_engine,
        circuit=None,
        outgoing_maxlen=int(os.getenv("REDIS_STREAM_OUTGOING_MAXLEN", "100000")),
    )

    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.redis = redis
    app.state.audit = audit
    app.state.authz = supervisor.authz
    app.state.table_registry = supervisor.table_registry
    app.state.supervisor = supervisor
    app.state.runtime_settings = runtime_settings

    await supervisor.start()
    log.info("worker_ready", tasks=supervisor.task_names())
    try:
        yield
    finally:
        await supervisor.stop()
        await runtime_settings.stop()
        await audit.aclose()
        await redis.aclose()
        await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(title="se-engine-worker", lifespan=lifespan)
    app.add_middleware(InternalAuthMiddleware)
    app.include_router(router)
    return app


app = create_app()
