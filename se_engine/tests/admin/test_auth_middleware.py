"""Session-cookie auth middleware: deny without/with-bad cookie, allow with a
valid cookie, exempt /healthz + /api/login, and never emit WWW-Authenticate
(so Chrome can't pop its native credential dialog on a polled fetch)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from se_engine.admin.auth import SessionAuthMiddleware
from se_engine.admin.session import make_cookie

SECRET = "unit-test-secret"
COOKIE = "se_admin_session"


def _make_app(secret: str = SECRET) -> FastAPI:
    app = FastAPI()
    app.add_middleware(SessionAuthMiddleware, secret=secret, cookie_name=COOKIE)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.post("/api/login")
    async def login():
        return {"ok": True}

    @app.get("/api/me")
    async def me(request: Request):
        return {"actor_email": getattr(request.state, "actor_email", None)}

    @app.post("/internal/admin/prompts/reload")
    async def ia(request: Request):
        # Non-/api path: no cookie needed, but the edge's X-Edge-Auth marker
        # (stamped by the basic-auth'd /internal/admin edge route) is required.
        return {"reached": True}

    return app


def _cookies(value: str) -> dict[str, str]:
    return {COOKIE: value}


@pytest.mark.asyncio
async def test_healthz_is_open() -> None:
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        resp = await c.get("/healthz")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_login_is_exempt() -> None:
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        resp = await c.post("/api/login")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_internal_admin_passes_without_cookie() -> None:
    """No session cookie needed on /internal/* — the edge's basic-auth gate is
    the boundary, marked by X-Edge-Auth: 1 (which the public /portal route
    strips, so it cannot be spoofed from outside)."""
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        resp = await c.post(
            "/internal/admin/prompts/reload", headers={"X-Edge-Auth": "test-internal-secret"}
        )
    assert resp.status_code == 200
    assert resp.json()["reached"] is True


@pytest.mark.asyncio
async def test_internal_admin_without_edge_marker_is_403() -> None:
    """B1: /internal/* reached without the edge marker is refused — even with
    a valid session cookie."""
    app = _make_app()
    good = make_cookie(secret=SECRET, actor_email="admin", ttl_seconds=3600)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://t",
        cookies=_cookies(good),
    ) as c:
        resp = await c.post("/internal/admin/prompts/reload")
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"


@pytest.mark.asyncio
async def test_api_route_requires_cookie_no_www_authenticate() -> None:
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        resp = await c.get("/api/me")
    assert resp.status_code == 401
    assert "WWW-Authenticate" not in resp.headers
    assert resp.json()["code"] == "unauthorized"


async def _get_me(app: FastAPI, cookie_value: str):
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://t",
        cookies=_cookies(cookie_value),
    ) as c:
        return await c.get("/api/me")


@pytest.mark.asyncio
async def test_tampered_cookie_denied() -> None:
    good = make_cookie(secret=SECRET, actor_email="admin", ttl_seconds=3600)
    resp = await _get_me(_make_app(), good + "x")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_wrong_secret_denied() -> None:
    forged = make_cookie(secret="other-secret", actor_email="admin", ttl_seconds=3600)
    resp = await _get_me(_make_app(), forged)
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_expired_cookie_denied() -> None:
    expired = make_cookie(secret=SECRET, actor_email="admin", ttl_seconds=10, now=1)
    resp = await _get_me(_make_app(), expired)
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_valid_cookie_allowed_and_actor_set() -> None:
    good = make_cookie(secret=SECRET, actor_email="admin", ttl_seconds=3600)
    resp = await _get_me(_make_app(), good)
    assert resp.status_code == 200
    assert resp.json()["actor_email"] == "admin"
