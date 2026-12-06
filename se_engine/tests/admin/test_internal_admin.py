"""The folded-in ops surface: POST /internal/admin/{prompts/reload,authz/flush}
forwards to the worker and writes one audit row. These paths are NOT under
/api/, so they need no session cookie — but they ARE gated on the edge's
``X-Edge-Auth: 1`` marker (stamped by the basic-auth'd /internal/admin edge
route; the public /portal route strips client-supplied copies — B1). Without
the marker the middleware answers 403 before the handler runs. actor_email
comes from the X-Actor-Email header (or body).
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from se_engine.admin.downstream import DownstreamError

pytestmark = pytest.mark.asyncio

# Every legitimate call arrives through the edge, which stamps this header.
EDGE = {"X-Edge-Auth": "test-internal-secret"}


async def _client(env: dict[str, Any]) -> AsyncClient:
    # No cookies: /internal/admin/* is exempt from the SPA session middleware.
    return AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://t")


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


async def test_prompts_reload_forwards_to_worker(env):
    env["downstream"].expect("worker_reload_prompts", {"status": "noop"})
    async with await _client(env) as c:
        resp = await c.post(
            "/internal/admin/prompts/reload",
            headers={"X-Request-ID": "01IA_RELOAD",
                     "X-Actor-Email": "ops@cisco.com", **EDGE},
        )
    assert resp.status_code == 200
    assert resp.json() == {"status": "noop"}
    calls = [c for c in env["downstream"].calls if c[0] == "worker_reload_prompts"]
    assert len(calls) == 1
    assert calls[0][1]["actor_email"] == "ops@cisco.com"
    rows = _audit_for(env, "01IA_RELOAD")
    assert len(rows) == 1
    assert rows[0]["action"] == "reload_prompts"
    assert rows[0]["actor_email"] == "ops@cisco.com"


async def test_authz_flush_forwards_to_worker(env):
    env["downstream"].expect("worker_flush_authz", {"status": "ok", "target": "a@x"})
    async with await _client(env) as c:
        resp = await c.post(
            "/internal/admin/authz/flush",
            headers={"X-Request-ID": "01IA_FLUSH", **EDGE},
            json={"email": "a@x", "actor_email": "ops@cisco.com"},
        )
    assert resp.status_code == 200
    calls = [c for c in env["downstream"].calls if c[0] == "worker_flush_authz"]
    assert len(calls) == 1
    assert calls[0][1]["email"] == "a@x"
    assert calls[0][1]["all_users"] is False
    rows = _audit_for(env, "01IA_FLUSH")
    assert len(rows) == 1
    assert rows[0]["action"] == "authz_flush"
    assert rows[0]["actor_email"] == "ops@cisco.com"


async def test_authz_flush_all_via_query_param(env):
    env["downstream"].expect("worker_flush_authz", {"status": "ok", "target": "*all*"})
    async with await _client(env) as c:
        resp = await c.post(
            "/internal/admin/authz/flush?all=true",
            headers={"X-Request-ID": "01IA_ALL", **EDGE},
        )
    assert resp.status_code == 200
    calls = [c for c in env["downstream"].calls if c[0] == "worker_flush_authz"]
    assert calls and calls[0][1]["all_users"] is True


async def test_authz_flush_requires_target(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/internal/admin/authz/flush",
            headers={"X-Request-ID": "01IA_BAD", **EDGE},
            json={},
        )
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"
    # No worker call was made.
    assert not any(c[0] == "worker_flush_authz" for c in env["downstream"].calls)
    rows = _audit_for(env, "01IA_BAD")
    assert len(rows) == 1
    assert rows[0]["result"] == "error"


async def test_prompts_reload_downstream_error_maps_502(env):
    env["downstream"].expect_error(
        "worker_reload_prompts", DownstreamError("worker", 503, "unavailable")
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/internal/admin/prompts/reload",
            headers={"X-Request-ID": "01IA_ERR", **EDGE},
        )
    assert resp.status_code == 502
    assert resp.json()["code"] == "downstream"
    rows = _audit_for(env, "01IA_ERR")
    assert len(rows) == 1
    assert rows[0]["result"] == "error"


async def test_internal_admin_without_edge_marker_is_403(env):
    """B1 guard: a request that did not come through the edge's basic-auth'd
    /internal/admin route (no X-Edge-Auth) is refused before the handler —
    no worker call, no audit row."""
    async with await _client(env) as c:
        resp = await c.post(
            "/internal/admin/prompts/reload",
            headers={"X-Request-ID": "01IA_NOEDGE"},
        )
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"
    assert not any(c[0] == "worker_reload_prompts" for c in env["downstream"].calls)
    assert _audit_for(env, "01IA_NOEDGE") == []
