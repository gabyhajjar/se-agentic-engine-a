"""Tests for GET /api/audit/pulse — the Workflow Map live-activity feed."""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.asyncio


async def _get(env, url: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=env["app"])
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", cookies=env["auth_cookies"]
    ) as client:
        return await client.get(url)


async def test_first_call_returns_cursor_only(env) -> None:
    env["session_factory"].enqueue([{"id": 4321}])
    resp = await _get(env, "/api/audit/pulse")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"cursor": 4321, "events": []}


async def test_incremental_call_returns_new_events_and_advances_cursor(env) -> None:
    env["session_factory"].enqueue(
        [
            {"id": 4322, "service": "worker", "action": "sync_ingested", "result": "ok"},
            {"id": 4325, "service": "worker", "action": "nudges_sent", "result": "ok"},
        ]
    )
    resp = await _get(env, "/api/audit/pulse?after=4321")
    assert resp.status_code == 200
    body = resp.json()
    assert body["cursor"] == 4325
    assert [e["action"] for e in body["events"]] == ["sync_ingested", "nudges_sent"]
    # the incremental query must be id-cursor based, ascending
    stmts = env["session_factory"].statements("id > :aid")
    assert stmts and stmts[0][1] == {"aid": 4321}


async def test_no_new_events_keeps_cursor(env) -> None:
    env["session_factory"].enqueue([])
    resp = await _get(env, "/api/audit/pulse?after=4321")
    assert resp.status_code == 200
    assert resp.json() == {"cursor": 4321, "events": []}


async def test_bad_cursor_is_rejected(env) -> None:
    resp = await _get(env, "/api/audit/pulse?after=abc")
    assert resp.status_code == 400


async def test_pulse_writes_no_audit_row(env) -> None:
    # Polled every ~2s — auditing it would flood audit.events (and make the
    # map flash on its own polling, forever).
    env["session_factory"].enqueue([{"id": 1}])
    await _get(env, "/api/audit/pulse")
    assert env["audit"].rows == []


async def test_pulse_requires_auth(env) -> None:
    transport = httpx.ASGITransport(app=env["app"])
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/audit/pulse")
    assert resp.status_code in (307, 401, 403)
