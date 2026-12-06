"""Route tests for /api/dictionary/keys: list, mint (slug + compiling pattern +
closed sql_type), 409 on existing, edit, and the audit invariant."""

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


def _audit_for(env: dict[str, Any], action: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("action") == action]


async def test_list_keys(env):
    env["session_factory"].enqueue(
        [
            {"name": "deal_id", "pattern": r"^D-\d{5}$", "sql_type": "TEXT",
             "minted_by": "platform", "description": "internal funnel key",
             "updated_by": None, "updated_at": None},
        ]
    )
    async with await _client(env) as c:
        resp = await c.get("/api/dictionary/keys")
    assert resp.status_code == 200
    keys = resp.json()["keys"]
    assert keys[0]["name"] == "deal_id"
    assert keys[0]["pattern"] == r"^D-\d{5}$"


async def test_create_key_ok_audits(env):
    env["session_factory"].enqueue(None, None)  # conflict check, INSERT
    async with await _client(env) as c:
        resp = await c.post(
            "/api/dictionary/keys",
            headers={"X-Request-ID": "01KEY_ADD"},
            json={"name": "capture_id", "pattern": r"^C-\d{4}$"},
        )
    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "capture_id"
    assert body["sql_type"] == "TEXT"  # default
    rows = [r for r in env["audit"].rows if r.get("request_id") == "01KEY_ADD"]
    assert len(rows) == 1
    assert rows[0]["action"] == "dictionary_key_add"
    assert rows[0]["result"] == "ok"


async def test_create_key_bad_slug_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/dictionary/keys",
            json={"name": "Bad Name", "pattern": "^x$"},
        )
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"
    rows = _audit_for(env, "dictionary_key_add")
    assert rows and rows[-1]["result"] == "error"


async def test_create_key_non_compiling_pattern_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/dictionary/keys",
            json={"name": "bad_pattern", "pattern": "([unclosed"},
        )
    assert resp.status_code == 400
    assert "pattern" in resp.json()["message"]


async def test_create_key_bad_sql_type_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/dictionary/keys",
            json={"name": "k1", "pattern": "^x$", "sql_type": "VARCHAR"},
        )
    assert resp.status_code == 400


async def test_create_key_conflict_409(env):
    env["session_factory"].enqueue("deal_id")  # conflict check finds a row
    async with await _client(env) as c:
        resp = await c.post(
            "/api/dictionary/keys",
            json={"name": "deal_id", "pattern": "^x$"},
        )
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"
    rows = _audit_for(env, "dictionary_key_add")
    assert rows and rows[-1]["result"] == "error"


async def test_edit_key_ok_audits(env):
    env["session_factory"].enqueue("deal_id")  # UPDATE ... RETURNING name
    async with await _client(env) as c:
        resp = await c.put(
            "/api/dictionary/keys/deal_id",
            headers={"X-Request-ID": "01KEY_EDIT"},
            json={"pattern": r"^D-\d{6}$", "description": "widened"},
        )
    assert resp.status_code == 200
    assert sorted(resp.json()["updated"]) == ["description", "pattern"]
    rows = [r for r in env["audit"].rows if r.get("request_id") == "01KEY_EDIT"]
    assert len(rows) == 1
    assert rows[0]["action"] == "dictionary_key_edit"


async def test_edit_key_bad_pattern_400(env):
    async with await _client(env) as c:
        resp = await c.put(
            "/api/dictionary/keys/deal_id", json={"pattern": "([unclosed"}
        )
    assert resp.status_code == 400


async def test_edit_key_unknown_404(env):
    env["session_factory"].enqueue(None)  # UPDATE matches nothing
    async with await _client(env) as c:
        resp = await c.put(
            "/api/dictionary/keys/ghost", json={"description": "x"}
        )
    assert resp.status_code == 404


async def test_edit_key_no_fields_400(env):
    async with await _client(env) as c:
        resp = await c.put("/api/dictionary/keys/deal_id", json={})
    assert resp.status_code == 400
