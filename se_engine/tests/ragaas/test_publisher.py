"""Tests for the Publisher decision table (P8-7 R1.1; invariants 1/3/4/8)."""

from __future__ import annotations

from typing import Any, Mapping

import pytest

from se_engine.ragaas.publisher import PublishEvent, Publisher
from se_engine.ragaas.renderer import CollectionSpec

SPEC = CollectionSpec(
    table="win_stories",
    collection="win_stories",
    pk_column="win_id",
    title_template="{account_name} — {deal_id}",
    doc_template="Competitor: {competitor}\nStrategy: {strategy_summary}",
    accesslevel=["se"],
    workbook_url="https://tenant.sharepoint.invalid/sites/se/Field_Enablement.xlsx",
    row_filter=[{"column": "reusable", "op": "eq", "value": True}],
)

ROW = {
    "win_id": 9,
    "account_name": "Al Noor Banking Group",
    "deal_id": "006UAE00101AAK",
    "competitor": "NetPole Systems",
    "strategy_summary": "failover demo",
    "reusable": True,
    "_ingested_at": "2026-07-15",
}


class FakeClient:
    def __init__(self) -> None:
        self.published: list[str] = []
        self.deleted: list[str] = []

    async def ingest(self, doc: Any) -> None:
        self.published.append(doc.id)

    async def delete(self, doc_id: str, user_id: str) -> None:
        self.deleted.append(doc_id)


class AuditSpy:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def __call__(self, **kw: Any) -> None:
        self.rows.append(kw)


def make_publisher(
    spec: CollectionSpec | None, row: Mapping[str, Any] | None
) -> tuple[Publisher, FakeClient, AuditSpy]:
    client = FakeClient()
    audit = AuditSpy()

    async def load_spec(table: str) -> CollectionSpec | None:
        return spec

    async def load_row(table: str, pk: str) -> Mapping[str, Any] | None:
        return row

    return Publisher(client, load_spec, load_row, audit=audit), client, audit  # type: ignore[arg-type]


EVENT = PublishEvent(request_id="req-1", table="win_stories", pk="9")


@pytest.mark.asyncio
async def test_matching_row_publishes_and_audits() -> None:
    pub, client, audit = make_publisher(SPEC, ROW)
    assert await pub.handle(EVENT) == "published"
    assert client.published == ["se-engine://win_stories/9"]
    assert client.deleted == []
    assert audit.rows[0]["action"] == "ragaas_publish"
    assert audit.rows[0]["request_id"] == "req-1"
    assert audit.rows[0]["resource"] == "se-engine://win_stories/9"


@pytest.mark.asyncio
async def test_predicate_exit_deletes() -> None:
    # Invariant 3: reusable flipped false → the doc must leave the index.
    row = dict(ROW, reusable=False)
    pub, client, audit = make_publisher(SPEC, row)
    assert await pub.handle(EVENT) == "deleted"
    assert client.deleted == ["se-engine://win_stories/9"]
    assert client.published == []
    assert audit.rows[0]["payload"] == {"reason": "predicate_exit"}


@pytest.mark.asyncio
async def test_missing_row_deletes() -> None:
    pub, client, audit = make_publisher(SPEC, None)
    assert await pub.handle(EVENT) == "deleted"
    assert client.deleted == ["se-engine://win_stories/9"]
    assert audit.rows[0]["payload"] == {"reason": "row_deleted"}


@pytest.mark.asyncio
async def test_opted_out_table_deletes() -> None:
    # Invariant 4: opt-out must remove already-published docs.
    spec = SPEC.model_copy(update={"opt_in": False})
    pub, client, audit = make_publisher(spec, ROW)
    assert await pub.handle(EVENT) == "deleted"
    assert client.deleted == ["se-engine://win_stories/9"]
    assert audit.rows[0]["payload"] == {"reason": "opted_out"}


@pytest.mark.asyncio
async def test_never_opted_in_skips_silently() -> None:
    pub, client, audit = make_publisher(None, ROW)
    assert await pub.handle(EVENT) == "skipped"
    assert client.deleted == [] and client.published == []
    assert audit.rows == []


@pytest.mark.asyncio
async def test_unknown_filter_op_fails_closed() -> None:
    # A bad row_filter must never leak a row into the index.
    spec = SPEC.model_copy(
        update={"row_filter": [{"column": "reusable", "op": "regex", "value": ".*"}]}
    )
    pub, client, _ = make_publisher(spec, ROW)
    assert await pub.handle(EVENT) == "deleted"
    assert client.deleted == ["se-engine://win_stories/9"]


@pytest.mark.asyncio
async def test_gate_off_pauses_publish_and_marks_resync() -> None:
    # Invariant 5: kill switch pauses NEW publishes; the pause degrades to a
    # re-sync marker (never a silent skip).
    client = FakeClient()
    audit = AuditSpy()
    marked: list[str] = []

    async def load_spec(table: str) -> CollectionSpec | None:
        return SPEC

    async def load_row(table: str, pk: str) -> Mapping[str, Any] | None:
        return ROW

    async def gate() -> bool:
        return False

    async def resync(table: str) -> None:
        marked.append(table)

    pub = Publisher(client, load_spec, load_row, audit=audit,  # type: ignore[arg-type]
                    publish_gate=gate, mark_resync=resync)
    assert await pub.handle(EVENT) == "paused"
    assert client.published == []
    assert marked == ["win_stories"]
    assert audit.rows[0]["result"] == "denied"


@pytest.mark.asyncio
async def test_gate_off_still_deletes() -> None:
    # Deletes always propagate — right-to-forget survives the safety switch.
    client = FakeClient()
    marked: list[str] = []

    async def load_spec(table: str) -> CollectionSpec | None:
        return SPEC

    async def load_row(table: str, pk: str) -> Mapping[str, Any] | None:
        return None  # row gone

    async def gate() -> bool:
        return False

    async def resync(table: str) -> None:
        marked.append(table)

    pub = Publisher(client, load_spec, load_row,  # type: ignore[arg-type]
                    publish_gate=gate, mark_resync=resync)
    assert await pub.handle(EVENT) == "deleted"
    assert client.deleted == ["se-engine://win_stories/9"]
    assert marked == []


@pytest.mark.asyncio
async def test_broken_gate_fails_closed() -> None:
    # An off-by-default switch reads as CLOSED when the settings store breaks.
    client = FakeClient()

    async def load_spec(table: str) -> CollectionSpec | None:
        return SPEC

    async def load_row(table: str, pk: str) -> Mapping[str, Any] | None:
        return ROW

    async def gate() -> bool:
        raise RuntimeError("settings store down")

    pub = Publisher(client, load_spec, load_row, publish_gate=gate)  # type: ignore[arg-type]
    assert await pub.handle(EVENT) == "paused"
    assert client.published == []
