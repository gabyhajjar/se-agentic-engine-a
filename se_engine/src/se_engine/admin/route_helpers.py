"""Small helpers shared by route modules."""

from __future__ import annotations

from typing import Any

from fastapi import Request


def actor_email(request: Request) -> str:
    """Return the basic-auth subject. Set by BasicAuthMiddleware."""
    return getattr(request.state, "actor_email", "") or "admin@local"


def request_id(request: Request) -> str:
    """Return the per-request ULID. Set by RequestContextMiddleware."""
    return getattr(request.state, "request_id", "") or "no-rid"


async def write_audit(
    request: Request,
    *,
    action: str,
    result: str,
    resource: str | None = None,
    payload: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """Convenience wrapper: stamp service=admin-portal + actor + request_id."""
    audit = request.app.state.audit
    await audit.write(
        request_id=request_id(request),
        action=action,
        result=result,
        actor_email=actor_email(request),
        resource=resource,
        payload=payload,
        error=error,
    )
