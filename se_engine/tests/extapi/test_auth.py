"""Unit tests for /v1 key resolution (se_engine.extapi.auth.resolve_key).

Real code: resolve_key + the shared hash_token (imported from mcp.auth).
Faked: the DB session (canned row per SQL execution) — model of
tests/mcp/test_auth.py.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from se_engine.extapi.auth import TokenAuthError, hash_token, resolve_key

pytestmark = pytest.mark.asyncio


class _FakeResult:
    def __init__(self, row: Any) -> None:
        self._row = row

    def first(self) -> Any:
        return self._row


class _FakeSession:
    def __init__(self, row: Any) -> None:
        self._row = row
        self.bound: list[dict[str, Any]] = []

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def execute(self, stmt: Any, params: dict[str, Any]) -> _FakeResult:
        self.bound.append(params)
        return _FakeResult(self._row)


def _factory(row: Any) -> Any:
    session = _FakeSession(row)

    def make() -> _FakeSession:
        return session

    make.session = session  # type: ignore[attr-defined]
    return make


def _row(**overrides: Any) -> SimpleNamespace:
    base = dict(
        webex_email="svc-3-cx-tac-governance@se-engine.internal",
        actor_user_id=42,
        scopes=["api:read", "api:write"],
        expires_at=None,
        name="tac importer",
        engine="3-cx-tac-governance",
        key_id=5,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


async def test_resolve_valid_key_returns_principal_and_metadata() -> None:
    factory = _factory(_row())
    key = await resolve_key(factory, "pepper", "raw-secret")
    assert key.webex_email == "svc-3-cx-tac-governance@se-engine.internal"
    assert key.actor_user_id == 42
    assert key.scopes == ["api:read", "api:write"]
    assert key.name == "tac importer"
    assert key.engine == "3-cx-tac-governance"
    assert key.key_id == 5
    # The query binds the peppered HASH, never the raw secret.
    bound = factory.session.bound[0]
    assert bound["token_hash"] == hash_token("pepper", "raw-secret")
    assert "raw-secret" not in str(bound.values())
    # The hash is exposed for rate-limit bucketing only.
    assert key.token_hash == hash_token("pepper", "raw-secret")


async def test_resolve_empty_bearer_is_401_without_db() -> None:
    class _Boom:
        def __call__(self) -> Any:
            raise AssertionError("resolve must short-circuit before any DB work")

    with pytest.raises(TokenAuthError) as exc:
        await resolve_key(_Boom(), "pepper", "")
    assert exc.value.status == 401


async def test_resolve_unknown_key_is_401() -> None:
    with pytest.raises(TokenAuthError) as exc:
        await resolve_key(_factory(None), "pepper", "nope")
    assert exc.value.status == 401


async def test_resolve_expired_key_is_401() -> None:
    expired = _row(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    with pytest.raises(TokenAuthError) as exc:
        await resolve_key(_factory(expired), "pepper", "old")
    assert exc.value.status == 401


async def test_scope_check_semantics() -> None:
    key = await resolve_key(_factory(_row(scopes=["api:read"])), "p", "k")
    assert key.has_scope("api:read")
    assert not key.has_scope("api:write")
    assert key.has_scope("")  # empty required scope = no surface gate
