"""Cross-cutting middleware: request id + metrics."""

from __future__ import annotations

import time

import structlog
from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp
from ulid import ULID

from . import metrics

log = structlog.get_logger(__name__)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Generate/propagate a request id, observe latency, count outcomes.

    The X-Request-ID header is honored if the caller (the SPA, or another
    service hitting our API) provides one — otherwise we mint a ULID. The
    value is exposed on response headers and on ``request.state.request_id``
    so route handlers can stamp it onto audit rows.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        request_id = request.headers.get("X-Request-ID") or str(ULID())
        request.state.request_id = request_id

        start = time.perf_counter()
        route_label = _route_label(request)
        result = "ok"
        try:
            response = await call_next(request)
            if response.status_code >= 500:
                result = "error"
            elif response.status_code >= 400:
                result = "client_error"
        except Exception:
            result = "error"
            raise
        finally:
            duration = time.perf_counter() - start
            metrics.request_total.labels(route=route_label, result=result).inc()
            metrics.request_latency_seconds.labels(route=route_label).observe(duration)
            log.info(
                "request_handled",
                route=route_label,
                method=request.method,
                request_id=request_id,
                duration_ms=int(duration * 1000),
                result=result,
            )

        response.headers["X-Request-ID"] = request_id
        return response


def _route_label(request: Request) -> str:
    """Group /api/foo/<id>/bar paths so cardinality stays bounded."""
    path = request.url.path
    # Strip the final dynamic segment for known patterns.
    if path.startswith("/api/tables/") and path.count("/") >= 3:
        return "/api/tables/{name}/*"
    if path.startswith("/api/users/") and path.count("/") >= 3:
        return "/api/users/{email}/*"
    if path.startswith("/api/chat/threads/") and path.count("/") >= 4:
        return "/api/chat/threads/{id}/*"
    if path.startswith("/api/dlq/") and path.count("/") >= 3:
        return "/api/dlq/{stream}/*"
    if path.startswith("/api/audit/") and path != "/api/audit":
        return "/api/audit/*"
    if path.startswith("/assets/"):
        return "/assets/*"
    if path in ("/", "/healthz", "/metrics"):
        return path
    if path.startswith("/api/"):
        return path
    # Anything else → SPA history-mode route. Bucket to bound label cardinality.
    return "/spa/*"
