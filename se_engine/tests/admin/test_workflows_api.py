"""Route tests for GET /api/workflows: background roles + triggers, last_run
folded from the latest audit.events row per action key, per-map import
triggers matched on the map's target table. Read-only — never audits."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio


async def _client(env: dict[str, Any], auth: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"] if auth else None,
    )


def _ts(minute: int) -> datetime:
    return datetime(2026, 7, 6, 12, minute, 0, tzinfo=timezone.utc)


async def test_workflows_lists_jobs_with_last_runs(env):
    env["session_factory"].enqueue(
        # 1st query: newest audit row per (action, resource).
        [
            {"action": "sync_ingested", "resource": "table:funnel",
             "ts": _ts(5), "result": "ok",
             "payload": {"rows_added": 3, "rows_changed": 1}},
            {"action": "nudges_sent", "resource": "rules:scan",
             "ts": _ts(10), "result": "ok", "payload": {"nudges": 2}},
            {"action": "import_completed", "resource": "table:funnel",
             "ts": _ts(15), "result": "ok",
             "payload": '{"file": "export.xlsx", "rows_written": 20}'},
            {"action": "prompt_reload", "resource": "prompts:x",
             "ts": _ts(2), "result": "ok", "payload": None},
        ],
        # 2nd query: import maps.
        [
            {"name": "sfdc_funnel", "enabled": True,
             "spec": {"target_table": "funnel", "header_map": {}}},
            {"name": "members_import", "enabled": False,
             "spec": '{"target_table": "members", "header_map": {}}'},
        ],
    )
    async with await _client(env) as c:
        resp = await c.get("/api/workflows", headers={"X-Request-ID": "01WF"})
    assert resp.status_code == 200
    jobs = {j["key"]: j for j in resp.json()["jobs"]}

    # Background roles present.
    assert jobs["sync_ingester"]["kind"] == "background"
    assert jobs["rules_engine"]["kind"] == "background"
    assert jobs["orchestrator"]["last_run"] is None

    # last_run folded from the audit rows.
    ingester = jobs["sync_ingester"]["last_run"]
    assert ingester["result"] == "ok"
    assert ingester["ts"].startswith("2026-07-06T12:05")
    assert "rows_added=3" in ingester["summary"]

    # Triggers.
    assert jobs["rules_scan"]["kind"] == "trigger"
    assert jobs["rules_scan"]["last_run"]["ts"].startswith("2026-07-06T12:10")
    assert jobs["prompts_reload"]["last_run"]["result"] == "ok"
    assert jobs["poll_all"]["last_run"] is None  # no sync_poll_now row
    assert jobs["taxonomy_propagate"]["last_run"] is None

    # Per-map import triggers: matched on the map's target table; the map
    # whose target has no import rows gets last_run null; a disabled map is
    # flagged in the title.
    sfdc = jobs["import:sfdc_funnel"]
    assert sfdc["kind"] == "trigger"
    assert sfdc["last_run"]["ts"].startswith("2026-07-06T12:15")
    members = jobs["import:members_import"]
    assert members["last_run"] is None
    assert "disabled" in members["title"]

    # Read invariant: no audit row.
    assert [r for r in env["audit"].rows if r.get("request_id") == "01WF"] == []


async def test_workflows_empty_audit_all_null(env):
    env["session_factory"].enqueue([], [])
    async with await _client(env) as c:
        resp = await c.get("/api/workflows")
    assert resp.status_code == 200
    jobs = resp.json()["jobs"]
    assert all(j["last_run"] is None for j in jobs)
    keys = {j["key"] for j in jobs}
    assert {"orchestrator", "sync_detector", "sync_ingester", "sync_writeback",
            "rules_engine", "dashboard_sweep", "rules_scan", "poll_all",
            "prompts_reload", "taxonomy_propagate"} <= keys


async def test_workflows_requires_auth(env):
    async with await _client(env, auth=False) as c:
        resp = await c.get("/api/workflows")
    assert resp.status_code == 401
