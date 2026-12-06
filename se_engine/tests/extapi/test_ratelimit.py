"""Per-key rate limiting on /v1: separate api:rl budget, charged only on
dispatching calls, fail-open semantics.

Real code: extapi.routes + the shared mcp.ratelimit fixed-window counter
(with the api:rl prefix). Faked: key resolution, handlers, authz, audit.
"""

from __future__ import annotations

from typing import Any

import fakeredis.aioredis
import pytest
from fastapi.testclient import TestClient

from se_engine.mcp.ratelimit import window_key

from .conftest import build_app, install_resolver, make_settings, patch_handler


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_window_key_prefixes_are_disjoint() -> None:
    assert window_key("h", now=0).startswith("mcp:rl:")
    assert window_key("h", now=0, prefix="api:rl").startswith("api:rl:")


def test_over_budget_is_429_with_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)

    async def fake_list(ctx: Any, parsed: Any) -> dict[str, Any]:
        return {}

    patch_handler(monkeypatch, "list_tables", fake_list)
    redis = fakeredis.aioredis.FakeRedis()
    client = TestClient(
        build_app(
            redis=redis, settings=make_settings(EXTAPI_RATE_LIMIT_PER_MINUTE=2)
        )
    )
    assert client.get("/v1/tables", headers=_auth("read")).status_code == 200
    assert client.get("/v1/tables", headers=_auth("read")).status_code == 200
    r = client.get("/v1/tables", headers=_auth("read"))
    assert r.status_code == 429
    assert r.json()["code"] == "rate_limited"
    assert r.headers["Retry-After"] == "60"


def test_metadata_calls_are_not_charged(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    redis = fakeredis.aioredis.FakeRedis()
    client = TestClient(
        build_app(
            redis=redis, settings=make_settings(EXTAPI_RATE_LIMIT_PER_MINUTE=1)
        )
    )
    # whoami/actions/taxonomy-free metadata never draws the budget.
    for _ in range(3):
        assert client.get("/v1/whoami", headers=_auth("read")).status_code == 200


def test_no_redis_fails_open(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)

    async def fake_list(ctx: Any, parsed: Any) -> dict[str, Any]:
        return {}

    patch_handler(monkeypatch, "list_tables", fake_list)
    client = TestClient(
        build_app(redis=None, settings=make_settings(EXTAPI_RATE_LIMIT_PER_MINUTE=1))
    )
    for _ in range(3):
        assert client.get("/v1/tables", headers=_auth("read")).status_code == 200
