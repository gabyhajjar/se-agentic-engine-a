"""Route tests for POST /api/mbr/run (Lane P: playbook #14): downstream
``mbr_run`` call with the dry_run flag forwarded, the portal-side ``mbr_run``
audit row, error mapping, and the workflows-catalog trigger entry."""

from __future__ import annotations

from datetime import datetime, timezone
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


def _result(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "posted": True,
        "markdown": "## 📊 MBR exception ledger — 2026-07-07",
        "findings": [{"entity_key": "a"}, {"entity_key": "b"}],
        "tiles": {"open_funnel_usd": 500000},
        "closure": None,
    }
    base.update(over)
    return base


async def test_mbr_run_calls_worker_and_audits(env):
    env["downstream"].expect("mbr_run", _result())
    async with await _client(env) as c:
        resp = await c.post("/api/mbr/run", json={"dry_run": False},
                            headers={"X-Request-ID": "01MBR"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["posted"] is True
    assert body["markdown"].startswith("## 📊 MBR exception ledger")

    (call,) = env["downstream"].calls
    assert call[0] == "mbr_run"
    assert call[1]["dry_run"] is False
    assert call[1]["actor_email"] == "admin"

    (row,) = [r for r in env["audit"].rows if r["action"] == "mbr_run"]
    assert row["result"] == "ok"
    assert row["resource"] == "mbr:digest"
    assert row["payload"] == {"dry_run": False, "posted": True, "findings": 2}


async def test_mbr_run_dry_run_forwarded(env):
    env["downstream"].expect("mbr_run", _result(posted=False))
    async with await _client(env) as c:
        resp = await c.post("/api/mbr/run", json={"dry_run": True})
    assert resp.status_code == 200
    assert resp.json()["posted"] is False
    (call,) = env["downstream"].calls
    assert call[1]["dry_run"] is True
    (row,) = [r for r in env["audit"].rows if r["action"] == "mbr_run"]
    assert row["payload"]["dry_run"] is True


async def test_mbr_run_empty_body_is_a_real_run(env):
    env["downstream"].expect("mbr_run", _result())
    async with await _client(env) as c:
        resp = await c.post("/api/mbr/run")
    assert resp.status_code == 200
    (call,) = env["downstream"].calls
    assert call[1]["dry_run"] is False


async def test_mbr_run_downstream_error_audits_and_502(env):
    env["downstream"].expect_error(
        "mbr_run", DownstreamError("worker", 503, "mbr digest not wired")
    )
    async with await _client(env) as c:
        resp = await c.post("/api/mbr/run", json={"dry_run": False})
    assert resp.status_code == 502
    assert resp.json()["code"] == "downstream"
    (row,) = [r for r in env["audit"].rows if r["action"] == "mbr_run"]
    assert row["result"] == "error"
    assert "mbr digest not wired" in row["error"]


async def test_mbr_run_requires_auth(env):
    async with await _client(env, auth=False) as c:
        resp = await c.post("/api/mbr/run", json={})
    assert resp.status_code == 401
    assert env["downstream"].calls == []


async def test_workflows_catalog_has_mbr_trigger(env):
    env["session_factory"].enqueue(
        # 1st query: newest audit row per (action, resource).
        [
            {"action": "mbr_digest", "resource": "mbr:digest",
             "ts": datetime(2026, 7, 7, 9, 0, 0, tzinfo=timezone.utc),
             "result": "ok", "payload": {"findings": 14, "escalations": 3}},
        ],
        # 2nd query: import maps.
        [],
    )
    async with await _client(env) as c:
        resp = await c.get("/api/workflows")
    assert resp.status_code == 200
    jobs = {j["key"]: j for j in resp.json()["jobs"]}
    mbr = jobs["mbr"]
    assert mbr["kind"] == "trigger"
    assert mbr["title"] == "MBR exception ledger"
    assert mbr["last_run"]["ts"].startswith("2026-07-07T09:00")
    assert "findings=14" in mbr["last_run"]["summary"]
