"""Route tests for /api/actions: registry listing with resolved kill-switch
state, toggle (set-false / reset-true), 404 on unknown, and the audit
invariant. The routers import se_engine.actions, so the real REGISTRY (10
actions) and their actions.<name>.enabled setting definitions are live here."""

from __future__ import annotations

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


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


async def test_actions_require_auth(env):
    async with await _client(env, auth=False) as c:
        resp = await c.get("/api/actions")
    assert resp.status_code == 401


async def test_list_actions_defaults_enabled(env):
    env["session_factory"].enqueue([])  # no overrides in app.settings
    async with await _client(env) as c:
        resp = await c.get("/api/actions")
    assert resp.status_code == 200
    actions = {a["name"]: a for a in resp.json()["actions"]}
    # The full registered set, alphabetical, everything enabled by default.
    assert "query_table" in actions
    assert "insert_row" in actions
    assert list(actions) == sorted(actions)
    qt = actions["query_table"]
    assert qt["enabled"] is True
    assert qt["verb"] == "read"
    assert qt["permission_template"]
    assert isinstance(qt["input_schema"], dict)
    assert "properties" in qt["input_schema"]
    ins = actions["insert_row"]
    assert ins["verb"] == "write"
    assert "sharepoint_writeback" in ins["side_effects"]


async def test_list_actions_reflects_override(env):
    env["session_factory"].enqueue(
        [{"key": "actions.insert_row.enabled", "value": False,
          "updated_by": "admin", "updated_at": None}]
    )
    async with await _client(env) as c:
        resp = await c.get("/api/actions")
    actions = {a["name"]: a for a in resp.json()["actions"]}
    assert actions["insert_row"]["enabled"] is False
    assert actions["query_table"]["enabled"] is True


async def test_disable_action_sets_override_and_audits(env):
    async with await _client(env) as c:
        resp = await c.put(
            "/api/actions/insert_row",
            headers={"X-Request-ID": "01ACT_OFF"},
            json={"enabled": False},
        )
    assert resp.status_code == 200
    assert resp.json() == {"name": "insert_row", "enabled": False}
    rows = _audit_for(env, "01ACT_OFF")
    assert len(rows) == 1
    assert rows[0]["action"] == "action_toggle"
    assert rows[0]["resource"] == "action:insert_row"
    assert rows[0]["payload"] == {"enabled": False}


async def test_enable_action_resets_to_baseline(env):
    async with await _client(env) as c:
        resp = await c.put(
            "/api/actions/insert_row",
            headers={"X-Request-ID": "01ACT_ON"},
            json={"enabled": True},
        )
    assert resp.status_code == 200
    assert resp.json() == {"name": "insert_row", "enabled": True}
    rows = _audit_for(env, "01ACT_ON")
    assert len(rows) == 1
    assert rows[0]["payload"] == {"enabled": True}


async def test_toggle_unknown_action_404(env):
    async with await _client(env) as c:
        resp = await c.put("/api/actions/rm_rf", json={"enabled": False})
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_get_actions_does_not_audit(env):
    env["session_factory"].enqueue([])
    async with await _client(env) as c:
        resp = await c.get("/api/actions", headers={"X-Request-ID": "01ACT_GET"})
    assert resp.status_code == 200
    assert _audit_for(env, "01ACT_GET") == []
