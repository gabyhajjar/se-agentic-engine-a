"""Shared secret for the service-to-service ``/internal/*`` routes.

Those routes used to rely on the network alone (and, for admin, on a fixed
``X-Edge-Auth: 1`` header any caller could send). Every caller now presents
``INTERNAL_AUTH_SECRET``. Fails closed: with no secret configured, every
``/internal/*`` request is refused.
"""

from __future__ import annotations

import hmac
import os

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

HEADER = "X-Internal-Auth"


def _secret() -> str:
    return os.getenv("INTERNAL_AUTH_SECRET", "")


def internal_headers() -> dict[str, str]:
    """Headers a trusted process adds when calling another one."""
    secret = _secret()
    return {HEADER: secret} if secret else {}


def is_accepted(presented: str | None) -> bool:
    secret = _secret()
    return bool(secret and presented) and hmac.compare_digest(
        secret.encode(), (presented or "").encode()
    )


class InternalAuthMiddleware:
    """Refuse ``/internal/*`` without the shared secret."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/internal"):
            key = HEADER.lower().encode()
            presented = next((v for k, v in scope["headers"] if k == key), b"")
            if not is_accepted(presented.decode("latin-1")):
                response = JSONResponse(
                    {"code": "forbidden", "message": "missing or wrong internal secret"},
                    status_code=403,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
