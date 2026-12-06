"""Shared fixtures for the DB-driven rules engine tests (P8-4 v2).

The engine has three seams, faked here:

- the **session factory** (``app.rules`` / ``app.sla_settings`` /
  ``app.nudge_log`` SQL) — a route-by-SQL responder over a mutable
  :class:`DBState`;
- the **secure_query row fetch** (``RulesEngine._fetch_rows``) — patched per
  test with canned data rows (except the end-to-end test, which drives the
  real ``build_select`` against a :class:`StaticRegistry`);
- **redis XADD + audit** — plain recorders.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from sqlalchemy.sql import Select

from se_engine.rules.engine import RulesEngine
from se_engine.secure_query import (
    IdentifierError,
    RegistryEntry,
    TableColumnSpec,
    TableRegistry,
)


class FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> "FakeResult":
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows


class TupleResult:
    """For the cooldown SELECT, which reads rows positionally (``r[0]``)."""

    def __init__(self, values: list[str]) -> None:
        self._values = values

    def all(self) -> list[tuple[str]]:
        return [(v,) for v in self._values]


@dataclass
class DBState:
    """Canned answers + recorders shared by every FakeDB the factory mints."""

    rules: list[dict[str, Any]] = field(default_factory=list)
    slas: dict[str, Any] = field(default_factory=dict)
    cooldown_keys: list[str] = field(default_factory=list)   # "rule|entity_key"
    select_rows: list[dict[str, Any]] = field(default_factory=list)
    select_stmts: list[Any] = field(default_factory=list)    # real build_select stmts
    nudge_writes: list[dict[str, Any]] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)         # every executed stmt
    commits: int = 0

    def respond(self, stmt: Any, params: dict | None) -> Any:
        if isinstance(stmt, Select):
            self.select_stmts.append(stmt)
            self.queries.append(str(stmt))
            return FakeResult([dict(r) for r in self.select_rows])
        sql = str(stmt)
        self.queries.append(sql)
        if "app.sla_settings" in sql:
            return FakeResult([{"name": k, "params": v} for k, v in self.slas.items()])
        if "FROM app.rules WHERE enabled" in sql:
            rows = sorted(
                (r for r in self.rules if r.get("enabled", True)),
                key=lambda r: (r.get("sort", 0), r["name"]),
            )
            return FakeResult([dict(r) for r in rows])
        if "FROM app.rules WHERE name" in sql:
            assert params is not None
            return FakeResult(
                [dict(r) for r in self.rules if r["name"] == params["name"]]
            )
        if sql.startswith("SELECT") and "app.nudge_log" in sql:
            return TupleResult(list(self.cooldown_keys))
        if sql.startswith("INSERT INTO app.nudge_log"):
            self.nudge_writes.append(dict(params or {}))
            return FakeResult([])
        raise AssertionError(f"unexpected SQL in rules test: {sql!r}")


class FakeDB:
    def __init__(self, state: DBState) -> None:
        self.state = state

    async def __aenter__(self) -> "FakeDB":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def execute(self, stmt: Any, params: dict | None = None) -> Any:
        return self.state.respond(stmt, params)

    async def commit(self) -> None:
        self.state.commits += 1


class FakeAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def write(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


class FakeRedis:
    def __init__(self) -> None:
        self.xadds: list[tuple[str, dict[str, Any]]] = []

    async def xadd(
        self, stream: str, fields: dict[str, Any],
        maxlen: int | None = None, approximate: bool | None = None,
    ) -> None:
        self.xadds.append((stream, dict(fields)))


class FakeRuntime:
    """Missing keys raise -> the engine's `_setting` falls back to defaults."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values = dict(values or {})

    async def get(self, key: str) -> Any:
        if key in self.values:
            return self.values[key]
        raise KeyError(key)


class StaticRegistry(TableRegistry):
    """A pre-populated registry whose refresh() never touches the DB."""

    def __init__(self, entries: list[RegistryEntry]) -> None:
        super().__init__()
        self._by_internal = {e.internal_name: e for e in entries}
        self.refreshes = 0

    async def refresh(self, db: Any) -> None:  # type: ignore[override]
        self.refreshes += 1


class PermissiveRegistry(StaticRegistry):
    """get() succeeds for ANY table — for tests that patch the row-fetch seam
    (the entry contents never matter there)."""

    def get(self, internal_name: str) -> RegistryEntry:
        try:
            return super().get(internal_name)
        except IdentifierError:
            return make_entry(internal_name, {"_x": "TEXT"}, pk="_x")


def make_entry(name: str, columns: dict[str, str], pk: str) -> RegistryEntry:
    return RegistryEntry(
        id=1,
        internal_name=name,
        pk_column=pk,
        columns=[TableColumnSpec(name=c, sql_type=t) for c, t in columns.items()],
        sharepoint_file_id="f-1",
        sharepoint_path="/Shared Documents/x.xlsx",
        sheet_name="Sheet1",
        last_seen_etag=None,
        last_synced_at=None,
        status="live",
    )


def rule_row(**over: Any) -> dict[str, Any]:
    """A SELECT * row from app.rules, per the dictionary/rules.yaml model."""
    base: dict[str, Any] = {
        "name": "r",
        "description": None,
        "enabled": True,
        "family": "date_threshold",
        "source_table": "t",
        "id_column": "id",
        "display_column": None,
        "account_column": None,
        "owner_column": None,
        "date_column": "d",
        "severity_column": None,
        "extra_column": None,
        "sla_ref": None,
        "threshold_days": None,
        "inclusive": False,
        "filters": [],
        "marker": "⚪",
        "escalate": False,
        "escalate_values": None,
        "entity_prefix": None,
        "line_template": "",
        "sort": 10,
        "anti_table": None,
        "anti_join_source_column": None,
        "anti_join_target_column": None,
        "anti_filters": None,
        "anti_date_column": None,
        "join_table": None,
        "join_source_column": None,
        "join_target_column": None,
        "join_filters": None,
        "join_display_column": None,
    }
    base.update(over)
    return base


@pytest.fixture
def db_state() -> DBState:
    return DBState()


@pytest.fixture
def factory(db_state: DBState):  # type: ignore[no-untyped-def]
    def make() -> FakeDB:
        return FakeDB(db_state)

    return make


def make_engine(
    factory: Any,
    registry: TableRegistry,
    runtime: FakeRuntime | None = None,
    redis: FakeRedis | None = None,
    audit: FakeAudit | None = None,
) -> RulesEngine:
    return RulesEngine(
        factory,
        redis if redis is not None else FakeRedis(),
        audit if audit is not None else FakeAudit(),
        runtime,
        table_registry=registry,
    )


def patch_fetch(
    engine: RulesEngine,
    rows_by_table: dict[str, list[dict[str, Any]]],
    captured: list | None = None,
    fail_tables: set[str] | None = None,
) -> None:
    """Patch the row-fetch seam with canned rows keyed by table name."""

    async def fake_fetch(qinput):  # type: ignore[no-untyped-def]
        if captured is not None:
            captured.append(qinput)
        if fail_tables and qinput.table in fail_tables:
            raise RuntimeError(f"boom on {qinput.table}")
        return [dict(r) for r in rows_by_table.get(qinput.table, [])]

    engine._fetch_rows = fake_fetch  # type: ignore[method-assign]
