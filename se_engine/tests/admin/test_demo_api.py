"""Route tests for POST /api/demo/prepare ("Prepare for the demo"): downstream
``demo_prepare`` call with the recreate_dashboard flag forwarded, the
portal-side ``demo_prepare`` audit row (warnings demote it to result=error),
error mapping, and auth."""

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


def _report(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "anchor": "2026-07-20",
        "workbooks_uploaded": ["engine1_master.xlsx", "engine3_governance.xlsx"],
        "import_drop_restored": True,
        "poll": {"tables_polled": 9, "changes_emitted": 9},
        "nudge_log_truncated": True,
        "spaces_deleted": ["ROOMID1"],
        "dashboard": {"id": "dash-1", "url": "https://t/dash/dash-1", "created": False},
        "warnings": [],
        "duration_ms": 12345,
    }
    base.update(over)
    return base


async def test_demo_prepare_calls_worker_and_audits(env):
    env["downstream"].expect("demo_prepare", _report())
    async with await _client(env) as c:
        resp = await c.post("/api/demo/prepare", json={"recreate_dashboard": False},
                            headers={"X-Request-ID": "01DEMO"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["anchor"] == "2026-07-20"
    assert body["dashboard"]["id"] == "dash-1"

    (call,) = env["downstream"].calls
    assert call[0] == "demo_prepare"
    assert call[1]["recreate_dashboard"] is False
    assert call[1]["actor_email"] == "admin"

    (row,) = [r for r in env["audit"].rows if r["action"] == "demo_prepare"]
    assert row["result"] == "ok"
    assert row["resource"] == "demo:daily-brief"
    assert row["payload"] == {
        "recreate_dashboard": False,
        "anchor": "2026-07-20",
        "workbooks_uploaded": 2,
        "spaces_deleted": 1,
        "warnings": [],
        "duration_ms": 12345,
    }
    assert row["error"] is None


async def test_demo_prepare_recreate_dashboard_forwarded(env):
    env["downstream"].expect(
        "demo_prepare",
        _report(dashboard={"id": "dash-2", "url": None, "created": True}),
    )
    async with await _client(env) as c:
        resp = await c.post("/api/demo/prepare", json={"recreate_dashboard": True})
    assert resp.status_code == 200
    assert resp.json()["dashboard"]["created"] is True
    (call,) = env["downstream"].calls
    assert call[1]["recreate_dashboard"] is True
    (row,) = [r for r in env["audit"].rows if r["action"] == "demo_prepare"]
    assert row["payload"]["recreate_dashboard"] is True


async def test_demo_prepare_empty_body_defaults(env):
    env["downstream"].expect("demo_prepare", _report())
    async with await _client(env) as c:
        resp = await c.post("/api/demo/prepare")
    assert resp.status_code == 200
    (call,) = env["downstream"].calls
    assert call[1]["recreate_dashboard"] is False


async def test_demo_prepare_warnings_demote_audit_to_error(env):
    env["downstream"].expect(
        "demo_prepare",
        _report(warnings=["engine1_master.xlsx: upload failed: locked"]),
    )
    async with await _client(env) as c:
        resp = await c.post("/api/demo/prepare", json={})
    # The reset keeps going and reports — HTTP stays 200; the audit row and
    # payload carry the warnings.
    assert resp.status_code == 200
    assert resp.json()["warnings"] == ["engine1_master.xlsx: upload failed: locked"]
    (row,) = [r for r in env["audit"].rows if r["action"] == "demo_prepare"]
    assert row["result"] == "error"
    assert "upload failed" in row["error"]
    assert row["payload"]["warnings"] == ["engine1_master.xlsx: upload failed: locked"]


async def test_demo_prepare_downstream_error_audits_and_502(env):
    env["downstream"].expect_error(
        "demo_prepare", DownstreamError("worker", 503, "supervisor not wired")
    )
    async with await _client(env) as c:
        resp = await c.post("/api/demo/prepare", json={})
    assert resp.status_code == 502
    assert resp.json()["code"] == "downstream"
    (row,) = [r for r in env["audit"].rows if r["action"] == "demo_prepare"]
    assert row["result"] == "error"
    assert "supervisor not wired" in row["error"]


async def test_demo_prepare_requires_auth(env):
    async with await _client(env, auth=False) as c:
        resp = await c.post("/api/demo/prepare", json={})
    assert resp.status_code == 401
    assert env["downstream"].calls == []
