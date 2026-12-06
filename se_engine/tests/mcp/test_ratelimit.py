"""In-app per-token rate limiting for the MCP gateway (FU-C).

Two layers:

* Unit — ``check_rate_limit`` directly over ``fakeredis`` (deterministic windows via
  the injectable ``now``): counts under the limit pass; the next one is blocked; the
  bucket is PER-TOKEN; windows roll over; Redis-down / no-Redis / non-positive limit
  all FAIL OPEN.
* Endpoint — the real ``/mcp`` surface over a loop-agnostic in-memory Redis: the
  N+1th ``tools/call`` in a window → HTTP 429 and is NOT dispatched; the limit is
  per-token; handshake/discovery is not charged; Redis absent/erroring fails open.

The clock is frozen in the endpoint tests so the fixed window is deterministic.
"""

from __future__ import annotations

import types
from typing import Any

import fakeredis.aioredis
from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from se_engine.mcp.ratelimit import check_rate_limit, window_key

from .conftest import (
    build_app,
    make_settings,
    multi_token_resolver,
    patch_handler,
    valid_token_resolver,
)

_BEARER_OK = {"Authorization": "Bearer good"}


# ── loop-agnostic fakes (usable inside the sync TestClient event loop) ────────


class InMemoryRedis:
    """Minimal async stand-in implementing only the INCR + EXPIRE(nx) the limiter
    uses, backed by plain dicts so it works in any event loop (TestClient runs its
    own). ``fakeredis`` is used for the unit tests where the test owns the loop."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, ttl: int, nx: bool = False) -> bool:
        if nx and key in self.ttls:
            return False
        self.ttls[key] = ttl
        return True


class BoomRedis:
    """Every command raises — simulates Redis down to prove the fail-open path."""

    async def incr(self, *args: Any, **kwargs: Any) -> int:
        raise RedisError("connection refused")

    async def expire(self, *args: Any, **kwargs: Any) -> bool:
        raise RedisError("connection refused")


def _rpc(method: str, params: dict[str, Any] | None = None, msg_id: int = 1) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return body


def _tool_call(name: str = "list_tables", arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    return _rpc("tools/call", {"name": name, "arguments": arguments or {}})


def _patch_resolve(monkeypatch: Any, **kw: Any) -> None:
    monkeypatch.setattr("se_engine.mcp.routes.resolve_token", valid_token_resolver(**kw))


def _freeze_window(monkeypatch: Any, epoch: float = 1_000_000.0) -> None:
    """Pin ``ratelimit``'s clock so every call in a test maps to one fixed window
    (removes the ~1/60 chance of straddling a real minute boundary)."""
    monkeypatch.setattr("se_engine.mcp.ratelimit.time", types.SimpleNamespace(time=lambda: epoch))


def _ok_handler() -> Any:
    async def _fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": []}

    return _fake


# ── unit: window key ─────────────────────────────────────────────────────────


def test_window_key_is_per_token_hash_and_per_minute() -> None:
    assert window_key("abc", now=0.0) == "mcp:rl:abc:0"
    assert window_key("abc", now=59.9) == "mcp:rl:abc:0"  # same minute
    assert window_key("abc", now=60.0) == "mcp:rl:abc:1"  # next window
    # keyed on the hash — the raw token never appears
    assert window_key("hashval", now=0.0) == "mcp:rl:hashval:0"


# ── unit: check_rate_limit over fakeredis ────────────────────────────────────


async def test_under_limit_passes_then_over_limit_blocks() -> None:
    r = fakeredis.aioredis.FakeRedis()
    try:
        for _ in range(3):  # counts 1,2,3 <= 3
            assert await check_rate_limit(r, "h", 3, now=0.0) is True
        assert await check_rate_limit(r, "h", 3, now=0.0) is False  # 4th over
    finally:
        await r.aclose()


async def test_limit_is_per_token() -> None:
    r = fakeredis.aioredis.FakeRedis()
    try:
        assert await check_rate_limit(r, "A", 1, now=0.0) is True
        assert await check_rate_limit(r, "A", 1, now=0.0) is False  # A exhausted
        assert await check_rate_limit(r, "B", 1, now=0.0) is True  # B has its own bucket
    finally:
        await r.aclose()


async def test_window_rollover_resets_the_bucket() -> None:
    r = fakeredis.aioredis.FakeRedis()
    try:
        assert await check_rate_limit(r, "h", 2, now=0.0) is True
        assert await check_rate_limit(r, "h", 2, now=0.0) is True
        assert await check_rate_limit(r, "h", 2, now=0.0) is False  # minute 0 spent
        assert await check_rate_limit(r, "h", 2, now=60.0) is True  # minute 1 fresh
    finally:
        await r.aclose()


async def test_sets_ttl_so_the_bucket_self_evicts() -> None:
    r = fakeredis.aioredis.FakeRedis()
    try:
        await check_rate_limit(r, "h", 5, now=0.0)
        ttl = await r.ttl(window_key("h", now=0.0))
        assert 0 < ttl <= 70  # ~ one window; never a leaked permanent key
    finally:
        await r.aclose()


async def test_none_redis_fails_open() -> None:
    for _ in range(5):  # limit is 1 but there is no cache → always allowed
        assert await check_rate_limit(None, "h", 1, now=0.0) is True


async def test_redis_error_fails_open() -> None:
    assert await check_rate_limit(BoomRedis(), "h", 1, now=0.0) is True
    assert await check_rate_limit(BoomRedis(), "h", 1, now=0.0) is True


async def test_non_positive_limit_disables_throttle() -> None:
    r = fakeredis.aioredis.FakeRedis()
    try:
        for _ in range(5):
            assert await check_rate_limit(r, "h", 0, now=0.0) is True
        assert await check_rate_limit(r, "h", -1, now=0.0) is True
    finally:
        await r.aclose()


# ── endpoint: enforced on the real /mcp surface ──────────────────────────────


def test_endpoint_blocks_the_n_plus_1th_call_without_dispatching(monkeypatch: Any) -> None:
    _freeze_window(monkeypatch)
    _patch_resolve(monkeypatch)
    dispatched = {"n": 0}

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        dispatched["n"] += 1
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)
    app = build_app(settings=make_settings(MCP_RATE_LIMIT_PER_MINUTE=3), redis=InMemoryRedis())
    client = TestClient(app)

    for _ in range(3):  # under the limit → dispatched
        r = client.post("/mcp", json=_tool_call(), headers=_BEARER_OK)
        assert r.status_code == 200
        assert r.json()["result"]["isError"] is False

    r = client.post("/mcp", json=_tool_call(), headers=_BEARER_OK)  # N+1 in-window
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "60"
    err = r.json()["error"]
    assert err["code"] == -32000
    assert "rate limit" in err["message"].lower()
    assert dispatched["n"] == 3  # the rejected call NEVER reached the handler


def test_endpoint_limit_is_per_token(monkeypatch: Any) -> None:
    _freeze_window(monkeypatch)
    monkeypatch.setattr("se_engine.mcp.routes.resolve_token", multi_token_resolver({"tokA", "tokB"}))
    patch_handler(monkeypatch, "list_tables", _ok_handler())
    app = build_app(settings=make_settings(MCP_RATE_LIMIT_PER_MINUTE=2), redis=InMemoryRedis())
    client = TestClient(app)
    hdr_a = {"Authorization": "Bearer tokA"}
    hdr_b = {"Authorization": "Bearer tokB"}

    assert client.post("/mcp", json=_tool_call(), headers=hdr_a).status_code == 200
    assert client.post("/mcp", json=_tool_call(), headers=hdr_a).status_code == 200
    assert client.post("/mcp", json=_tool_call(), headers=hdr_a).status_code == 429  # A spent
    # tokB has a completely independent bucket
    assert client.post("/mcp", json=_tool_call(), headers=hdr_b).status_code == 200
    assert client.post("/mcp", json=_tool_call(), headers=hdr_b).status_code == 200
    assert client.post("/mcp", json=_tool_call(), headers=hdr_b).status_code == 429


def test_endpoint_handshake_and_discovery_are_not_charged(monkeypatch: Any) -> None:
    _freeze_window(monkeypatch)
    _patch_resolve(monkeypatch)
    patch_handler(monkeypatch, "list_tables", _ok_handler())
    app = build_app(settings=make_settings(MCP_RATE_LIMIT_PER_MINUTE=1), redis=InMemoryRedis())
    client = TestClient(app)

    # Non-dispatching methods do not consume the (1) budget, no matter how many.
    for _ in range(3):
        assert client.post("/mcp", json=_rpc("tools/list", {}), headers=_BEARER_OK).status_code == 200
    assert client.post("/mcp", json=_rpc("initialize", {}), headers=_BEARER_OK).status_code == 200
    assert client.post("/mcp", json=_rpc("ping", {}), headers=_BEARER_OK).status_code == 200

    # The single dispatch unit is therefore still available, then spent.
    assert client.post("/mcp", json=_tool_call(), headers=_BEARER_OK).status_code == 200
    assert client.post("/mcp", json=_tool_call(), headers=_BEARER_OK).status_code == 429


def test_endpoint_fails_open_when_redis_absent(monkeypatch: Any) -> None:
    _freeze_window(monkeypatch)
    _patch_resolve(monkeypatch)
    patch_handler(monkeypatch, "list_tables", _ok_handler())
    app = build_app(settings=make_settings(MCP_RATE_LIMIT_PER_MINUTE=1), redis=None)
    client = TestClient(app)
    for _ in range(5):  # limit 1 but no Redis wired → fail open, all allowed
        assert client.post("/mcp", json=_tool_call(), headers=_BEARER_OK).status_code == 200


def test_endpoint_fails_open_when_redis_errors(monkeypatch: Any) -> None:
    _freeze_window(monkeypatch)
    _patch_resolve(monkeypatch)
    patch_handler(monkeypatch, "list_tables", _ok_handler())
    app = build_app(settings=make_settings(MCP_RATE_LIMIT_PER_MINUTE=1), redis=BoomRedis())
    client = TestClient(app)
    for _ in range(5):  # Redis raises on every command → fail open, all allowed
        assert client.post("/mcp", json=_tool_call(), headers=_BEARER_OK).status_code == 200
