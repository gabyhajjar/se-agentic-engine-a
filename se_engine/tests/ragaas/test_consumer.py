"""Tests for the queue:ragaas consumer role (P8-7 R2.3): batch handling,
gate semantics (invariant 5), DLQ on failure, malformed-event drop."""

from __future__ import annotations

from typing import Any

import pytest

from se_engine.ragaas.consumer import RagaasConsumer
from se_engine.ragaas.enqueue import DLQ_STREAM, GROUP, STREAM
from se_engine.ragaas.publisher import PublishEvent


class FakeRedis:
    def __init__(self) -> None:
        self.added: list[tuple[str, dict[str, Any]]] = []
        self.acked: list[tuple[str, str, tuple[str, ...]]] = []

    async def xadd(self, stream: str, fields: dict[str, Any], maxlen: int,
                   approximate: bool) -> None:
        self.added.append((stream, fields))

    async def xack(self, stream: str, group: str, *ids: str) -> None:
        self.acked.append((stream, group, ids))


class FakeAudit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def write(self, **kw: Any) -> None:
        self.rows.append(kw)


class ScriptedPublisher:
    """Stands in for Publisher: outcomes / exceptions per (table, pk)."""

    def __init__(self, script: dict[tuple[str, str], Any]) -> None:
        self.script = script
        self.events: list[PublishEvent] = []

    async def handle(self, event: PublishEvent) -> str:
        self.events.append(event)
        outcome = self.script.get((event.table, event.pk), "published")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make_consumer(publisher: ScriptedPublisher) -> tuple[RagaasConsumer, FakeRedis, FakeAudit]:
    redis, audit = FakeRedis(), FakeAudit()
    consumer = RagaasConsumer(None, redis, audit, None)
    consumer._publisher = publisher  # bypass lazy client construction
    consumer._pace_publishes = _no_pace.__get__(consumer)  # type: ignore[method-assign]
    return consumer, redis, audit


async def _no_pace(self: Any) -> None:
    return None


def entry(eid: str, table: str, pk: str, op: str = "upsert") -> tuple[bytes, dict[bytes, bytes]]:
    return (
        eid.encode(),
        {b"request_id": b"req-1", b"ts": b"2026-07-15T00:00:00Z",
         b"table": table.encode(), b"pk": pk.encode(), b"op": op.encode()},
    )


@pytest.mark.asyncio
async def test_batch_handles_and_acks_every_entry() -> None:
    pub = ScriptedPublisher({("t", "1"): "published", ("t", "2"): "deleted"})
    consumer, redis, _ = make_consumer(pub)
    n = await consumer._handle_batch([entry("1-0", "t", "1"), entry("1-1", "t", "2")])
    assert n == 2
    assert [e.pk for e in pub.events] == ["1", "2"]
    assert redis.acked == [(STREAM, GROUP, ("1-0", "1-1"))]
    assert redis.added == []  # nothing dead-lettered


@pytest.mark.asyncio
async def test_handler_failure_dead_letters_and_still_acks() -> None:
    pub = ScriptedPublisher({("t", "bad"): RuntimeError("vendor down")})
    consumer, redis, _ = make_consumer(pub)
    n = await consumer._handle_batch([entry("2-0", "t", "bad"), entry("2-1", "t", "ok")])
    assert n == 2
    dlq = [(s, f) for s, f in redis.added if s == DLQ_STREAM]
    assert len(dlq) == 1
    assert dlq[0][1]["pk"] == "bad"
    assert "vendor down" in dlq[0][1]["error"]
    # The good entry was still handled; both entries ACKed (nothing wedges).
    assert redis.acked == [(STREAM, GROUP, ("2-0", "2-1"))]


@pytest.mark.asyncio
async def test_malformed_entry_is_dropped_not_dead_lettered() -> None:
    pub = ScriptedPublisher({})
    consumer, redis, _ = make_consumer(pub)
    bad = (b"3-0", {b"request_id": b"r"})  # no table/pk — nothing to retry
    n = await consumer._handle_batch([bad])
    assert n == 1
    assert pub.events == []
    assert redis.added == []
    assert redis.acked == [(STREAM, GROUP, ("3-0",))]


@pytest.mark.asyncio
async def test_no_client_dead_letters_instead_of_dropping() -> None:
    redis, audit = FakeRedis(), FakeAudit()
    consumer = RagaasConsumer(None, redis, audit, None)

    async def no_publisher() -> None:
        return None

    consumer._get_publisher = no_publisher  # type: ignore[method-assign]
    n = await consumer._handle_batch([entry("4-0", "t", "1")])
    assert n == 1
    dlq = [(s, f) for s, f in redis.added if s == DLQ_STREAM]
    assert len(dlq) == 1
    assert "unavailable" in dlq[0][1]["error"]
