"""Orchestrator._build_tools honours the per-action kill switches (W2): a
disabled action's schema is absent from the emitted tool list, so the LLM never
sees it. Fail-open: no runtime client (or a broken store) emits the full set.
Constructed like the worker does — no I/O at construction, fakeredis leaves."""

from __future__ import annotations

from typing import Any

import fakeredis.aioredis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from se_engine.actions import action_setting_key
from se_engine.audit import NullAuditWriter
from se_engine.authz import Authz
from se_engine.config import Settings
from se_engine.orchestrator.circuit_client import CircuitClient
from se_engine.orchestrator.engine import TOOLSETS, Orchestrator
from se_engine.orchestrator.sessions import SessionStore
from se_engine.secure_query.registry import TableRegistry

from .test_kill_switch import FakeRuntime

# Well-formed but never-connected DSN (same trick as tests/worker/conftest.py).
_DUMMY_DSN = "postgresql+asyncpg://localhost:5432/t"


def make_orchestrator(runtime: Any = None) -> Orchestrator:
    settings = Settings(  # type: ignore[call-arg]
        POSTGRES_DSN=_DUMMY_DSN, REDIS_URL="redis://fake", LOG_LEVEL="WARNING"
    )
    engine = create_async_engine(_DUMMY_DSN)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = fakeredis.aioredis.FakeRedis()
    return Orchestrator(
        settings,
        redis,
        factory,
        CircuitClient(settings),
        SessionStore(settings, redis, factory),
        NullAuditWriter(),
        authz=Authz(redis, factory),
        table_registry=TableRegistry(),
        runtime=runtime,
    )


def _names(tools: list[dict[str, Any]]) -> list[str]:
    return [t["function"]["name"] for t in tools]


async def test_build_tools_omits_disabled_action() -> None:
    runtime = FakeRuntime({action_setting_key("query_table"): False})
    orch = make_orchestrator(runtime=runtime)
    names = _names(await orch._build_tools("read"))
    assert "query_table" not in names
    assert "list_tables" in names
    assert "aggregate" in names


async def test_build_tools_omits_disabled_write_action() -> None:
    runtime = FakeRuntime({action_setting_key("insert_row"): False})
    orch = make_orchestrator(runtime=runtime)
    names = _names(await orch._build_tools("write"))
    assert "insert_row" not in names
    assert "update_row" in names
    assert "delete_row" in names


async def test_build_tools_full_set_without_runtime() -> None:
    orch = make_orchestrator(runtime=None)
    assert _names(await orch._build_tools("read")) == TOOLSETS["read"]


async def test_build_tools_fails_open_when_store_raises() -> None:
    orch = make_orchestrator(runtime=FakeRuntime(boom=True))
    assert _names(await orch._build_tools("dashboard")) == TOOLSETS["dashboard"]
