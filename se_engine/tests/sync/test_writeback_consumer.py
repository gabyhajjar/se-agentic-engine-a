"""Writeback retries: entries left pending are taken over and retried, not lost."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import fakeredis

from se_engine.sync import pending
from se_engine.sync.writeback.consumer import Consumer
from se_engine.sync.writeback.errors import Upstream
from se_engine.sync.writeback.processor import Processor, ProcessResult

SETTINGS = SimpleNamespace(
    WRITEBACK_STREAM="queue:writeback", WRITEBACK_GROUP="sync-writeback", DLQ_WRITEBACK="dlq:queue:writeback",
    WRITEBACK_MAX_ATTEMPTS=5, WRITEBACK_CLAIM_IDLE_MS=0, WRITEBACK_CLAIM_INTERVAL_SECONDS=60.0,
    WRITEBACK_CONCURRENCY=1, REDIS_STREAM_DLQ_MAXLEN=100, MIN_DEFER_SECONDS=30,
)


class FakeProcessor:
    parse_event = staticmethod(Processor.parse_event)

    def __init__(self, failures: int = 0) -> None:
        self.calls: list[dict[str, Any]] = []
        self.retries: list[bool] = []
        self.failures = failures

    async def process_event(self, event: Any, retry: bool = False) -> ProcessResult:
        self.calls.append(event.row)
        self.retries.append(retry)
        if self.failures:
            self.failures -= 1
            raise Upstream(503, "SharePoint busy")
        return ProcessResult("ok")


class NoAudit:
    async def write(self, **_kw: Any) -> None:
        return None


async def _setup(failures: int = 0, runtime: Any = None) -> tuple[Any, Consumer, FakeProcessor]:
    redis = fakeredis.aioredis.FakeRedis()
    processor = FakeProcessor(failures)
    consumer = Consumer(SETTINGS, redis, processor, None, NoAudit(), consumer_name="new-pod", runtime=runtime)
    await consumer._ensure_group()
    return redis, consumer, processor


async def _queue(redis: Any, pk: int, request_id: str = "req-1") -> None:
    await pending.mark_pending(redis, "accounts", [pk])
    await pending.enqueue_writeback(
        redis, request_id=request_id, actor_email="u@cisco.com", table="accounts", op="insert",
        row={"id": pk, "name": "x"}, pk=pk, maxlen=1000,
    )


async def _read(redis: Any, consumer: Consumer, name: str) -> list[tuple[str, dict[str, str]]]:
    resp = await redis.xreadgroup("sync-writeback", name, {"queue:writeback": ">"}, count=10)
    return [(i.decode(), {k.decode(): v.decode() for k, v in f.items()}) for _s, entries in resp for i, f in entries]


async def _pending_count(redis: Any) -> int:
    return (await redis.xpending("queue:writeback", "sync-writeback"))["pending"]


async def test_an_upstream_error_is_retried_instead_of_staying_pending_forever() -> None:
    redis, consumer, processor = await _setup(failures=1)
    await _queue(redis, 2)
    for eid, fields in await _read(redis, consumer, "new-pod-0"):
        await consumer._handle_entry(eid, fields)
    assert await _pending_count(redis) == 1  # not ACKed, and Redis will not redeliver it by itself

    assert await consumer._retry_stale("new-pod-0") == 1
    assert len(processor.calls) == 2
    assert processor.retries == [False, True]  # the retry gets the keyed (duplicate-safe) append
    assert await _pending_count(redis) == 0
    assert await redis.zscore("writeback:pending:accounts", "2") is None  # mark moved to "recent"
    assert await redis.zscore("writeback:recent:accounts", "2") is not None


async def test_entries_held_by_a_replaced_pod_are_taken_over() -> None:
    redis, consumer, processor = await _setup()
    await _queue(redis, 3)
    await _read(redis, consumer, "old-pod-0")  # read, then the pod went away before ACK
    assert await consumer._retry_stale("new-pod-0") == 1
    assert await _pending_count(redis) == 0 and processor.calls == [{"id": 3, "name": "x"}]


async def test_rows_of_one_bulk_request_keep_separate_retry_counters() -> None:
    redis, consumer, _processor = await _setup(failures=2)
    await _queue(redis, 1, "bulk-1")
    await _queue(redis, 2, "bulk-1")
    for eid, fields in await _read(redis, consumer, "new-pod-0"):
        await consumer._handle_entry(eid, fields)
    assert await redis.get("writeback:attempts:bulk-1:accounts:1") == b"1"
    assert await redis.get("writeback:attempts:bulk-1:accounts:2") == b"1"


async def test_the_kill_switch_also_stops_retries() -> None:
    class Off:
        async def get(self, _key: str) -> bool:
            return False

    redis, consumer, processor = await _setup(runtime=Off())
    await _queue(redis, 4)
    await _read(redis, consumer, "old-pod-0")
    task = asyncio.create_task(consumer._worker("new-pod-0"))
    await asyncio.sleep(0.2)
    consumer._stop.set()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert processor.calls == [] and await _pending_count(redis) == 1


# ── a late retry writes what the database holds now ──────────────────────────

async def test_a_late_retry_writes_current_values_not_its_own() -> None:
    from se_engine.sync.writeback.processor import TableInfo, WritebackEvent

    class Db:
        def __init__(self, row: dict[str, Any] | None) -> None:
            self.row = row
            self.sql = ""

        async def __aenter__(self) -> "Db":
            return self

        async def __aexit__(self, *_a: Any) -> bool:
            return False

        async def execute(self, stmt: Any, params: Any = None) -> Any:
            self.sql = str(stmt)
            row = self.row
            return SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: row))

    table = TableInfo("accounts", "id", "F", "Sheet1", "live", {"id": "ID", "stage": "Stage", "name": "Name"})
    # Update A (stage -> "proposal") failed; update B (stage -> "won") already reached the sheet.
    late_a = WritebackEvent("req-a", "u@cisco.com", "accounts", "update", {"id": 7, "stage": "proposal"}, "")
    db = Db({"id": 7, "stage": "won"})
    processor = Processor(lambda: db, None, None, NoAudit())
    assert await processor._current_values(table, late_a) == {"stage": "won", "id": 7}
    assert '"stage"' in db.sql and '"name"' not in db.sql  # only the columns this event writes

    gone = Processor(lambda: Db(None), None, None, NoAudit())
    assert await gone._current_values(table, late_a) is None  # deleted since: skip
