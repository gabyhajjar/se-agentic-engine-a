"""Shared fixtures + fakes for se_engine.extapi tests.

Mirrors ``tests/mcp/conftest.py``: the /v1 layer is a THIN adapter over the
real ``se_engine.actions.dispatch``, so tests exercise the REAL dispatch
(input-model validation + permission-template + authz + audit) and fake only
the leaves — the action handler (monkeypatched to a canned, DB-free
coroutine), authz (a recording stub), the audit writer (a recorder), and key
resolution (monkeypatching ``se_engine.extapi.routes.resolve_key``).
"""

from __future__ import annotations

import types
from typing import Any, Callable

import pytest
from fastapi import FastAPI

from se_engine.actions import REGISTRY
from se_engine.extapi.auth import ResolvedKey, TokenAuthError
from se_engine.extapi.routes import router, system_router


class FakeAudit:
    """Records every ``write(...)`` — the assertion target for audit-every-call."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def write(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    async def aclose(self) -> None:
        return None

    def results(self) -> list[str]:
        return [c.get("result") for c in self.calls]


class FakeAuthz:
    """`allows` returns a fixed decision + records what it saw; `roles_for` /
    `permissions_for` return canned data for the whoami introspection."""

    def __init__(
        self,
        allow: bool = True,
        roles: list[str] | None = None,
        permissions: list[Any] | None = None,
    ) -> None:
        self.allow = allow
        self.roles = roles or ["se"]
        self.permissions = permissions or [
            types.SimpleNamespace(action="read", resource_pattern="table:*:read")
        ]
        self.seen: list[tuple[str, str, str]] = []

    async def allows(self, email: str, verb: str, resource: str) -> bool:
        self.seen.append((email, verb, resource))
        return self.allow

    async def roles_for(self, email: str) -> list[str]:
        return list(self.roles)

    async def permissions_for(self, email: str) -> list[Any]:
        return list(self.permissions)


class FakeRuntime:
    """Minimal runtime-settings client: canned values per key; unknown keys
    default True (every kill switch on)."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values = values or {}

    async def get(self, key: str) -> Any:
        return self.values.get(key, True)


class FakeDictionaryValidator:
    """Canned (column, message) violations per table — the /v1 write gate."""

    def __init__(self, violations: list[tuple[str, str]] | None = None) -> None:
        self.violations = violations or []
        self.seen: list[tuple[str, dict[str, Any]]] = []

    async def validate_row(
        self, table: str, values: dict[str, Any]
    ) -> list[tuple[str, str]]:
        self.seen.append((table, values))
        return list(self.violations)


def make_settings(**overrides: Any) -> types.SimpleNamespace:
    base: dict[str, Any] = {
        "MCP_TOKEN_PEPPER": "test-pepper",
        "EXTAPI_READ_SCOPE": "api:read",
        "EXTAPI_WRITE_SCOPE": "api:write",
        "EXTAPI_SIDE_EFFECT_SCOPE": "api:side-effects",
        "EXTAPI_ROW_CAP": 1000,
        # High default so the limiter never bites non-rate-limit tests; the
        # rate-limit tests override it (and supply fakeredis) explicitly.
        "EXTAPI_RATE_LIMIT_PER_MINUTE": 120,
        "REDIS_STREAM_WRITEBACK_MAXLEN": 10_000,
        "REDIS_STREAM_OUTGOING_MAXLEN": 100_000,
    }
    base.update(overrides)
    return types.SimpleNamespace(**base)


def build_app(
    *,
    authz: FakeAuthz | None = None,
    audit: FakeAudit | None = None,
    settings: types.SimpleNamespace | None = None,
    redis: Any = None,
    runtime: FakeRuntime | None = None,
    dictionary: FakeDictionaryValidator | None = None,
) -> FastAPI:
    """A bare app with the /v1 routers + app.state leaves (no lifespan).

    ``redis`` defaults to ``None`` (rate limiter fails open); ``runtime``
    defaults to ``None`` (surface + kill switches fail open); ``dictionary``
    defaults to a no-violation validator."""
    app = FastAPI()
    app.include_router(system_router)
    app.include_router(router)
    app.state.authz = authz or FakeAuthz()
    app.state.audit = audit or FakeAudit()
    app.state.settings = settings or make_settings()
    # session_factory is only touched by the real resolve_key (which tests
    # fake) and by taxonomies (whose tests supply their own factory).
    app.state.session_factory = lambda: None
    app.state.table_registry = object()
    app.state.redis = redis
    if runtime is not None:
        app.state.runtime_settings = runtime
    app.state.dictionary_validator = dictionary or FakeDictionaryValidator()
    return app


def patch_handler(
    monkeypatch: pytest.MonkeyPatch, action_name: str, fake_fn: Callable[..., Any]
) -> None:
    """Replace a registered action's handler fn with a canned, DB-free coroutine,
    keeping the REAL input_model validation + authz + audit around it."""
    monkeypatch.setattr(REGISTRY[action_name], "fn", fake_fn)


def valid_key_resolver(
    *, email: str = "svc-3-cx-tac-governance@se-engine.internal", user_id: int = 42
) -> Callable[..., Any]:
    """A fake ``resolve_key``: bearer 'read' → api:read only, 'rw' → both
    scopes, 'writeonly' → api:write only, 'noscope' → no scopes, anything else
    → 401."""

    def _key(scopes: list[str]) -> ResolvedKey:
        return ResolvedKey(
            key_id=5,
            webex_email=email,
            actor_user_id=user_id,
            scopes=scopes,
            name="tac importer",
            engine="3-cx-tac-governance",
            token_hash="hash-of-key",
        )

    async def _resolve(session_factory: Any, pepper: str, raw_token: str) -> ResolvedKey:
        if raw_token == "read":
            return _key(["api:read"])
        if raw_token == "rw":
            return _key(["api:read", "api:write"])
        if raw_token == "writeonly":
            return _key(["api:write"])
        if raw_token == "noscope":
            return _key([])
        raise TokenAuthError("unknown token", status=401)

    return _resolve


def install_resolver(
    monkeypatch: pytest.MonkeyPatch, resolver: Callable[..., Any] | None = None
) -> None:
    monkeypatch.setattr(
        "se_engine.extapi.routes.resolve_key", resolver or valid_key_resolver()
    )
