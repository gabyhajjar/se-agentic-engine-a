"""Login / logout — issues and clears the session cookie.

POST /api/login validates the submitted credentials against
ADMIN_BASIC_AUTH_USER + ADMIN_BASIC_AUTH_PASS_HASH (bcrypt) and sets a
signed cookie via admin_portal.session. POST /api/logout deletes the
cookie. Both write one audit row.

The middleware exempts /api/login from session validation (obviously);
/api/logout is *not* exempt — you can only log out if you're logged in,
which keeps audit rows honest.
"""

from __future__ import annotations

import os
import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .. import login_ratelimit
from ..route_helpers import write_audit
from ..session import make_cookie

log = structlog.get_logger(__name__)

router = APIRouter()


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str
    password: str


@router.post("/api/login")
async def login(body: LoginBody, request: Request) -> JSONResponse:
    settings = request.app.state.settings

    if not settings.ADMIN_SESSION_SECRET:
        log.error("login_called_without_session_secret")
        return JSONResponse(
            {"code": "server_misconfigured",
             "message": "ADMIN_SESSION_SECRET is not set"},
            status_code=500,
        )
    if not settings.ADMIN_BASIC_AUTH_PASS_HASH:
        log.error("login_called_without_password_hash")
        return JSONResponse(
            {"code": "server_misconfigured",
             "message": "ADMIN_BASIC_AUTH_PASS_HASH is not set"},
            status_code=500,
        )

    # Brute-force throttle (B4): reject early — before the (deliberately slow)
    # bcrypt check — once this IP has burned its failure budget.
    redis = getattr(request.app.state, "redis", None)
    ip = login_ratelimit.client_ip(request, trust_xff=settings.ADMIN_LOGIN_TRUST_XFF)
    locked, retry_after = await login_ratelimit.is_locked(
        redis, ip, max_attempts=settings.ADMIN_LOGIN_MAX_ATTEMPTS
    )
    if locked:
        request.state.actor_email = None  # type: ignore[attr-defined]
        await write_audit(
            request, action="login_throttled", result="denied",
            resource=f"user:{body.username}",
            payload={"attempted_username": body.username, "retry_after": retry_after},
            error="too many failed attempts",
        )
        return JSONResponse(
            {"code": "too_many_requests",
             "message": "too many failed attempts; try again later"},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    ok = (
        body.username == settings.ADMIN_BASIC_AUTH_USER
        and _check_password(body.password, settings.ADMIN_BASIC_AUTH_PASS_HASH)
    )
    if not ok:
        # Count this failure against the IP's budget, then audit with the
        # attempted username so brute-force is observable. actor_email is null
        # because this isn't a confirmed identity.
        count = await login_ratelimit.record_failure(
            redis, ip, window_seconds=settings.ADMIN_LOGIN_WINDOW_SECONDS
        )
        request.state.actor_email = None  # type: ignore[attr-defined]
        await write_audit(
            request, action="login_failed", result="denied",
            resource=f"user:{body.username}",
            payload={"attempted_username": body.username, "fail_count": count},
            error="invalid credentials",
        )
        return JSONResponse(
            {"code": "unauthorized", "message": "invalid username or password"},
            status_code=401,
        )

    # Success — clear the IP's failure counter so a legitimate login resets it.
    await login_ratelimit.clear(redis, ip)

    cookie = make_cookie(
        secret=settings.ADMIN_SESSION_SECRET,
        actor_email=body.username,
        ttl_seconds=settings.ADMIN_SESSION_TTL_SECONDS,
    )
    # Stamp actor_email so the audit row is attributed to the new session.
    request.state.actor_email = body.username  # type: ignore[attr-defined]
    await write_audit(
        request, action="login_ok", result="ok",
        resource=f"user:{body.username}",
        payload={"ttl_seconds": settings.ADMIN_SESSION_TTL_SECONDS},
    )

    resp = JSONResponse(
        {"actor_email": body.username,
         "expires_in_seconds": settings.ADMIN_SESSION_TTL_SECONDS}
    )
    resp.set_cookie(
        key=settings.ADMIN_SESSION_COOKIE_NAME,
        value=cookie,
        max_age=settings.ADMIN_SESSION_TTL_SECONDS,
        path=os.getenv("BASE_PATH", "") + "/portal/",
        httponly=True,
        secure=True,
        samesite="strict",
    )
    return resp


@router.post("/api/logout")
async def logout(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    actor = getattr(request.state, "actor_email", None)
    await write_audit(
        request, action="logout", result="ok",
        resource=f"user:{actor}" if actor else None,
    )
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(
        key=settings.ADMIN_SESSION_COOKIE_NAME,
        path=os.getenv("BASE_PATH", "") + "/portal/",
    )
    return resp


def _check_password(password: str, password_hash: str) -> bool:
    # Imported lazily: bcrypt is only needed on the login path, so a missing
    # dependency degrades to "login unavailable" (401) instead of crashing the
    # whole admin process at import. bcrypt must be added to se_engine deps for
    # login to function — see the C1 report.
    try:
        import bcrypt
    except ModuleNotFoundError:
        log.error("bcrypt_not_installed_login_unavailable")
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False
