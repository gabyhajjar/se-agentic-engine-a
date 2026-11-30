"""``python -m se_engine.dashboards.server`` — the Vega-Lite dashboard renderer.

The ``dashboard`` container runs this module off the shared ``se_engine`` image
under the **``app_ro`` (SELECT-only)** DB role. It is a **pure read process**: it
loads a stored ``DashboardSpec`` from ``app.dashboards``, re-runs each block's query
through ``se_engine.secure_query`` (closed-set, bound params), and renders self-hosted
Vega-Lite + Jinja (``dashboards.renderer`` selects ``vega``/``plotly`` at runtime).
There is **no DELETE/write anywhere** in this process — the hourly ephemeral
TTL sweep moved out to ``se_engine.worker`` (R2, ``app_rw``); the old
``dashboard_sweeper`` role is retired. See
``architecture-redesign/03-topology-and-compose.md`` § R2 and
``architecture-redesign/07-dashboards.md``.

``import se_engine.dashboards.server`` exposes the FastAPI ``app`` (used by tests /
edge-proxy); ``uvicorn`` is imported lazily inside :func:`main` so importing this
module stays dependency-light.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

import structlog
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from se_engine.telemetry import add_trace_ids
from se_engine.runtime_settings import RuntimeSettings
from se_engine.secure_query.registry import TableRegistry

from .cache import ResultCache
from .config import Settings
from .routes import router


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

    # app_ro, read-only. This process never mutates the DB.
    engine = create_async_engine(settings.POSTGRES_DSN_APP_RO, pool_size=5, max_overflow=2)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    table_registry = TableRegistry()
    try:
        async with session_factory() as db:
            await table_registry.refresh(db)
    except Exception as e:
        log.warning("table_registry_initial_refresh_failed", error=str(e))

    # P4: optional Redis result cache. If it can't be reached, render falls back
    # to direct queries (cache is never load-bearing).
    redis_client = None
    cache: ResultCache | None = None
    if settings.RESULT_CACHE_ENABLED and settings.REDIS_URL:
        try:
            import redis.asyncio as aioredis

            redis_client = aioredis.from_url(
                settings.REDIS_URL, decode_responses=True
            )
            cache = ResultCache(redis_client, settings.RESULT_CACHE_TTL_SECONDS)
        except Exception as e:  # noqa: BLE001
            log.warning("result_cache_init_failed", error=str(e))

    # Runtime settings reader: dashboards.renderer + dashboards.drill_row_limit
    # are portal-editable and hot-reloaded here. Shares the result-cache Redis
    # for pub/sub invalidation when present (else TTL-only). get() fails open to
    # the env/code baseline, so a settings-store hiccup never breaks rendering.
    runtime_settings = RuntimeSettings(session_factory, redis=redis_client)
    runtime_settings.start()

    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.table_registry = table_registry
    app.state.redis = redis_client
    app.state.cache = cache
    app.state.runtime_settings = runtime_settings

    log.info(
        "dashboard_ready",
        public_domain=settings.PUBLIC_DOMAIN,
        result_cache=cache is not None,
    )
    try:
        yield
    finally:
        await runtime_settings.stop()
        if redis_client is not None:
            await redis_client.aclose()
        await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(title="se-engine-dashboard", lifespan=lifespan)
    # Self-hosted vega/vega-lite/vega-embed/AG Grid bundles. Mounted BEFORE the
    # router so /dash/static/* wins over /dash/{dashboard_id}; served through
    # edge-proxy's existing /dash/* route — no external CDN anywhere.
    from pathlib import Path

    from fastapi.staticfiles import StaticFiles

    app.mount(
        "/dash/static",
        StaticFiles(directory=str(Path(__file__).parent / "static")),
        name="dash-static",
    )
    app.include_router(router)
    return app


app = create_app()


def main() -> None:
    """Run the renderer under uvicorn. Binds the internal ``:8000`` — only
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
