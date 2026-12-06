"""Smoke tests for read endpoints + cross-cutting behavior (ported from the
admin-portal integration suite to se_engine.admin):
- session-cookie auth: no cookie → 401, tampered cookie → 401, /healthz exempt
- error handler: DownstreamError → 502 with `code: "downstream"` shape
- /api/me echoes the session subject and the build banner
- /api/health calls every configured downstream in parallel
- register/authz/dlq validation paths
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from se_engine.admin.downstream import DownstreamError

pytestmark = pytest.mark.asyncio


async def _client(env: dict[str, Any], auth: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"] if auth else None,
    )


async def test_healthz_exempt_from_auth(env):
    async with await _client(env, auth=False) as c:
        resp = await c.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] in ("ok", "degraded")
    assert "redis" in body


async def test_api_route_requires_auth(env):
    async with await _client(env, auth=False) as c:
        resp = await c.get("/api/me")
    assert resp.status_code == 401
    assert "WWW-Authenticate" not in resp.headers
    assert resp.json()["code"] == "unauthorized"


async def test_tampered_cookie_denied(env):
    transport = ASGITransport(app=env["app"])
    bad = env["auth_cookies"][env["cookie_name"]] + "tampered"
    async with AsyncClient(
        transport=transport, base_url="http://t",
        cookies={env["cookie_name"]: bad},
    ) as c:
        resp = await c.get("/api/me")
    assert resp.status_code == 401


async def test_me_echoes_subject_and_build(env):
    async with await _client(env) as c:
        resp = await c.get("/api/me")
    assert resp.status_code == 200
    body = resp.json()
    assert body["actor_email"] == "admin"
    assert body["build"]["git_sha"] == "test"


async def test_request_id_propagates_on_response(env):
    async with await _client(env) as c:
        resp = await c.get("/api/me", headers={"X-Request-ID": "01FORWARDED"})
    assert resp.headers["X-Request-ID"] == "01FORWARDED"


async def test_request_id_minted_when_absent(env):
    async with await _client(env) as c:
        resp = await c.get("/api/me")
    assert resp.headers.get("X-Request-ID")
    assert len(resp.headers["X-Request-ID"]) >= 16


async def test_downstream_error_maps_to_502(env):
    env["downstream"].expect_error(
        "sync_detector_poll_now",
        DownstreamError("sync-detector", 503, "unavailable"),
    )
    async with await _client(env) as c:
        resp = await c.post("/api/tables/projects/poll-now")
    assert resp.status_code == 502
    body = resp.json()
    assert body["code"] == "downstream"
    assert body["details"]["service"] == "sync-detector"


async def test_health_aggregate_calls_every_service(env):
    env["downstream"].expect("health", {"healthy": True, "extra": {}})
    async with await _client(env) as c:
        resp = await c.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert all(s["healthy"] for s in body["services"])
    # Current 8+1 topology: the folded legacy hosts are gone; worker carries
    # their /healthz. Probes worker/admin/dashboard/bot-adapter/mcp-gateway/edge-proxy.
    names = {s["name"] for s in body["services"]}
    assert names == {
        "worker", "admin", "dashboard",
        "bot-adapter", "mcp-gateway", "edge-proxy",
    }
    assert len(body["services"]) == 6


async def test_register_table_rejects_pk_not_in_columns(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables",
            json={
                "internal_name": "bad",
                "sharepoint_file_id": "x",
                "sharepoint_path": "/",
                "sheet_name": "Sheet1",
                "pk_column": "missing_col",
                "columns": [
                    {"name": "id", "sql_type": "BIGINT", "nullable": False,
                     "source_header": "Id"}
                ],
            },
        )
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"


async def test_authz_flush_validates(env):
    async with await _client(env) as c:
        resp = await c.post("/api/authz/flush", json={})
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"


async def test_dlq_replay_rejects_non_dlq_stream(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/dlq/queue:incoming/replay",
            json={"entry_id": "0-0"},
        )
    assert resp.status_code == 400
    assert "dlq:" in resp.json()["message"]


async def test_audit_from_iso_string_parses_to_datetime(env):
    env["session_factory"].enqueue([])
    async with await _client(env) as c:
        resp = await c.get(
            "/api/audit?from=2026-05-21T00:00:00Z&to=2026-05-22T00:00:00Z&limit=10",
        )
    assert resp.status_code == 200, resp.text


async def test_audit_rejects_garbage_iso(env):
    async with await _client(env) as c:
        resp = await c.get("/api/audit?from=not-a-date")
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"
