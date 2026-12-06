"""Mint core round-trip: a minted token RESOLVES back through ``mcp.auth``.

No real Postgres is available in the unit suite (every other DB test fakes it), so
these tests drive mint AND resolve through ONE shared in-memory ``_Store`` via a
fake session that dispatches on the (fixed) SQL text. That still proves the
load-bearing contract end to end: mint hashes ``sha256(pepper||raw)`` and stores
ONLY the hash + email/scopes; resolve re-hashes the same raw with the same pepper,
finds the row, and returns the right principal. Revoke (DELETE by id) then makes
resolve fail.
"""

from __future__ import annotations

import types
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import text

from se_engine.mcp.auth import (
    TokenAuthError,
    hash_token,
    resolve_token,
)
from se_engine.mcp.mint import (
    UnknownUserError,
    mint_api_token,
    mint_api_token_row,
)

_UNSET = object()


# ── a shared in-memory store + a fake session that mint AND resolve talk to ────


class _Store:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}  # email -> {id, active}
        self.tokens: dict[str, dict[str, Any]] = {}  # token_hash -> row
        self.seq = 0


class _Result:
    def __init__(self, *, scalar: Any = _UNSET, mapping: Any = None, row: Any = _UNSET) -> None:
        self._scalar = scalar
        self._mapping = mapping
        self._row = row

    def scalar_one_or_none(self) -> Any:
        return None if self._scalar is _UNSET else self._scalar

    def mappings(self) -> "_Result":
        return self

    def one(self) -> Any:
        assert self._mapping is not None
        return self._mapping

    def first(self) -> Any:
        return None if self._row is _UNSET else self._row


class _Session:
    def __init__(self, store: _Store) -> None:
        self.store = store

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *_: Any) -> bool:
        return False

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(getattr(stmt, "text", stmt))
        p = params or {}
        s = self.store

        if "INSERT INTO app.api_tokens" in sql:
            s.seq += 1
            created = datetime.now(timezone.utc)
            s.tokens[p["token_hash"]] = {
                "id": s.seq,
                "webex_email": p["webex_email"],
                "scopes": list(p["scopes"]),
                "expires_at": p["expires_at"],
                "created_at": created,
            }
            return _Result(mapping={"id": s.seq, "created_at": created, "expires_at": p["expires_at"]})

        if "DELETE FROM app.api_tokens" in sql:
            removed: str | None = None
            for h, r in list(s.tokens.items()):
                if r["id"] == p["id"]:
                    removed = r["webex_email"]
                    del s.tokens[h]
            return _Result(row=(removed,) if removed is not None else _UNSET)

        if "app.api_tokens" in sql and "JOIN app.users" in sql:  # resolve
            r = s.tokens.get(p["token_hash"])
            if r is None:
                return _Result(row=None)
            u = s.users.get(r["webex_email"])
            if not u or not u.get("active", True):
                return _Result(row=None)
            return _Result(
                row=types.SimpleNamespace(
                    webex_email=r["webex_email"],
                    actor_user_id=u["id"],
                    scopes=list(r["scopes"]),
                    expires_at=r["expires_at"],
                )
            )

        if "FROM app.users" in sql:  # existence check
            return _Result(scalar=1 if p.get("email") in s.users else None)

        raise AssertionError(f"unexpected SQL: {sql!r}")

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


# ── round-trip proofs ─────────────────────────────────────────────────────────


async def test_mint_resolve_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_TOKEN_PEPPER", "rt-pepper")
    store = _Store()
    store.users["alice@example.com"] = {"id": 7, "active": True}

    def factory() -> _Session:
        return _Session(store)

    async with _Session(store) as s:
        raw = await mint_api_token(
            s, webex_email="alice@example.com", scopes=["mcp:read"], expires_at=None
        )
        await s.commit()

    # Only the HASH is stored — never the raw token.
    assert isinstance(raw, str) and raw
    assert raw not in store.tokens
    assert hash_token("rt-pepper", raw) in store.tokens

    # The minted token resolves to the right principal + scopes.
    resolved = await resolve_token(factory, "rt-pepper", raw)
    assert resolved.webex_email == "alice@example.com"
    assert resolved.actor_user_id == 7
    assert resolved.scopes == ["mcp:read"]


async def test_mint_unknown_user_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_TOKEN_PEPPER", "rt-pepper")
    store = _Store()  # no users at all
    async with _Session(store) as s:
        with pytest.raises(UnknownUserError):
            await mint_api_token(
                s, webex_email="ghost@example.com", scopes=["mcp:read"], expires_at=None
            )
    assert store.tokens == {}  # nothing was inserted


async def test_revoke_then_resolve_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_TOKEN_PEPPER", "rt-pepper")
    store = _Store()
    store.users["bob@example.com"] = {"id": 9, "active": True}

    def factory() -> _Session:
        return _Session(store)

    async with _Session(store) as s:
        minted = await mint_api_token_row(
            s, webex_email="bob@example.com", scopes=["mcp:read"], expires_at=None
        )
        await s.commit()

    # Resolves before revoke.
    resolved = await resolve_token(factory, "rt-pepper", minted.raw)
    assert resolved.actor_user_id == 9

    # Revoke by id — the exact DELETE the admin route runs.
    async with _Session(store) as s:
        await s.execute(
            text("DELETE FROM app.api_tokens WHERE id = :id RETURNING webex_email"),
            {"id": minted.id},
        )
        await s.commit()

    # Now resolution fails (401).
    with pytest.raises(TokenAuthError):
        await resolve_token(factory, "rt-pepper", minted.raw)
