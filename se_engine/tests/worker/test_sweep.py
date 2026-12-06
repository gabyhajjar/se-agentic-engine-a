"""Dashboard TTL sweep (R2): issues the exact parameterless app.dashboards DELETE
under the worker's app_rw session, commits, and audits only when rows were removed.
"""

from __future__ import annotations

from typing import Any

from se_engine.worker.sweep import SWEEP_SQL, DashboardSweeper


class _FakeResult:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class _FakeDB:
    def __init__(self, rowcount: int) -> None:
        self._rowcount = rowcount
        self.executed: list[Any] = []
        self.committed = False

    async def __aenter__(self) -> "_FakeDB":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def execute(self, stmt: Any) -> _FakeResult:
        self.executed.append(stmt)
        return _FakeResult(self._rowcount)

    async def commit(self) -> None:
        self.committed = True


class _FakeAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def write(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    async def aclose(self) -> None:
        return None


def _factory(db: _FakeDB):
    def make() -> _FakeDB:
        return db
    return make


def test_sweep_sql_is_the_documented_statement() -> None:
    assert str(SWEEP_SQL) == (
        "DELETE FROM app.dashboards WHERE persistent = false AND expires_at < now()"
    )


async def test_sweep_once_executes_delete_and_commits() -> None:
    db = _FakeDB(rowcount=3)
    sweeper = DashboardSweeper(_factory(db))

    deleted = await sweeper.sweep_once()

    assert deleted == 3
    assert db.committed is True
    assert len(db.executed) == 1
    # identity (not ==): SQLAlchemy clause == would build an expression, not a bool
    assert db.executed[0] is SWEEP_SQL


async def test_sweep_audits_when_rows_deleted() -> None:
    db = _FakeDB(rowcount=2)
    audit = _FakeAudit()
    sweeper = DashboardSweeper(_factory(db), audit=audit)

    deleted = await sweeper.sweep_once()

    assert deleted == 2
    assert audit.calls[0]["action"] == "sweep_dashboards"
    assert audit.calls[0]["payload"]["rows_deleted"] == 2


async def test_sweep_skips_audit_when_nothing_deleted() -> None:
    db = _FakeDB(rowcount=0)
    audit = _FakeAudit()
    sweeper = DashboardSweeper(_factory(db), audit=audit)

    deleted = await sweeper.sweep_once()

    assert deleted == 0
    assert audit.calls == []
