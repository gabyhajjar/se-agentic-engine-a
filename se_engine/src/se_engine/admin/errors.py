"""Error → JSON mapping for the portal's HTTP surface.

Every error response follows the shape:

    { "code": "...", "message": "...", "details": { ... } }

mirroring the convention used by circuit-gateway / sharepoint-gateway.
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .downstream import DownstreamError


async def downstream_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, DownstreamError)
    return JSONResponse(
        {
            "code": "downstream",
            "message": exc.message,
            "details": {"service": exc.service, "status": exc.status},
        },
        status_code=502,
        headers={"X-Request-ID": getattr(request.state, "request_id", "")},
    )


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Unwrap HTTPException(detail={"code": ..., "message": ...}) so the
    SPA always sees a top-level {code, message} payload instead of FastAPI's
    default {"detail": ...} envelope.
    """
    assert isinstance(exc, StarletteHTTPException)
    if isinstance(exc.detail, dict) and "code" in exc.detail:
        body = exc.detail
    else:
        body = {
            "code": f"http_{exc.status_code}",
            "message": str(exc.detail) if exc.detail else "",
        }
    return JSONResponse(
        body,
        status_code=exc.status_code,
        headers={"X-Request-ID": getattr(request.state, "request_id", "")},
    )
