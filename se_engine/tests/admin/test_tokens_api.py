"""Admin token API: mint / list / revoke over the app_admin stub session.

Uses the shared ``env`` fixture (StubSessionFactory + CollectingAuditWriter +
valid session cookie). Proves: POST returns the raw token ONCE (never the hash),
GET never leaks hash/raw, DELETE revokes, unknown user → 404, bad input → 400,
and each mutation writes exactly one audit row.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _client(env: dict[str, Any]) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"],
    )


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


# ── POST /api/tokens ──────────────────────────────────────────────────────────


async def test_mint_returns_raw_once_and_audits(env):
    # existence check → 1 (user exists); INSERT ... RETURNING → id/created/expires
    env["session_factory"].enqueue(
        1,
        {"id": 5, "created_at": _now(), "expires_at": None},
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tokens",
            headers={"X-Request-ID": "01TEST_MINT"},
            json={"webex_email": "alice@x.com"},
        )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    # raw token shown once; the hash must never appear anywhere.
    assert isinstance(body["token"], str) and body["token"]
    assert "hash" not in body and "token_hash" not in body
    assert body["id"] == 5
    assert body["webex_email"] == "alice@x.com"
    assert body["scopes"] == ["mcp:read"]  # defaulted
    assert body["expires_at"] is None

    rows = _audit_for(env, "01TEST_MINT")
    assert len(rows) == 1
    assert rows[0]["action"] == "mint_api_token"
    assert rows[0]["result"] == "ok"
    assert rows[0]["resource"] == "user:alice@x.com"
    # the audit payload records metadata only — never the secret.
    assert "token" not in rows[0].get("payload", {})
    assert "token_hash" not in rows[0].get("payload", {})


async def test_mint_honours_scopes_and_expiry(env):
    expires = _now()
    env["session_factory"].enqueue(
        1,
        {"id": 6, "created_at": _now(), "expires_at": expires},
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tokens",
            headers={"X-Request-ID": "01TEST_MINT2"},
            json={"webex_email": "bob@x.com", "scopes": ["mcp:read", "mcp:admin"],
                  "expires_days": 30},
        )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["scopes"] == ["mcp:read", "mcp:admin"]
    assert body["expires_at"] == expires.isoformat()


async def test_mint_unknown_user_404_and_error_audit(env):
    env["session_factory"].enqueue(None)  # existence check → no such user
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tokens",
            headers={"X-Request-ID": "01TEST_MINT404"},
            json={"webex_email": "ghost@x.com"},
        )
    assert resp.status_code == 404, resp.text
    assert resp.json()["code"] == "not_found"
    rows = _audit_for(env, "01TEST_MINT404")
    assert len(rows) == 1
    assert rows[0]["action"] == "mint_api_token"
    assert rows[0]["result"] == "error"


async def test_mint_bad_expires_days_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tokens",
            headers={"X-Request-ID": "01TEST_MINTBAD"},
            json={"webex_email": "alice@x.com", "expires_days": 0},
        )
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "validation"
    # bad input never reaches the mint → no audit row.
    assert _audit_for(env, "01TEST_MINTBAD") == []


# ── GET /api/tokens ───────────────────────────────────────────────────────────


async def test_list_never_leaks_hash_or_raw(env):
    # DB rows carry token_hash; the route must project it away.
    env["session_factory"].enqueue(
        [
            {
                "id": 1,
                "webex_email": "alice@x.com",
                "scopes": ["mcp:read"],
                "created_at": _now(),
                "expires_at": None,
                "last_used_at": None,
                "token_hash": "DEADBEEF-should-never-surface",
            },
            {
                "id": 2,
                "webex_email": "bob@x.com",
                "scopes": ["mcp:read"],
                "created_at": _now(),
                "expires_at": None,
                "last_used_at": _now(),
                "token_hash": "ANOTHER-secret-hash",
            },
        ]
    )
    async with await _client(env) as c:
        resp = await c.get("/api/tokens", headers={"X-Request-ID": "01TEST_LISTTOK"})
    assert resp.status_code == 200, resp.text
    items = resp.json()
    assert isinstance(items, list) and len(items) == 2
    for item in items:
        assert set(item) == {
            "id", "webex_email", "scopes", "created_at", "expires_at", "last_used_at"
        }
        assert "token" not in item and "token_hash" not in item
    # read-only: no audit row for a list.
    assert _audit_for(env, "01TEST_LISTTOK") == []


# ── DELETE /api/tokens/{id} ───────────────────────────────────────────────────


async def test_revoke_deletes_and_audits(env):
    env["session_factory"].enqueue([{"webex_email": "alice@x.com"}])  # RETURNING row
    async with await _client(env) as c:
        resp = await c.delete(
            "/api/tokens/5", headers={"X-Request-ID": "01TEST_REVOKE"}
        )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"id": 5, "revoked": True}
    rows = _audit_for(env, "01TEST_REVOKE")
    assert len(rows) == 1
    assert rows[0]["action"] == "revoke_api_token"
    assert rows[0]["resource"] == "user:alice@x.com"
    assert rows[0]["payload"] == {"token_id": 5}


async def test_revoke_missing_404(env):
    env["session_factory"].enqueue([])  # RETURNING → no row
    async with await _client(env) as c:
        resp = await c.delete(
            "/api/tokens/999", headers={"X-Request-ID": "01TEST_REVOKE404"}
        )
    assert resp.status_code == 404, resp.text
    assert _audit_for(env, "01TEST_REVOKE404") == []
