"""Unit tests for se_engine.runtime_settings (P8-10).

Covers the definition registry's validation (coercion, bounds, static and
env-provided choice sets), baseline precedence (DB override > env var > code
default), the read cache (TTL + invalidation), and fail-open behavior when the
DB is unreachable. Uses a tiny stub session factory — no Postgres, no Redis.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from se_engine.runtime_settings import (
    DEFINITIONS,
    RuntimeSettings,
    SettingsError,
    effective_default,
    validate_value,
)

# asyncio_mode = "auto" (pyproject) collects the async tests; the validation
# tests below are plain sync functions.


# ────────── stub DB plumbing ──────────


@dataclass
class _Cursor:
    payload: Any

    def mappings(self) -> "_Cursor":
        return self

    def one_or_none(self) -> Any:
        if isinstance(self.payload, list):
            return self.payload[0] if self.payload else None
        return self.payload

    def all(self) -> list[Any]:
        return self.payload if isinstance(self.payload, list) else []


@dataclass
class _Session:
    factory: "_Factory"

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> _Cursor:
        self.factory.executes.append((str(stmt), params))
        if self.factory.raise_on_execute:
            raise RuntimeError("db down")
        if not self.factory.results:
            return _Cursor([])
        return _Cursor(self.factory.results.pop(0))

    async def commit(self) -> None:
        self.factory.commits += 1


class _Factory:
    def __init__(self) -> None:
        self.results: list[Any] = []
        self.executes: list[tuple[str, Any]] = []
        self.commits = 0
        self.raise_on_execute = False

    def __call__(self) -> _Session:
        return _Session(self)


# ────────── validation ──────────


def test_int_coercion_bounds():
    d = DEFINITIONS["sync.poll_interval_seconds"]
    assert validate_value(d, "120") == 120
    assert validate_value(d, 45) == 45
    with pytest.raises(SettingsError):
        validate_value(d, 5)          # below min 30
    with pytest.raises(SettingsError):
        validate_value(d, 999999)     # above max 3600
    with pytest.raises(SettingsError):
        validate_value(d, "abc")


def test_bool_coercion():
    d = DEFINITIONS["features.nudges_enabled"]
    assert validate_value(d, True) is True
    assert validate_value(d, "false") is False
    with pytest.raises(SettingsError):
        validate_value(d, "yes")


def test_per_workflow_kill_switches_registered():
    """The five per-workflow kill switches: bool, default ON, features category."""
    for key in (
        "features.chat_enabled",
        "features.sync_enabled",
        "features.writeback_enabled",
        "features.dashboard_sweep_enabled",
        "features.mcp_enabled",
    ):
        d = DEFINITIONS[key]
        assert d.value_type == "bool"
        assert d.default is True
        assert d.category == "features"


def test_choices_from_env(monkeypatch):
    d = DEFINITIONS["chat.default_model"]
    monkeypatch.setenv("CIRCUIT_ALLOWED_MODELS", "model-a, model-b")
    assert validate_value(d, "model-b") == "model-b"
    with pytest.raises(SettingsError):
        validate_value(d, "model-c")
    # No env allow-list -> any string accepted.
    monkeypatch.delenv("CIRCUIT_ALLOWED_MODELS")
    assert validate_value(d, "anything") == "anything"


def test_env_baseline_precedence(monkeypatch):
    d = DEFINITIONS["chat.max_turns"]
    monkeypatch.delenv("MAX_TURNS", raising=False)
    assert effective_default(d) == 8
    monkeypatch.setenv("MAX_TURNS", "12")
    assert effective_default(d) == 12
    # Invalid env baseline falls back to the code default (fail open).
    monkeypatch.setenv("MAX_TURNS", "9999")
    assert effective_default(d) == 8


# ────────── get(): precedence + cache + fail-open ──────────


async def test_get_uses_override_then_caches(monkeypatch):
    monkeypatch.delenv("MAX_TURNS", raising=False)
    f = _Factory()
    f.results.append([{"value": 16}])
    rs = RuntimeSettings(f, cache_ttl_seconds=60)
    assert await rs.get("chat.max_turns") == 16
    # Second call served from cache: no new execute.
    n = len(f.executes)
    assert await rs.get("chat.max_turns") == 16
    assert len(f.executes) == n


async def test_get_falls_back_to_baseline_without_override(monkeypatch):
    monkeypatch.setenv("MAX_TURNS", "10")
    f = _Factory()
    f.results.append([])  # no override row
    rs = RuntimeSettings(f, cache_ttl_seconds=60)
    assert await rs.get("chat.max_turns") == 10


async def test_get_ttl_expiry_refetches(monkeypatch):
    monkeypatch.delenv("MAX_TURNS", raising=False)
    f = _Factory()
    f.results.extend([[{"value": 16}], [{"value": 20}]])
    rs = RuntimeSettings(f, cache_ttl_seconds=0.0)  # every read refetches
    assert await rs.get("chat.max_turns") == 16
    assert await rs.get("chat.max_turns") == 20


async def test_get_fails_open_on_db_error(monkeypatch):
    monkeypatch.delenv("MAX_TURNS", raising=False)
    f = _Factory()
    f.raise_on_execute = True
    rs = RuntimeSettings(f, cache_ttl_seconds=60)
    assert await rs.get("chat.max_turns") == 8  # code default, no raise


async def test_get_invalid_stored_value_uses_baseline(monkeypatch):
    monkeypatch.delenv("MAX_TURNS", raising=False)
    f = _Factory()
    f.results.append([{"value": 9999}])  # out of bounds in DB
    rs = RuntimeSettings(f, cache_ttl_seconds=60)
    assert await rs.get("chat.max_turns") == 8


async def test_get_unknown_key_raises():
    rs = RuntimeSettings(_Factory())
    with pytest.raises(SettingsError):
        await rs.get("nope.nothing")


# ────────── set()/reset() + invalidation ──────────


async def test_set_validates_writes_and_invalidates(monkeypatch):
    monkeypatch.delenv("MAX_TURNS", raising=False)
    f = _Factory()
    rs = RuntimeSettings(f, cache_ttl_seconds=60)
    rs._cache["chat.max_turns"] = (4, 10**12)  # pretend stale cache
    value = await rs.set("chat.max_turns", "24", updated_by="admin")
    assert value == 24
    assert f.commits == 1
    assert "chat.max_turns" not in rs._cache  # invalidated locally
    with pytest.raises(SettingsError):
        await rs.set("chat.max_turns", 0, updated_by="admin")


async def test_list_all_reports_override_state(monkeypatch):
    monkeypatch.delenv("MAX_TURNS", raising=False)
    f = _Factory()
    f.results.append([
        {"key": "chat.max_turns", "value": 16, "updated_by": "admin",
         "updated_at": None},
    ])
    rs = RuntimeSettings(f)
    rows = {r["key"]: r for r in await rs.list_all()}
    assert rows["chat.max_turns"]["overridden"] is True
    assert rows["chat.max_turns"]["value"] == 16
    assert rows["chat.max_turns"]["default"] == 8
    assert rows["features.nudges_enabled"]["overridden"] is False
    assert rows["features.nudges_enabled"]["value"] is True
    assert set(rows) == set(DEFINITIONS)
