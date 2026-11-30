"""Session-cookie auth middleware.

Replaced the earlier basic-auth approach. The portal now issues a stateless
HMAC-signed cookie at /api/login; this middleware verifies it on every
other request and sets ``request.state.actor_email`` for downstream
handlers and audit rows.

Key property: on auth failure we return 401 *without* a ``WWW-Authenticate``
header so Chrome cannot pop its native credential dialog on a polled fetch.
The SPA handles the 401 itself (redirects to /login).

Exempt paths:
  - ``/healthz`` / ``/metrics`` — operational probes, no auth needed.
  - ``/api/login`` — the user is *trying* to authenticate; obviously no
    cookie yet.
  - ``/api/session`` — boot endpoint the SPA polls to decide whether to
    render the login screen. Returns 200 if logged in, 401 if not.
  - Static SPA assets — anything not starting with ``/api/`` is the SPA
    shell or its bundled assets. We let those through unauthenticated so
    the login screen itself loads. Each /api/* handler can rely on the
    middleware having stamped actor_email when it runs.
"""

from __future__ import annotations

from typing import Iterable

import structlog
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from se_engine.internal_auth import is_accepted

from .session import SessionError, verify_cookie

log = structlog.get_logger(__name__)

# Paths that may be reached without a valid session cookie. SPA assets are
# handled separately by the "not /api/*" rule below.
ALLOW_UNAUTHENTICATED: tuple[str, ...] = (
    "/healthz",
    "/metrics",
    "/api/login",
)

# The ops surface (/internal/*) is reachable ONLY through the edge's
# basic-auth'd /internal/admin route, which stamps this header with
# INTERNAL_AUTH_SECRET. The public
# /portal route strips any client-supplied copy (see the edge Caddyfile), so
# the marker cannot be spoofed from outside. This is defense-in-depth behind
# the edge's own 404 on /portal/internal/*. (B1)
EDGE_AUTH_HEADER = "X-Edge-Auth"


class SessionAuthMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app: ASGIApp,
        *,
        secret: str,
        cookie_name: str,
        allow_paths: Iterable[str] = ALLOW_UNAUTHENTICATED,
    ) -> None:
        super().__init__(app)
        self.secret = secret
        self.cookie_name = cookie_name
        self.allow_paths = tuple(allow_paths)

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path

        # Ops surface: only legitimate when it arrives via the edge's
        # basic-auth'd /internal/admin route, which stamps EDGE_AUTH_HEADER.
        # Anything reaching /internal/* without it (e.g. via the prefix-stripping
        # public /portal route) is refused. (B1)
        if path.startswith("/internal/"):
            if not is_accepted(request.headers.get(EDGE_AUTH_HEADER)):
                log.warning("internal_surface_denied_no_edge_auth", path=path)
                return _forbidden("internal surface is not directly reachable")
            return await call_next(request)

        # SPA shell + bundled assets are unauthenticated so the login page
        # itself can render. /healthz and /metrics (also non-/api) stay open for
        # the in-cluster healthcheck + Prometheus scrape; the edge 404s them on
        # the public /portal surface.
        if not path.startswith("/api/"):
            return await call_next(request)

        if path in self.allow_paths:
            return await call_next(request)

        cookie = request.cookies.get(self.cookie_name)
        if not cookie:
            return _unauthorized("no session cookie")

        try:
            claims = verify_cookie(secret=self.secret, cookie_value=cookie)
        except SessionError as e:
            log.info("session_invalid", error=str(e), path=path)
            return _unauthorized(str(e))

        request.state.actor_email = claims.actor_email
        return await call_next(request)


def _unauthorized(reason: str) -> JSONResponse:
    """401 *without* WWW-Authenticate so Chrome doesn't pop its native
    credential dialog on polled XHR requests."""
    return JSONResponse(
        {"code": "unauthorized", "message": reason},
        status_code=401,
    )


def _forbidden(reason: str) -> JSONResponse:
    return JSONResponse(
        {"code": "forbidden", "message": reason},
        status_code=403,
    )
