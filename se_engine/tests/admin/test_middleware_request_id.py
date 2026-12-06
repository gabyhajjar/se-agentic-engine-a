"""Request-id middleware: mint a ULID when missing, propagate when given."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from se_engine.admin.middleware import RequestContextMiddleware


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.get("/x")
    async def x(request: Request):
        return {"request_id": request.state.request_id}

    return app


@pytest.mark.asyncio
async def test_minted_when_missing() -> None:
    transport = ASGITransport(app=_app())
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        resp = await c.get("/x")
    body = resp.json()
    assert resp.status_code == 200
    assert body["request_id"]
    assert resp.headers["X-Request-ID"] == body["request_id"]


@pytest.mark.asyncio
async def test_propagated_when_given() -> None:
    transport = ASGITransport(app=_app())
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        resp = await c.get("/x", headers={"X-Request-ID": "01CALLER_FORWARDED"})
    assert resp.json()["request_id"] == "01CALLER_FORWARDED"
    assert resp.headers["X-Request-ID"] == "01CALLER_FORWARDED"
