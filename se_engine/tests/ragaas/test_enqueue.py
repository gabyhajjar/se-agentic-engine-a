"""Tests for the queue:ragaas producer side (P8-7 R2.3)."""

from __future__ import annotations

from typing import Any

import pytest

from se_engine.ragaas.enqueue import STREAM, enqueue_row_event, reset_flagged_cache


class FakeRedis:
    def __init__(self, fail: bool = False) -> None:
        self.added: list[tuple[str, dict[str, Any], int]] = []
        self.fail = fail

    async def xadd(self, stream: str, fields: dict[str, Any], maxlen: int,
                   approximate: bool) -> None:
        if self.fail:
            raise RuntimeError("redis down")
        self.added.append((stream, fields, maxlen))


class FakeCursor:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows


class FakeFactory:
    def __init__(self, tables: list[str], fail: bool = False) -> None:
        self.tables = tables
        self.fail = fail

    def __call__(self) -> "FakeFactory":
        return self

    async def __aenter__(self) -> "FakeFactory":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> FakeCursor:
        if self.fail:
            raise RuntimeError("db down")
        return FakeCursor([(t,) for t in self.tables])


@pytest.fixture(autouse=True)
def _fresh_cache() -> None:
    reset_flagged_cache()


@pytest.mark.asyncio
async def test_flagged_table_enqueues_reference_shape() -> None:
    redis, factory = FakeRedis(), FakeFactory(["prevention_patterns"])
    ok = await enqueue_row_event(
        redis, factory, table="prevention_patterns", pk=7, op="upsert",
        request_id="req-9",
    )
    assert ok is True
    stream, fields, maxlen = redis.added[0]
    assert stream == STREAM
    # Invariant 1: a REFERENCE, never a snapshot.
    assert set(fields) == {"request_id", "ts", "table", "pk", "op"}
    assert fields["table"] == "prevention_patterns"
    assert fields["pk"] == "7"
    assert maxlen == 10000


@pytest.mark.asyncio
async def test_unflagged_table_is_filtered_at_source() -> None:
    redis, factory = FakeRedis(), FakeFactory(["prevention_patterns"])
    ok = await enqueue_row_event(
        redis, factory, table="funnel", pk="D-1", op="upsert", request_id="r"
    )
    assert ok is False
    assert redis.added == []


@pytest.mark.asyncio
async def test_redis_failure_is_swallowed() -> None:
    redis, factory = FakeRedis(fail=True), FakeFactory(["prevention_patterns"])
    ok = await enqueue_row_event(
        redis, factory, table="prevention_patterns", pk=1, op="delete",
        request_id="r",
    )
    assert ok is False  # logged, never raised


@pytest.mark.asyncio
async def test_flags_load_failure_fails_closed() -> None:
    redis, factory = FakeRedis(), FakeFactory([], fail=True)
    ok = await enqueue_row_event(
        redis, factory, table="prevention_patterns", pk=1, op="upsert",
        request_id="r",
    )
    assert ok is False
    assert redis.added == []


@pytest.mark.asyncio
async def test_flagged_set_is_ttl_cached() -> None:
    redis = FakeRedis()
    factory = FakeFactory(["prevention_patterns"])
    calls = {"n": 0}
    orig = factory.execute

    async def counting_execute(stmt: Any, params: Any = None) -> Any:
        calls["n"] += 1
        return await orig(stmt, params)

    factory.execute = counting_execute  # type: ignore[method-assign]
    for i in range(5):
        await enqueue_row_event(
            redis, factory, table="prevention_patterns", pk=i, op="upsert",
            request_id="r",
        )
    assert calls["n"] == 1  # one DB load for five events
    assert len(redis.added) == 5
