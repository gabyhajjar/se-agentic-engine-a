"""Chat writes vs. the sheet ingest: rows on their way to the workbook are left alone.

Each race is run twice through the real ``Pipeline._apply_diff``: without the
pending mark (shows the damage the ingest does) and with it (nothing touched,
and the file is read again on the next poll).
"""

from __future__ import annotations

import io
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest
from openpyxl import Workbook

from se_engine.sharepoint.schemas import AppendRowRequest
from se_engine.sharepoint.writes import WriteOps, _SheetKind
from se_engine.sharepoint.writes_file import FileWriteOps
from se_engine.sync import pending
from se_engine.sync.ingester.differ import row_hash
from se_engine.sync.ingester.pipeline import Pipeline
from se_engine.sync.ingester.schemas import ColumnSpec, CoercedRow, SyncEvent, TableRegistryEntry

COLUMNS = [ColumnSpec("id", "integer", False, "ID"), ColumnSpec("name", "text", True, "Name")]
TABLE = "accounts"


def _entry() -> TableRegistryEntry:
    return TableRegistryEntry(
        id=1, internal_name=TABLE, pk_column="id", columns=COLUMNS, sharepoint_file_id="F",
        sharepoint_path="p", sheet_name="Sheet1", last_seen_etag="etag-old", last_synced_at=None,
        status="live",
    )


class FakeDb:
    """Answers the existing-rows SELECT; records every other statement."""

    def __init__(self, existing: list[tuple[int, str]]) -> None:
        self.existing = existing
        self.statements: list[tuple[str, Any]] = []

    async def __aenter__(self) -> FakeDb:
        return self

    async def __aexit__(self, *_a: Any) -> bool:
        return False

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        sql = str(stmt)
        if sql.lstrip().startswith("SELECT") and "_row_hash" in sql:
            rows = [SimpleNamespace(pk_value=pk, _row_hash=h) for pk, h in self.existing]
            return SimpleNamespace(all=lambda: rows)
        self.statements.append((sql.split()[0], params))
        return SimpleNamespace(rowcount=1)

    async def commit(self) -> None:
        return None

    def ops(self, verb: str) -> list[Any]:
        return [p for v, p in self.statements if v == verb]

    def recorded_etag(self) -> str:
        return next(p["etag"] for v, p in self.statements if v == "UPDATE" and "etag" in (p or {}))


class NoAudit:
    async def write(self, **_kw: Any) -> None:
        return None


def _row(pk: int, name: str, source_row: int) -> CoercedRow:
    return CoercedRow(source_row=source_row, values={"id": pk, "name": name})


def _hash(pk: int, name: str) -> str:
    return row_hash({"id": pk, "name": name}, COLUMNS)


async def _ingest(redis: Any, existing: list[tuple[int, str]], sheet: list[CoercedRow]) -> FakeDb:
    db = FakeDb(existing)
    pipeline = Pipeline(SimpleNamespace(INGEST_LOCAL_TZ="UTC"), lambda: db, None, NoAudit(), None, redis=redis)
    event = SyncEvent("req", "F", TABLE, "etag-new", "", "")
    await pipeline._apply_diff(_entry(), sheet, [], [], len(sheet), [], event)
    return db


@pytest.fixture
def redis() -> Any:
    return fakeredis.aioredis.FakeRedis()


# ── the three races ───────────────────────────────────────────────────────────

async def test_a_row_chat_just_added_is_not_deleted(redis: Any) -> None:
    existing = [(1, _hash(1, "Al Noor")), (2, _hash(2, "added in chat"))]
    sheet = [_row(1, "Al Noor", 2)]  # the writeback has not appended row 2 yet

    unprotected = await _ingest(redis, existing, sheet)
    assert unprotected.ops("DELETE") == [{"pks": [2]}]  # the bug: chat's row is gone

    await pending.mark_pending(redis, TABLE, [2])
    db = await _ingest(redis, existing, sheet)
    assert db.ops("DELETE") == []
    assert db.recorded_etag() == "etag-old"  # read the file again on the next poll


async def test_a_chat_update_is_not_overwritten_by_the_stale_sheet(redis: Any) -> None:
    existing = [(1, "hash-after-chat-update")]
    sheet = [_row(1, "old name", 2)]

    assert (await _ingest(redis, existing, sheet)).ops("UPDATE")[0]["name"] == "old name"  # the bug

    await pending.mark_pending(redis, TABLE, [1])
    db = await _ingest(redis, existing, sheet)
    assert [p for p in db.ops("UPDATE") if "name" in (p or {})] == []


async def test_a_row_chat_deleted_does_not_come_back(redis: Any) -> None:
    existing = [(1, _hash(1, "Al Noor"))]
    sheet = [_row(1, "Al Noor", 2), _row(3, "deleted in chat", 3)]

    assert [p["id"] for p in (await _ingest(redis, existing, sheet)).ops("INSERT")] == [3]  # the bug

    await pending.mark_pending(redis, TABLE, [3])
    db = await _ingest(redis, existing, sheet)
    assert db.ops("INSERT") == []


async def test_other_rows_still_sync_and_the_etag_advances_when_nothing_is_held(redis: Any) -> None:
    await pending.mark_pending(redis, TABLE, [9])  # a mark for a row this ingest does not touch
    existing = [(1, _hash(1, "old"))]
    db = await _ingest(redis, existing, [_row(1, "new", 2), _row(4, "new row", 3)])
    assert db.ops("UPDATE")[0]["name"] == "new"
    assert [p["id"] for p in db.ops("INSERT")] == [4]
    assert db.recorded_etag() == "etag-new"


# ── the marks ─────────────────────────────────────────────────────────────────

async def test_a_finished_writeback_protects_its_row_for_the_grace_period_only(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1_000_000.0]
    monkeypatch.setattr(pending.time, "time", lambda: clock[0])
    [mark] = await pending.mark_pending(redis, TABLE, [5])
    await pending.mark_written(redis, TABLE, 5, mark)
    assert "5" in await pending.protected(redis, TABLE)
    clock[0] += pending.recent_grace() + 1
    assert await pending.protected(redis, TABLE) == {}


async def test_a_mark_whose_writeback_never_finishes_expires(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1_000_000.0]
    monkeypatch.setattr(pending.time, "time", lambda: clock[0])
    await pending.mark_pending(redis, TABLE, [6])
    clock[0] += pending.pending_max_age() - 1
    assert "6" in await pending.protected(redis, TABLE)
    clock[0] += 2
    assert await pending.protected(redis, TABLE) == {}
    assert await redis.zcard(f"writeback:pending:{TABLE}") == 0


async def test_an_old_mark_still_holds_the_row_but_stops_forcing_rereads(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await pending.mark_pending(redis, TABLE, [2])
    real = time.time
    monkeypatch.setattr(pending.time, "time", lambda: real())
    import se_engine.sync.ingester.pipeline as pipeline_module

    monkeypatch.setattr(pipeline_module.time, "time", lambda: real() + pipeline_module.RECHECK_WINDOW_SECONDS + 1)
    db = await _ingest(redis, [(1, _hash(1, "a")), (2, _hash(2, "b"))], [_row(1, "a", 2)])
    assert db.ops("DELETE") == []
    assert db.recorded_etag() == "etag-new"


async def test_a_failed_commit_clears_its_marks(redis: Any) -> None:
    marks = await pending.mark_pending(redis, TABLE, [7, 8])
    await pending.clear_pending(redis, TABLE, [7, 8], marks)
    assert await pending.protected(redis, TABLE) == {}


async def test_a_row_with_two_queued_writes_stays_protected_until_both_are_done(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1_000_000.0]
    monkeypatch.setattr(pending.time, "time", lambda: clock[0])
    [first] = await pending.mark_pending(redis, TABLE, [5])
    [second] = await pending.mark_pending(redis, TABLE, [5])
    await pending.mark_written(redis, TABLE, 5, second)  # the later write finished first
    clock[0] += pending.recent_grace() + 1
    assert "5" in await pending.protected(redis, TABLE)  # the first is still queued
    await pending.mark_written(redis, TABLE, 5, first)
    clock[0] += pending.recent_grace() + 1
    assert await pending.protected(redis, TABLE) == {}


def test_every_writeback_goes_through_the_helper() -> None:
    """A raw XADD to queue:writeback would carry no key and set no mark."""
    src = Path(__file__).resolve().parents[2] / "src" / "se_engine"
    allowed = {"sync/pending.py", "sync/writeback/delayed.py"}  # the helper; re-adds an existing event
    pattern = re.compile(r"xadd\(\s*(\"queue:writeback\"|WRITEBACK_STREAM|self\.settings\.WRITEBACK_STREAM)")
    offenders = [
        str(p.relative_to(src)) for p in src.rglob("*.py")
        if str(p.relative_to(src)) not in allowed and pattern.search(p.read_text())
    ]
    assert offenders == []


# ── a retried append does not add the row twice ───────────────────────────────

def _sheet(*rows: tuple[Any, ...]) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["ID", "Name"])
    for r in rows:
        ws.append(list(r))
    return wb


@pytest.mark.parametrize("already_there", [True, False])
async def test_file_mode_append_is_keyed(already_there: bool) -> None:
    wb = _sheet((1, "a"), (2, "b")) if already_there else _sheet((1, "a"))
    ops = FileWriteOps(SimpleNamespace(), None)
    uploads: list[bytes] = []

    async def edit(_file_id, sheet, mutate, _request_id=None):
        result = mutate(wb[sheet])
        buf = io.BytesIO()
        wb.save(buf)
        uploads.append(buf.getvalue())
        return result, "etag"

    ops.edit = edit  # type: ignore[method-assign]
    resp = await ops.append_row("F", AppendRowRequest(sheet="Sheet1", row={"ID": 2, "Name": "b"}, pk_column="ID"))
    assert resp.already_present is already_there
    assert len(uploads) == (0 if already_there else 1)
    assert [r[0].value for r in wb["Sheet1"].iter_rows(min_row=2)] == [1, 2]


async def test_workbook_table_append_is_keyed() -> None:
    ops = WriteOps(SimpleNamespace(), None)
    calls: list[str] = []

    async def classify(*_a):
        return _SheetKind(mode="table", table_name="T", headers=["ID", "Name"])

    async def find_row_index(*_a):
        return 1

    class Client:
        async def request(self, method, *_a, **_kw):
            calls.append(method)

    ops._classify = classify  # type: ignore[method-assign]
    ops._find_row_index = find_row_index  # type: ignore[method-assign]
    ops.client = Client()
    resp = await ops.append_row("F", AppendRowRequest(sheet="Sheet1", row={"ID": 2}, pk_column="ID"))
    assert resp.already_present and calls == []


# ── a backfilled key goes only into the row that is still waiting for it ──────

@pytest.mark.parametrize("row_now, ok", [
    ((None, "new deal"), True),         # still the row we downloaded: empty key, has data
    ((41, "someone else's row"), False),  # rows moved: this row already has a key
    ((None, None), False),               # rows moved: the row is now empty
])
async def test_file_mode_key_backfill_checks_the_row_first(row_now: tuple[Any, ...], ok: bool) -> None:
    from se_engine.sharepoint.errors import Upstream as SPUpstream
    from se_engine.sharepoint.schemas import SetCellRequest

    wb = _sheet((1, "a"), row_now)
    ops = FileWriteOps(SimpleNamespace(), None)

    async def edit(_file_id, sheet, mutate, _request_id=None):
        return mutate(wb[sheet]), "etag"

    ops.edit = edit  # type: ignore[method-assign]
    req = SetCellRequest(sheet="Sheet1", row_number=3, column_header="ID", value=42, require_empty=True)
    if ok:
        await ops.set_cell("F", req)
        assert wb["Sheet1"]["A3"].value == 42
    else:
        with pytest.raises(SPUpstream):
            await ops.set_cell("F", req)
        assert wb["Sheet1"]["A3"].value == row_now[0]


async def test_workbook_api_key_backfill_checks_the_row_first() -> None:
    from se_engine.sharepoint.errors import Upstream as SPUpstream
    from se_engine.sharepoint.schemas import SetCellRequest

    ops = WriteOps(SimpleNamespace(), None)
    patched: list[str] = []

    async def used_range(*_a):
        return ["ID", "Name"], 0, 0, [[1, "a"], [41, "someone else's row"]]

    class Client:
        async def request(self, method, *_a, **_kw):
            patched.append(method)

    ops._used_range = used_range  # type: ignore[method-assign]
    ops.client = Client()
    with pytest.raises(SPUpstream):
        await ops.set_cell("F", SetCellRequest(sheet="Sheet1", row_number=3, column_header="ID",
                                               value=42, require_empty=True))
    assert patched == []
