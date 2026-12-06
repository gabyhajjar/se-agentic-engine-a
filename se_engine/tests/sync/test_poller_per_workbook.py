"""The change detector asks SharePoint once per workbook, not once per table."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import fakeredis

from se_engine.sync.detector.errors import Throttled
from se_engine.sync.detector.poller import Poller, RegistryRow


class FakeSP:
    def __init__(self, etags: dict[str, Any]) -> None:
        self.etags = etags
        self.calls: list[str] = []

    async def get_metadata(self, file_id: str, request_id: str | None = None) -> Any:
        self.calls.append(file_id)
        got = self.etags[file_id]
        if isinstance(got, Exception):
            raise got
        return SimpleNamespace(etag=got, last_modified="")


class NoAudit:
    async def write(self, **_kw: Any) -> None:
        return None


def _poller(sp: FakeSP, rows: list[RegistryRow]) -> Poller:
    settings = SimpleNamespace(SYNC_STREAM="queue:sync", REDIS_STREAM_SYNC_MAXLEN=100, NO_CHANGE_AUDIT_SAMPLE_EVERY=100)
    poller = Poller(settings, fakeredis.aioredis.FakeRedis(), None, sp, NoAudit())

    async def load_live(_name: Any) -> list[RegistryRow]:
        return rows

    poller._load_live = load_live  # type: ignore[method-assign]
    return poller


async def test_three_tables_in_two_workbooks_cost_two_calls() -> None:
    sp = FakeSP({"book-A": "e2", "book-B": "e9"})
    rows = [RegistryRow("deals", "book-A", "e1"), RegistryRow("ideas", "book-A", "e2"),
            RegistryRow("cases", "book-B", "e9")]
    report = await _poller(sp, rows)._run_once_traced(None)
    assert sorted(sp.calls) == ["book-A", "book-B"]
    assert {r["table"]: r["result"] for r in report.per_table} == {
        "deals": "change", "ideas": "no_change", "cases": "no_change"}


async def test_a_throttled_workbook_is_asked_once_and_every_table_in_it_waits() -> None:
    sp = FakeSP({"book-A": Throttled(30)})
    rows = [RegistryRow("deals", "book-A", "e1"), RegistryRow("ideas", "book-A", "e1")]
    report = await _poller(sp, rows)._run_once_traced(None)
    assert sp.calls == ["book-A"] and report.throttled == 2
