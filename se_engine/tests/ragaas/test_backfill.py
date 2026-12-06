"""Tests for backfill / purge / verify (P8-7 R2.4/R2.4a/R2.7)."""

from __future__ import annotations

from typing import Any

import pytest

from se_engine.ragaas import backfill as bf
from se_engine.ragaas import enqueue
from se_engine.ragaas.renderer import CollectionSpec
from se_engine.ragaas.schemas import DocStatus

SPEC = CollectionSpec(
    table="prevention_patterns",
    collection="prevention_patterns",
    pk_column="pattern_id",
    title_template="{title}",
    doc_template="{title}",
    accesslevel=["se"],
)


class FakeClient:
    def __init__(self, ledger: list[DocStatus]) -> None:
        self.ledger = ledger

    async def ingest_status(self) -> list[DocStatus]:
        return self.ledger


class FakeRedis:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []

    async def xadd(self, stream: str, fields: dict[str, Any], maxlen: int,
                   approximate: bool) -> None:
        self.added.append(fields)


def ledger_entry(docid: str, status: str = "update completed") -> DocStatus:
    return DocStatus(docid=docid, action="add", status=status, error_status="")


@pytest.fixture(autouse=True)
def _patch_loaders(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "spec": SPEC, "pks": ["1", "2"], "synced": [], "flagged": ["prevention_patterns"],
    }

    async def load_spec(factory: Any, table: str) -> CollectionSpec | None:
        return state["spec"]

    async def iter_pks(factory: Any, spec: CollectionSpec) -> list[str]:
        return state["pks"]

    async def load_row(factory: Any, spec: CollectionSpec, pk: str) -> Any:
        # verify()'s expected side loads rows to apply the row filter; the
        # test rows all match (title present, no filter on SPEC).
        return {"pattern_id": pk, "title": f"Pattern {pk}", "_ingested_at": "2026-07-15"}

    async def mark_synced(factory: Any, table: str) -> None:
        state["synced"].append(table)

    async def list_flagged(factory: Any) -> list[str]:
        return state["flagged"]

    async def flagged_tables(factory: Any) -> frozenset[str]:
        return frozenset(state["flagged"])

    monkeypatch.setattr(bf.loaders, "load_spec", load_spec)
    monkeypatch.setattr(bf.loaders, "iter_pks", iter_pks)
    monkeypatch.setattr(bf.loaders, "load_row", load_row)
    monkeypatch.setattr(bf.loaders, "mark_synced", mark_synced)
    monkeypatch.setattr(bf.loaders, "list_flagged_tables", list_flagged)
    monkeypatch.setattr(enqueue, "_flagged_tables", flagged_tables)
    return state


@pytest.mark.asyncio
async def test_backfill_enqueues_rows_and_stray_deletes(_patch_loaders: dict[str, Any]) -> None:
    # DB has pks 1,2; ledger has 2 and a stray 9 → 2 upserts + 1 delete.
    client = FakeClient([
        ledger_entry("se-engine://prevention_patterns/2"),
        ledger_entry("se-engine://prevention_patterns/9"),
        ledger_entry("se-engine://other_table/1"),  # different table: untouched
    ])
    redis = FakeRedis()
    result = await bf.backfill_table(
        None, redis, client, "prevention_patterns", request_id="req-bf"  # type: ignore[arg-type]
    )
    ops = [(f["pk"], f["op"]) for f in redis.added]
    assert ("1", "upsert") in ops and ("2", "upsert") in ops
    assert ("9", "delete") in ops
    assert len(ops) == 3
    assert result["stray_deletes"] == 1
    assert _patch_loaders["synced"] == ["prevention_patterns"]


@pytest.mark.asyncio
async def test_opted_out_backfill_is_pure_deletion(_patch_loaders: dict[str, Any]) -> None:
    _patch_loaders["spec"] = SPEC.model_copy(update={"opt_in": False})
    client = FakeClient([
        ledger_entry("se-engine://prevention_patterns/1"),
        ledger_entry("se-engine://prevention_patterns/2"),
    ])
    redis = FakeRedis()
    result = await bf.backfill_table(
        None, redis, client, "prevention_patterns", request_id="req"  # type: ignore[arg-type]
    )
    assert all(f["op"] == "delete" for f in redis.added)
    assert len(redis.added) == 2
    assert result["db_rows"] == 0


@pytest.mark.asyncio
async def test_verify_pass_when_in_sync(_patch_loaders: dict[str, Any]) -> None:
    client = FakeClient([
        ledger_entry("se-engine://prevention_patterns/1"),
        ledger_entry("se-engine://prevention_patterns/2"),
    ])
    report = await bf.verify_tables(None, client)  # type: ignore[arg-type]
    assert report["result"] == "PASS"
    assert "ALL 1 TABLES IN SYNC" in report["line"]


@pytest.mark.asyncio
async def test_verify_fails_on_missing_stray_or_errored(_patch_loaders: dict[str, Any]) -> None:
    client = FakeClient([
        ledger_entry("se-engine://prevention_patterns/1"),
        ledger_entry("se-engine://prevention_patterns/9"),           # stray
        ledger_entry("se-engine://prevention_patterns/2", status="Ingestion_error"),
    ])
    report = await bf.verify_tables(None, client)  # type: ignore[arg-type]
    assert report["result"] == "FAIL"
    t = report["tables"][0]
    assert t["strays"] == ["se-engine://prevention_patterns/9"]
    assert t["errored"] == ["se-engine://prevention_patterns/2"]


@pytest.mark.asyncio
async def test_delete_journaled_entries_read_as_absent(_patch_loaders: dict[str, Any]) -> None:
    # The ledger keeps deleted docids with action=delete (live-verified) —
    # they are NOT in the index, so no stray, no false-FAIL.
    _patch_loaders["pks"] = ["1"]
    client = FakeClient([
        ledger_entry("se-engine://prevention_patterns/1"),
        DocStatus(docid="se-engine://prevention_patterns/5", action="delete",
                  status="update completed", error_status=""),
    ])
    report = await bf.verify_tables(None, client)  # type: ignore[arg-type]
    assert report["result"] == "PASS"
