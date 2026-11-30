"""/healthz, /metrics, and /api/me."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

router = APIRouter()


@router.get("/healthz")
async def healthz(request: Request) -> Response:
    """Hard dependencies: postgres + redis. Downstream services are soft —
    they appear in /api/health but don't fail the portal's healthcheck."""
    factory = request.app.state.session_factory
    redis = request.app.state.redis

    out: dict[str, bool | str] = {}
    ok = True

    try:
        async with factory() as db:
            await db.execute(text("SELECT 1"))
        out["db"] = True
    except Exception as e:
        out["db"] = False
        out["db_error"] = str(e)[:120]
        ok = False

    try:
        await redis.ping()
        out["redis"] = True
    except Exception as e:
        out["redis"] = False
        out["redis_error"] = str(e)[:120]
        ok = False

    out["status"] = "ok" if ok else "degraded"
    return JSONResponse(out, status_code=200 if ok else 503)


@router.get("/metrics")
async def metrics_endpoint() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@router.get("/api/me")
async def me(request: Request) -> JSONResponse:
    """Echo the authenticated subject + build banner."""
    settings = request.app.state.settings
    actor_email = getattr(request.state, "actor_email", None)
    return JSONResponse(
        {
            "actor_email": actor_email,
            "build": {"git_sha": settings.GIT_SHA, "service": "admin-portal"},
        }
    )
