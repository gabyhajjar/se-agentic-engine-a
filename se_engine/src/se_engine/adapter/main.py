"""ASGI app: internal HTTP surface (/healthz, /metrics, /internal/webex/rooms)
+ the recv/send loops.

``python -m se_engine.adapter`` runs this app under uvicorn. The FastAPI *lifespan*
builds Redis, the (minimal/optional) audit writer, and the Webex recv/send workers,
then starts both loops. The recv loop only parses each Webex message → ``XADD
queue:incoming`` → ACK (non-blocking, hard rule 4); the send loop drains
``queue:outgoing`` → Webex REST. Audit is the shared ``se_engine.audit`` writer
tagged ``service="bot-adapter"`` (``NullAuditWriter`` when no ``POSTGRES_DSN``).
"""

from __future__ import annotations

import logging
import socket
from contextlib import asynccontextmanager
from typing import AsyncIterator

import structlog
from fastapi import FastAPI
from redis.asyncio import Redis

from se_engine.internal_auth import InternalAuthMiddleware
from se_engine.telemetry import add_trace_ids
from se_engine.audit import NullAuditWriter, PgAuditWriter

from .config import Settings
from .routes import router
from .streams import Streams
from .webex_recv import WebexRecv
from .webex_rooms import WebexRooms
from .webex_send import WebexSend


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

    redis = Redis.from_url(settings.REDIS_URL)
    streams = Streams(settings, redis)
    if settings.POSTGRES_DSN:
        audit: PgAuditWriter | NullAuditWriter = PgAuditWriter(
            settings.POSTGRES_DSN, service="bot-adapter"
        )
        await audit.start()
    else:
        audit = NullAuditWriter()
        log.warning("audit_disabled_no_dsn")

    recv = WebexRecv(settings, streams, audit)
    send = WebexSend(settings, streams, audit, consumer_name=socket.gethostname())
    rooms = WebexRooms(settings)

    recv.start()
    send.start()

    app.state.settings = settings
    app.state.redis = redis
    app.state.streams = streams
    app.state.audit = audit
    app.state.recv = recv
    app.state.send = send
    app.state.rooms = rooms

    log.info("bot_adapter_ready")
    try:
        yield
    finally:
        await recv.stop()
        await send.stop()
        await recv.aclose()
        await send.aclose()
        await rooms.aclose()
        await audit.aclose()
        await redis.aclose()


app = FastAPI(title="bot-adapter", lifespan=lifespan)
app.add_middleware(InternalAuthMiddleware)
app.include_router(router)
