"""Portal /api/api-keys — mint / list / role-edit / revoke for /v1 keys.

Real code: the api_keys router end-to-end (middleware, validation, audit
invariant, secret hygiene) + the real mint core. Faked: DB (StubSessionFactory
canned cursors in execute order), Redis, downstream (records the authz flush),
audit (CollectingAuditWriter).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio

_NOW = datetime(2026, 7, 21, 8, 0, tzinfo=timezone.utc)


def _client(env: dict[str, Any]) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"],
    )


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


async def test_mint_service_account_key(env: dict[str, Any]) -> None:
    sf = env["session_factory"]
    # execute order: role-exists, INSERT users, INSERT user_roles, mint
    # user-exists, mint INSERT RETURNING.
    sf.enqueue(1, None, None, 1, {"id": 11, "created_at": _NOW, "expires_at": None})

    async with _client(env) as client:
        r = await client.post(
            "/api/api-keys",
            json={
                "name": "TAC importer",
                "engine": "3-cx-tac-governance",
                "service_account": True,
                "roles": ["analyst"],
                "scopes": ["api:read", "api:write"],
            },
            headers={"X-Request-ID": "rid-mint-1"},
        )
    assert r.status_code == 201, r.text
    body = r.json()
    # The RAW key appears exactly once, in this response; never a hash.
    assert body["key"]
    assert "token_hash" not in r.text
    assert body["webex_email"] == "svc-3-cx-tac-governance@se-engine.internal"
    assert body["service_account"] is True
    assert body["roles"] == ["analyst"]
    assert body["scopes"] == ["api:read", "api:write"]

    # The mint INSERT bound the hash, not the raw secret.
    inserts = sf.statements("INSERT INTO app.api_tokens")
    assert len(inserts) == 1
    params = inserts[0][1]
    assert params["name"] == "TAC importer"
    assert params["engine"] == "3-cx-tac-governance"
    assert body["key"] not in str(params.values())

    # Role change flushed the worker authz cache.
    flushes = [c for c in env["downstream"].calls if c[0] == "worker_flush_authz"]
    assert len(flushes) == 1
    assert flushes[0][1]["email"] == "svc-3-cx-tac-governance@se-engine.internal"

    # Exactly ONE audit row; metadata only — no raw key.
    rows = _audit_for(env, "rid-mint-1")
    assert len(rows) == 1
    assert rows[0]["action"] == "mint_api_key"
    assert rows[0]["result"] == "ok"
    assert body["key"] not in str(rows[0])


async def test_mint_rejects_non_canonical_engine(env: dict[str, Any]) -> None:
    async with _client(env) as client:
        r = await client.post(
            "/api/api-keys",
            json={"name": "x", "engine": "not-a-tenant", "service_account": True},
            headers={"X-Request-ID": "rid-badengine"},
        )
    assert r.status_code == 400
    assert r.json()["code"] == "validation"
    assert env["session_factory"].executed == []  # rejected before any DB work
    assert _audit_for(env, "rid-badengine") == []


async def test_mint_rejects_bad_scopes_and_missing_principal(env: dict[str, Any]) -> None:
    async with _client(env) as client:
        r = await client.post(
            "/api/api-keys",
            json={
                "name": "x",
                "engine": "3-cx-tac-governance",
                "service_account": True,
                "scopes": ["mcp:read"],
            },
        )
        assert r.status_code == 400
        r = await client.post(
            "/api/api-keys", json={"name": "x", "engine": "3-cx-tac-governance"}
        )
        assert r.status_code == 400
        r = await client.post(
            "/api/api-keys",
            json={
                "name": "x",
                "engine": "3-cx-tac-governance",
                "webex_email": "a@b.c",
                "service_account": True,
            },
        )
        assert r.status_code == 400


async def test_human_key_with_roles_is_rejected_no_grant(env: dict[str, Any]) -> None:
    # A key bound to a HUMAN must NOT be able to grant that person roles here —
    # that would widen their platform-wide access, not just the key's, with no
    # undo on revoke. The mint is rejected BEFORE any DB work.
    async with _client(env) as client:
        r = await client.post(
            "/api/api-keys",
            json={
                "name": "sneaky",
                "engine": "2-partner-acceleration",
                "webex_email": "alice@cisco.com",
                "roles": ["admin"],
            },
            headers={"X-Request-ID": "rid-human-roles"},
        )
    assert r.status_code == 400
    assert "human-bound" in r.json()["message"]
    # Nothing touched the DB — no user_roles INSERT, no token mint.
    assert env["session_factory"].executed == []
    assert _audit_for(env, "rid-human-roles") == []


async def test_human_key_without_roles_is_allowed(env: dict[str, Any]) -> None:
    # mint's user-exists probe → row; mint INSERT RETURNING.
    env["session_factory"].enqueue(1, {"id": 3, "created_at": _NOW, "expires_at": None})
    async with _client(env) as client:
        r = await client.post(
            "/api/api-keys",
            json={
                "name": "alice read key",
                "engine": "2-partner-acceleration",
                "webex_email": "alice@cisco.com",
                "scopes": ["api:read"],
            },
            headers={"X-Request-ID": "rid-human-ok"},
        )
    assert r.status_code == 201
    assert r.json()["service_account"] is False
    # No user_roles writes for a human-bound key.
    assert env["session_factory"].statements("INSERT INTO app.user_roles") == []


async def test_mint_unknown_role_is_400(env: dict[str, Any]) -> None:
    env["session_factory"].enqueue(None)  # role-exists probe → no row
    async with _client(env) as client:
        r = await client.post(
            "/api/api-keys",
            json={
                "name": "x",
                "engine": "3-cx-tac-governance",
                "service_account": True,
                "roles": ["ghost"],
            },
        )
    assert r.status_code == 400
    assert "ghost" in r.json()["message"]


async def test_mint_unknown_user_is_404_and_audited(env: dict[str, Any]) -> None:
    env["session_factory"].enqueue(None)  # mint's user-exists probe → no row
    async with _client(env) as client:
        r = await client.post(
            "/api/api-keys",
            json={
                "name": "x",
                "engine": "3-cx-tac-governance",
                "webex_email": "ghost@cisco.com",
            },
            headers={"X-Request-ID": "rid-ghost"},
        )
    assert r.status_code == 404
    rows = _audit_for(env, "rid-ghost")
    assert len(rows) == 1
    assert rows[0]["result"] == "error"


async def test_list_never_leaks_hash(env: dict[str, Any]) -> None:
    env["session_factory"].enqueue(
        [
            {
                "id": 11,
                "name": "TAC importer",
                "engine": "3-cx-tac-governance",
                "webex_email": "svc-3-cx-tac-governance@se-engine.internal",
                "scopes": ["api:read"],
                "created_at": _NOW,
                "expires_at": None,
                "last_used_at": None,
                "user_active": True,
                "roles": ["analyst"],
            }
        ]
    )
    async with _client(env) as client:
        r = await client.get("/api/api-keys", headers={"X-Request-ID": "rid-list"})
    assert r.status_code == 200
    body = r.json()
    assert body["keys"][0]["service_account"] is True
    assert body["keys"][0]["roles"] == ["analyst"]
    assert "8-data-integrations-platform" in body["engines"]
    assert "token_hash" not in r.text
    # The SELECT itself never touches token_hash.
    selects = env["session_factory"].statements("FROM app.api_tokens")
    assert all("token_hash" not in s for s, _ in selects)
    # Plain read → no audit row.
    assert _audit_for(env, "rid-list") == []


async def test_set_roles_guarded_to_service_accounts(env: dict[str, Any]) -> None:
    env["session_factory"].enqueue({"webex_email": "alice@cisco.com"})
    async with _client(env) as client:
        r = await client.put(
            "/api/api-keys/11/roles",
            json={"roles": ["analyst"]},
            headers={"X-Request-ID": "rid-human"},
        )
    assert r.status_code == 409
    assert _audit_for(env, "rid-human") == []


async def test_set_roles_replaces_and_flushes(env: dict[str, Any]) -> None:
    sf = env["session_factory"]
    # SELECT webex_email; role-exists; DELETE user_roles; INSERT user_roles.
    sf.enqueue(
        {"webex_email": "svc-3-cx-tac-governance@se-engine.internal"}, 1, None, None
    )
    async with _client(env) as client:
        r = await client.put(
            "/api/api-keys/11/roles",
            json={"roles": ["se"]},
            headers={"X-Request-ID": "rid-roles"},
        )
    assert r.status_code == 200, r.text
    assert r.json()["roles"] == ["se"]
    assert len(sf.statements("DELETE FROM app.user_roles")) == 1
    flushes = [c for c in env["downstream"].calls if c[0] == "worker_flush_authz"]
    assert len(flushes) == 1
    rows = _audit_for(env, "rid-roles")
    assert len(rows) == 1
    assert rows[0]["action"] == "api_key_roles_set"


async def test_revoke_deletes_and_audits(env: dict[str, Any]) -> None:
    env["session_factory"].enqueue(
        {"webex_email": "svc-3-cx-tac-governance@se-engine.internal", "name": "TAC"}
    )
    async with _client(env) as client:
        r = await client.delete(
            "/api/api-keys/11", headers={"X-Request-ID": "rid-revoke"}
        )
    assert r.status_code == 200
    assert r.json() == {"id": 11, "revoked": True}
    rows = _audit_for(env, "rid-revoke")
    assert len(rows) == 1
    assert rows[0]["action"] == "revoke_api_key"


async def test_revoke_missing_is_404(env: dict[str, Any]) -> None:
    env["session_factory"].enqueue(None)
    async with _client(env) as client:
        r = await client.delete("/api/api-keys/999", headers={"X-Request-ID": "rid-404"})
    assert r.status_code == 404
    assert _audit_for(env, "rid-404") == []
