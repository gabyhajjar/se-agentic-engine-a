"""Fixtures for se_engine.admin tests.

Builds the admin ASGI app in-process against test doubles so route handlers run
end-to-end (middleware, validation, HTTP shape, audit invariant) without a real
Postgres, Redis, or worker:

- FakeRedis for streams / sessions / cache.
- CollectingAuditWriter records every audit.write call.
- StubSessionFactory returns canned cursor-like results per test.
- StubDownstream records worker/service calls and returns canned responses.

Auth is via a valid HMAC session cookie (``make_cookie``) — NOT bcrypt — so this
conftest never imports bcrypt (which is not yet a se_engine dependency; see the
C1 report). The ``/internal/admin/*`` router is mounted here too so its
forward-to-worker behaviour can be exercised.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable

import fakeredis.aioredis
import pytest
import pytest_asyncio
from fastapi import FastAPI
from starlette.exceptions import HTTPException as StarletteHTTPException

from se_engine.admin.auth import SessionAuthMiddleware
from se_engine.admin.downstream import DownstreamError
from se_engine.admin.errors import downstream_error_handler, http_exception_handler
from se_engine.admin.middleware import RequestContextMiddleware
from se_engine.admin.routes import chat as chat_module
from se_engine.admin.routes.actions import router as actions_router
from se_engine.admin.routes.api_keys import router as api_keys_router
from se_engine.admin.routes.audit import router as audit_router
from se_engine.admin.routes.chat import router as chat_router
from se_engine.admin.routes.dashboards import router as dashboards_router
from se_engine.admin.routes.database import router as database_router
from se_engine.admin.routes.demo import router as demo_router
from se_engine.admin.routes.dictionary_keys import router as dictionary_keys_router
from se_engine.admin.routes.fabric import router as fabric_router
from se_engine.admin.routes.health import router as health_router
from se_engine.admin.routes.health_aggregate import router as health_aggregate_router
from se_engine.admin.routes.identity import router as identity_router
from se_engine.admin.routes.import_maps import router as import_maps_router
from se_engine.admin.routes.interactions import router as interactions_router
from se_engine.admin.routes.internal_admin import router as internal_admin_router
from se_engine.admin.routes.mbr import router as mbr_router
from se_engine.admin.routes.queues import router as queues_router
from se_engine.admin.routes.prompts import router as prompts_router
from se_engine.admin.routes.ragaas_flags import router as ragaas_flags_router
from se_engine.admin.routes.rules import router as rules_router
from se_engine.admin.routes.sessions import router as sessions_router
from se_engine.admin.routes.settings import router as settings_router
from se_engine.admin.routes.slas import router as slas_router
from se_engine.admin.routes.tables import router as tables_router
from se_engine.admin.routes.taxonomies import router as taxonomies_router
from se_engine.admin.routes.tokens import router as tokens_router
from se_engine.admin.routes.workflows import router as workflows_router
from se_engine.admin.session import make_cookie

TEST_SESSION_SECRET = "test-session-secret"
TEST_COOKIE_NAME = "se_admin_session"
TEST_SESSION_TTL = 28800


@pytest.fixture(autouse=True)
def _reset_chat_caches() -> None:
    chat_module.reset_caches()


# ────────── recording test doubles ──────────


@dataclass
class CollectingAuditWriter:
    rows: list[dict[str, Any]] = field(default_factory=list)

    async def write(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)

    async def aclose(self) -> None:
        return None


@dataclass
class StubSession:
    queue: list[Any]
    committed: list[str] = field(default_factory=list)
    executed: list[tuple[str, Any]] | None = None
    #        ^ shared with the factory: (sql text, params) per execute call,
    #          so route tests can assert on the statements a mutation ran.

    async def __aenter__(self) -> "StubSession":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> "StubCursor":
        if self.executed is not None:
            self.executed.append((str(stmt), params))
        if not self.queue:
            return StubCursor([])
        return StubCursor(self.queue.pop(0))

    async def commit(self) -> None:
        self.committed.append("commit")

    async def rollback(self) -> None:
        self.committed.append("rollback")


@dataclass
class StubCursor:
    payload: Any

    def mappings(self) -> "StubCursor":
        return self

    def all(self) -> list[Any]:
        return self.payload if isinstance(self.payload, list) else []

    def one(self) -> Any:
        if isinstance(self.payload, list):
            if not self.payload:
                raise RuntimeError("no rows for .one()")
            return self.payload[0]
        return self.payload

    def one_or_none(self) -> Any:
        if isinstance(self.payload, list):
            return self.payload[0] if self.payload else None
        return self.payload

    def scalar_one_or_none(self) -> Any:
        if isinstance(self.payload, list):
            return self.payload[0] if self.payload else None
        if isinstance(self.payload, dict):
            return list(self.payload.values())[0] if self.payload else None
        return self.payload

    def scalar_one(self) -> Any:
        return self.scalar_one_or_none()

    def first(self) -> Any:
        if isinstance(self.payload, list):
            return tuple(self.payload[0].values()) if self.payload else None
        if isinstance(self.payload, dict):
            return tuple(self.payload.values())
        return None

    @property
    def rowcount(self) -> int:
        if isinstance(self.payload, list):
            return len(self.payload)
        return 0 if self.payload is None else 1


class StubSessionFactory:
    def __init__(self) -> None:
        self._queue: list[Any] = []
        self.executed: list[tuple[str, Any]] = []

    def __call__(self) -> StubSession:
        return StubSession(queue=list(self._queue), executed=self.executed)

    def enqueue(self, *payloads: Any) -> None:
        self._queue.extend(payloads)

    def statements(self, needle: str) -> list[tuple[str, Any]]:
        return [(s, p) for s, p in self.executed if needle in s]

    def reset(self) -> None:
        self._queue.clear()
        self.executed.clear()


class StubDownstream:
    """Records every downstream call; returns canned responses or raises."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.responses: dict[str, Any] = {}
        self.errors: dict[str, DownstreamError] = {}

    async def aclose(self) -> None:
        return None

    def expect(self, method: str, response: Any) -> None:
        self.responses[method] = response

    def expect_error(self, method: str, error: DownstreamError) -> None:
        self.errors[method] = error

    def _make(self, method: str) -> Callable[..., Any]:
        async def _f(*args: Any, **kwargs: Any) -> Any:
            self.calls.append((method, kwargs))
            if method in self.errors:
                raise self.errors[method]
            return self.responses.get(method, {"status": "ok"})

        return _f

    def __getattr__(self, name: str) -> Callable[..., Any]:
        return self._make(name)


# ────────── app factory ──────────


def make_test_app(
    *,
    redis: Any,
    session_factory: StubSessionFactory,
    audit: CollectingAuditWriter,
    downstream: StubDownstream,
) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        SessionAuthMiddleware,
        secret=TEST_SESSION_SECRET,
        cookie_name=TEST_COOKIE_NAME,
    )
    app.add_exception_handler(DownstreamError, downstream_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)

    app.state.settings = SimpleNamespace(
        GIT_SHA="test",
        ADMIN_BASIC_AUTH_USER="admin",
        ADMIN_BASIC_AUTH_PASS_HASH="",
        ADMIN_SESSION_SECRET=TEST_SESSION_SECRET,
        ADMIN_SESSION_COOKIE_NAME=TEST_COOKIE_NAME,
        ADMIN_SESSION_TTL_SECONDS=TEST_SESSION_TTL,
        ADMIN_PORTAL_THREAD_CACHE_TTL_S=60,
        ADMIN_PORTAL_REQUEST_ID_OUTGOING_LOOKAHEAD_S=30,
        WORKER_INTERNAL_URL="http://worker:8000",
        ADMIN_URL="http://admin:8000",
        DASHBOARD_URL="http://dashboard:8000",
        BOT_ADAPTER_URL="http://bot-adapter:8000",
        MCP_GATEWAY_URL="http://mcp-gateway:8000",
        EDGE_PROXY_URL="http://edge-proxy",
    )
    app.state.redis = redis
    app.state.session_factory = session_factory
    app.state.audit = audit
    app.state.downstream = downstream

    app.include_router(health_router)
    app.include_router(tables_router)
    app.include_router(identity_router)
    app.include_router(sessions_router)
    app.include_router(prompts_router)
    app.include_router(queues_router)
    app.include_router(audit_router)
    app.include_router(dashboards_router)
    app.include_router(database_router)
    app.include_router(health_aggregate_router)
    app.include_router(chat_router)
    app.include_router(tokens_router)
    app.include_router(api_keys_router)
    app.include_router(settings_router)
    app.include_router(taxonomies_router)
    app.include_router(slas_router)
    app.include_router(dictionary_keys_router)
    app.include_router(fabric_router)
    app.include_router(rules_router)
    app.include_router(import_maps_router)
    app.include_router(ragaas_flags_router)
    app.include_router(actions_router)
    app.include_router(workflows_router)
    app.include_router(mbr_router)
    app.include_router(interactions_router)
    app.include_router(demo_router)
    app.include_router(internal_admin_router)
    return app


@pytest_asyncio.fixture
async def env() -> AsyncIterator[dict[str, Any]]:
    redis = fakeredis.aioredis.FakeRedis()
    session_factory = StubSessionFactory()
    audit = CollectingAuditWriter()
    downstream = StubDownstream()
    app = make_test_app(
        redis=redis,
        session_factory=session_factory,
        audit=audit,
        downstream=downstream,
    )
    cookie = make_cookie(
        secret=TEST_SESSION_SECRET, actor_email="admin", ttl_seconds=TEST_SESSION_TTL
    )
    try:
        yield {
            "app": app,
            "redis": redis,
            "session_factory": session_factory,
            "audit": audit,
            "downstream": downstream,
            "cookie_name": TEST_COOKIE_NAME,
            "auth_cookies": {TEST_COOKIE_NAME: cookie},
        }
    finally:
        await redis.aclose()
