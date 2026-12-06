"""Shared fixtures + fakes for se_engine.mcp tests.

The MCP layer is a THIN adapter over the real ``se_engine.actions.dispatch``. So
tests exercise the REAL dispatch (validation + permission-template + authz + audit)
and only fake the leaves the other se_engine tests fake: the DB (the action
handler is monkeypatched to a canned, DB-free coroutine), authz (a small stub),
and the audit writer (a recorder). Token resolution (the one DB read the MCP layer
itself owns) is faked by monkeypatching ``se_engine.mcp.routes.resolve_token``.
"""

from __future__ import annotations

import types
from typing import Any, Callable

import pytest
from fastapi import FastAPI

from se_engine.actions import REGISTRY
from se_engine.mcp.auth import ResolvedToken, TokenAuthError
from se_engine.mcp.routes import router


class FakeAudit:
    """Records every ``write(...)`` — the assertion target for "audit every call"."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def write(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    async def aclose(self) -> None:
        return None

    def results(self) -> list[str]:
        return [c.get("result") for c in self.calls]


class FakeAuthz:
    """`allows` returns a fixed decision; records the (email, verb, resource) it saw."""

    def __init__(self, allow: bool = True) -> None:
        self.allow = allow
        self.seen: list[tuple[str, str, str]] = []

    async def allows(self, email: str, verb: str, resource: str) -> bool:
        self.seen.append((email, verb, resource))
        return self.allow


def make_settings(**overrides: Any) -> types.SimpleNamespace:
    base: dict[str, Any] = {
        "MCP_TOKEN_PEPPER": "test-pepper",
        "MCP_REQUIRED_SCOPE": "mcp:read",
        "MCP_ROW_CAP": 100,
        # High default so the limiter never bites the non-rate-limit tests; the
        # rate-limit tests override it (and supply a real fakeredis) explicitly.
        "MCP_RATE_LIMIT_PER_MINUTE": 120,
    }
    base.update(overrides)
    return types.SimpleNamespace(**base)


def build_app(
    *,
    authz: FakeAuthz | None = None,
    audit: FakeAudit | None = None,
    settings: types.SimpleNamespace | None = None,
    redis: Any = None,
) -> FastAPI:
    """A bare app with just the MCP router + app.state leaves (no lifespan).

    ``redis`` defaults to ``None`` (the in-app rate limiter then fails open, so the
    non-rate-limit tests are unaffected); the rate-limit tests pass a real
    ``fakeredis.aioredis.FakeRedis()`` to exercise the counter."""
    app = FastAPI()
    app.include_router(router)
    app.state.authz = authz or FakeAuthz()
    app.state.audit = audit or FakeAudit()
    app.state.settings = settings or make_settings()
    # session_factory is only touched by the real resolve_token, which tests fake;
    # a sentinel is enough to satisfy the argument passing.
    app.state.session_factory = lambda: None
    app.state.table_registry = object()
    app.state.redis = redis
    return app


def patch_handler(
    monkeypatch: pytest.MonkeyPatch, action_name: str, fake_fn: Callable[..., Any]
) -> None:
    """Replace a registered action's handler fn with a canned, DB-free coroutine,
    keeping the REAL input_model validation + authz + audit around it."""
    monkeypatch.setattr(REGISTRY[action_name], "fn", fake_fn)


def valid_token_resolver(
    *, email: str = "alice@example.com", user_id: int = 7, scopes: list[str] | None = None
) -> Callable[..., Any]:
    """A fake ``resolve_token``: 'good' → a valid token, 'noscope' → a token missing
    the surface scope (→ 403 in _authenticate), anything else → 401."""

    async def _resolve(session_factory: Any, pepper: str, raw_token: str) -> ResolvedToken:
        if raw_token == "good":
            return ResolvedToken(email, user_id, scopes or ["mcp:read"])
        if raw_token == "noscope":
            return ResolvedToken(email, user_id, [])
        raise TokenAuthError("unknown token", status=401)

    return _resolve


def multi_token_resolver(valid: set[str]) -> Callable[..., Any]:
    """A fake ``resolve_token`` where every bearer in ``valid`` authenticates as its
    OWN principal (distinct email/user_id per raw token). The rate-limit bucket keys
    on the token HASH (derived from the raw bearer), so distinct bearers land in
    independent buckets regardless of the resolved user."""

    async def _resolve(session_factory: Any, pepper: str, raw_token: str) -> ResolvedToken:
        if raw_token in valid:
            return ResolvedToken(f"{raw_token}@example.com", abs(hash(raw_token)) % 100000, ["mcp:read"])
        raise TokenAuthError("unknown token", status=401)

    return _resolve
