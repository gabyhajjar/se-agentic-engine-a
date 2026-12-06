"""Dynamic definition registration (W2): register_definition() extends the
closed key set post-import, idempotently, and the dynamic key behaves exactly
like a static one through get()/set()/list_all(). Uses the same stub session
factory as test_runtime_settings — no Postgres, no Redis."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

import se_engine.runtime_settings as rs
from se_engine.runtime_settings import (
    DEFINITIONS,
    RuntimeSettings,
    SettingDef,
    SettingsError,
    register_definition,
)

_KEY = "test.dynamic_flag"


@pytest.fixture(autouse=True)
def _clean_dynamic_key() -> Iterator[None]:
    """The definition registry is module-global; drop the test key afterwards
    so no other test sees it."""
    yield
    DEFINITIONS.pop(_KEY, None)
    rs._DEFS = tuple(d for d in rs._DEFS if d.key != _KEY)


# ────────── stub DB plumbing (mirrors test_runtime_settings) ──────────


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

    def __call__(self) -> _Session:
        return _Session(self)


def _defn(**overrides: Any) -> SettingDef:
    base: dict[str, Any] = dict(
        key=_KEY, value_type="bool", default=True,
        category="test", description="A dynamic test flag.",
    )
    base.update(overrides)
    return SettingDef(**base)


# ────────── registration semantics ──────────


def test_register_adds_to_definitions() -> None:
    assert _KEY not in DEFINITIONS
    register_definition(_defn())
    assert DEFINITIONS[_KEY].value_type == "bool"
    assert DEFINITIONS[_KEY].default is True
    assert any(d.key == _KEY for d in rs._DEFS)


def test_register_is_idempotent_first_definition_wins() -> None:
    register_definition(_defn())
    # Re-registering the same key is a no-op — even with a different default.
    register_definition(_defn(default=False, description="changed"))
    assert DEFINITIONS[_KEY].default is True
    assert DEFINITIONS[_KEY].description == "A dynamic test flag."
    assert sum(1 for d in rs._DEFS if d.key == _KEY) == 1


# ────────── dynamic key through the client ──────────


async def test_get_resolves_dynamic_key_default() -> None:
    register_definition(_defn())
    f = _Factory()
    f.results.append([])  # no override row
    assert await RuntimeSettings(f, cache_ttl_seconds=60).get(_KEY) is True


async def test_get_resolves_dynamic_key_override() -> None:
    register_definition(_defn())
    f = _Factory()
    f.results.append([{"value": False}])
    assert await RuntimeSettings(f, cache_ttl_seconds=60).get(_KEY) is False


async def test_set_validates_dynamic_key() -> None:
    register_definition(_defn())
    f = _Factory()
    store = RuntimeSettings(f)
    assert await store.set(_KEY, "false", updated_by="admin") is False
    assert f.commits == 1
    with pytest.raises(SettingsError):
        await store.set(_KEY, "not-a-bool", updated_by="admin")


async def test_list_all_includes_dynamic_key() -> None:
    register_definition(_defn())
    f = _Factory()
    f.results.append([])  # no overrides
    rows = {r["key"]: r for r in await RuntimeSettings(f).list_all()}
    assert rows[_KEY]["category"] == "test"
    assert rows[_KEY]["value"] is True
    assert rows[_KEY]["overridden"] is False


async def test_unregistered_dynamic_key_still_raises() -> None:
    with pytest.raises(SettingsError):
        await RuntimeSettings(_Factory()).get(_KEY)
