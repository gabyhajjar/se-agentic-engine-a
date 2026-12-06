"""Route tests for /api/settings (P8-10): list, override, reset, validation,
unknown-key 404, auth, and the audit invariant on every mutation."""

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


async def test_settings_require_auth(env):
    async with await _client(env, auth=False) as c:
        resp = await c.get("/api/settings")
    assert resp.status_code == 401


async def test_list_settings_reports_definitions_and_overrides(env, monkeypatch):
    monkeypatch.delenv("MAX_TURNS", raising=False)
    env["session_factory"].enqueue(
        [{"key": "chat.max_turns", "value": 16, "updated_by": "admin",
          "updated_at": None}],
    )
    async with await _client(env) as c:
        resp = await c.get("/api/settings")
    assert resp.status_code == 200
    rows = {r["key"]: r for r in resp.json()["settings"]}
    assert rows["chat.max_turns"]["overridden"] is True
    assert rows["chat.max_turns"]["value"] == 16
    assert rows["features.nudges_enabled"]["overridden"] is False


async def test_put_setting_validates_persists_audits(env, monkeypatch):
    monkeypatch.delenv("POLL_INTERVAL_SECONDS", raising=False)
    async with await _client(env) as c:
        resp = await c.put("/api/settings/sync.poll_interval_seconds",
                           json={"value": "120"})
    assert resp.status_code == 200
    assert resp.json() == {"key": "sync.poll_interval_seconds", "value": 120,
                           "overridden": True}
    audits = [r for r in env["audit"].rows if r.get("action") == "setting_update"]
    assert audits and audits[-1]["result"] == "ok"
    assert audits[-1]["resource"] == "setting:sync.poll_interval_seconds"


async def test_put_setting_rejects_invalid_value(env):
    async with await _client(env) as c:
        resp = await c.put("/api/settings/sync.poll_interval_seconds",
                           json={"value": 5})
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"
    audits = [r for r in env["audit"].rows if r.get("action") == "setting_update"]
    assert audits and audits[-1]["result"] == "error"


async def test_put_unknown_key_404(env):
    async with await _client(env) as c:
        resp = await c.put("/api/settings/not.a.key", json={"value": 1})
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_delete_resets_and_audits(env):
    async with await _client(env) as c:
        resp = await c.delete("/api/settings/features.nudges_enabled")
    assert resp.status_code == 200
    assert resp.json() == {"key": "features.nudges_enabled", "overridden": False}
    audits = [r for r in env["audit"].rows if r.get("action") == "setting_reset"]
    assert audits and audits[-1]["result"] == "ok"
