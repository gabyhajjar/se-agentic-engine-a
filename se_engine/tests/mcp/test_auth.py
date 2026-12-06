"""Bearer-token auth: hashing + resolution (R5 static hashed tokens)."""

from __future__ import annotations

import types
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from se_engine.mcp.auth import (
    ResolvedToken,
    TokenAuthError,
    hash_token,
    resolve_token,
)


# ── a fake app_ro session that returns one canned row (or None) ──────────────


class _FakeResult:
    def __init__(self, row: Any) -> None:
        self._row = row

    def first(self) -> Any:
        return self._row


class _FakeSession:
    def __init__(self, row: Any, sink: list[dict[str, Any]]) -> None:
        self._row = row
        self._sink = sink

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *_: Any) -> bool:
        return False

    async def execute(self, _stmt: Any, params: dict[str, Any]) -> _FakeResult:
        self._sink.append(params)
        return _FakeResult(self._row)


def _factory(row: Any, sink: list[dict[str, Any]] | None = None):
    sink = sink if sink is not None else []

    def make() -> _FakeSession:
        return _FakeSession(row, sink)

    return make, sink


def _row(**over: Any) -> types.SimpleNamespace:
    base = {
        "webex_email": "alice@example.com",
        "actor_user_id": 7,
        "scopes": ["mcp:read"],
        "expires_at": None,
    }
    base.update(over)
    return types.SimpleNamespace(**base)


# ── hashing ──────────────────────────────────────────────────────────────────


def test_hash_token_is_deterministic() -> None:
    assert hash_token("pep", "raw") == hash_token("pep", "raw")


def test_hash_token_depends_on_pepper_and_token() -> None:
    assert hash_token("pep1", "raw") != hash_token("pep2", "raw")
    assert hash_token("pep", "raw1") != hash_token("pep", "raw2")
    # sha256 hex is 64 chars
    assert len(hash_token("pep", "raw")) == 64


# ── resolution ───────────────────────────────────────────────────────────────


async def test_resolve_valid_token_returns_principal() -> None:
    factory, sink = _factory(_row())
    resolved = await resolve_token(factory, "pep", "raw-token")
    assert resolved == ResolvedToken("alice@example.com", 7, ["mcp:read"])
    # the query was parameterized on the peppered hash — never the raw token
    assert sink[0]["token_hash"] == hash_token("pep", "raw-token")
    assert "raw-token" not in str(sink[0]["token_hash"])


async def test_resolve_unknown_token_401() -> None:
    factory, _ = _factory(None)
    with pytest.raises(TokenAuthError) as ei:
        await resolve_token(factory, "pep", "nope")
    assert ei.value.status == 401


async def test_resolve_expired_token_401() -> None:
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    factory, _ = _factory(_row(expires_at=past))
    with pytest.raises(TokenAuthError) as ei:
        await resolve_token(factory, "pep", "raw")
    assert ei.value.status == 401


async def test_resolve_future_expiry_ok() -> None:
    future = datetime.now(timezone.utc) + timedelta(hours=1)
    factory, _ = _factory(_row(expires_at=future))
    resolved = await resolve_token(factory, "pep", "raw")
    assert resolved.webex_email == "alice@example.com"


async def test_resolve_empty_token_401_without_db() -> None:
    factory, sink = _factory(_row())
    with pytest.raises(TokenAuthError) as ei:
        await resolve_token(factory, "pep", "")
    assert ei.value.status == 401
    assert sink == []  # short-circuits before any query


def test_resolved_token_scope_check() -> None:
    t = ResolvedToken("a@x.com", 1, ["mcp:read"])
    assert t.has_scope("mcp:read")
    assert not t.has_scope("mcp:write")
    assert t.has_scope("")  # empty required scope = no surface gate
