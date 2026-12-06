"""Unit tests for the runtime data.* DDL writer (W1 add_column path).

The engine is stubbed (no Postgres in unit tests): a fake ``begin()`` context
records every executed statement so the tests assert the exact DDL text and
that guard failures happen BEFORE any DB work.
"""

from __future__ import annotations

import pytest

from se_engine.sync.ingester.errors import SyncIngesterError
from se_engine.sync.schema_writer import SchemaWriter


class _FakeResult:
    def __init__(self, row: tuple | None) -> None:
        self._row = row

    def first(self) -> tuple | None:
        return self._row


class _FakeConn:
    def __init__(self, engine: "_FakeEngine") -> None:
        self._engine = engine

    async def execute(self, clause, params=None) -> _FakeResult:
        sql = str(clause)
        self._engine.executed.append((sql, params))
        if "information_schema.columns" in sql:
            return _FakeResult((1,) if self._engine.column_exists else None)
        return _FakeResult(None)


class _FakeEngine:
    def __init__(self, column_exists: bool = False) -> None:
        self.column_exists = column_exists
        self.executed: list[tuple[str, dict | None]] = []

    def begin(self):
        engine = self

        class _Ctx:
            async def __aenter__(self) -> _FakeConn:
                return _FakeConn(engine)

            async def __aexit__(self, *exc) -> bool:
                return False

        return _Ctx()


def make_writer(column_exists: bool = False) -> tuple[SchemaWriter, _FakeEngine]:
    # Bypass __init__ so no real async engine (and no DSN) is needed.
    writer = SchemaWriter.__new__(SchemaWriter)
    engine = _FakeEngine(column_exists)
    writer._engine = engine  # type: ignore[assignment]
    return writer, engine


async def test_add_column_emits_quoted_alter_and_returns_true():
    writer, engine = make_writer()
    added = await writer.add_column("projects", "status", "TEXT")
    assert added is True
    assert len(engine.executed) == 2
    check_sql, check_params = engine.executed[0]
    assert "information_schema.columns" in check_sql
    assert check_params == {"t": "projects", "c": "status"}
    alter_sql, _ = engine.executed[1]
    assert alter_sql == (
        'ALTER TABLE data."projects" ADD COLUMN IF NOT EXISTS "status" TEXT'
    )


async def test_add_column_existing_returns_false_without_alter():
    writer, engine = make_writer(column_exists=True)
    added = await writer.add_column("projects", "status", "TEXT")
    assert added is False
    assert len(engine.executed) == 1  # only the information_schema check
    assert "information_schema.columns" in engine.executed[0][0]


async def test_add_column_unknown_sql_type_raises_valueerror():
    writer, engine = make_writer()
    with pytest.raises(ValueError, match="unsupported sql_type"):
        await writer.add_column("projects", "status", "VARCHAR(99)")
    assert engine.executed == []  # rejected before any DB work


async def test_add_column_nullable_false_refused():
    writer, engine = make_writer()
    with pytest.raises(ValueError, match="nullable=False"):
        await writer.add_column("projects", "status", "TEXT", nullable=False)
    assert engine.executed == []


@pytest.mark.parametrize("bad", ['evil"name', "has space", "semi;colon", "1digit"])
async def test_add_column_identifier_guard_on_table_name(bad):
    writer, engine = make_writer()
    with pytest.raises(SyncIngesterError, match="invalid SQL identifier"):
        await writer.add_column(bad, "status", "TEXT")
    assert engine.executed == []


@pytest.mark.parametrize("bad", ['evil"col', "col name", "a;b", "9lives"])
async def test_add_column_identifier_guard_on_column_name(bad):
    writer, engine = make_writer()
    with pytest.raises(SyncIngesterError, match="invalid SQL identifier"):
        await writer.add_column("projects", bad, "TEXT")
    assert engine.executed == []


@pytest.mark.parametrize(
    "sql_type", ["TEXT", "BIGINT", "NUMERIC", "BOOLEAN", "DATE", "TIMESTAMPTZ"]
)
async def test_add_column_accepts_every_closed_map_type(sql_type):
    writer, engine = make_writer()
    assert await writer.add_column("projects", "c1", sql_type) is True
    assert engine.executed[1][0].endswith(f'"c1" {sql_type}')
