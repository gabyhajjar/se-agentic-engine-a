"""Importer change signals (Lane L): queue:signals after a successful non-dry run.

One XADD per detected change — ``new_deal`` for added rows, ``stage_change``
for stage transitions, ``closed_won`` (not ``stage_change``) when the new
stage is ``5_closed_won``. Dry runs emit nothing; ``redis=None`` skips
silently. Reuses the fake DB/SharePoint scaffolding from ``test_import``.
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any

import fakeredis.aioredis
import pytest
from openpyxl import load_workbook

from se_engine.sync.importer import SIGNALS_STREAM, Importer

from .test_import import _DBFactory, _FakeAudit, _FakeSP, _xlsx

# Stage-rich variant of test_import's MAP_SPEC: three mapped stages including
# the closed-won terminal, plus a sav_id column so every signal field is real.
SIG_MAP_SPEC: dict[str, Any] = {
    "target_table": "funnel",
    "source": {"drop_folder": "Imports/SFDC", "filename_glob": "*.xlsx"},
    "header_map": {
        "Opportunity ID": "deal_id",
        "SAV ID": "sav_id",
        "Stage": "stage",
    },
    "value_maps": {
        "stage": {
            "Prospecting": "1_prospect",
            "Negotiate": "3_negotiate",
            "Closed Won": "5_closed_won",
        }
    },
    "transforms": {},
    "defaults": {"import_date": "{import_date}"},
    "preserve_on_upsert": [],
}

SIG_REGISTRY_ROW = SimpleNamespace(
    sharepoint_file_id="wb1",
    sheet_name="Funnel",
    pk_column="deal_id",
    columns=[
        {"name": "deal_id", "source_header": "Deal ID"},
        {"name": "sav_id", "source_header": "SAV ID"},
        {"name": "stage", "source_header": "Stage"},
        {"name": "import_date", "source_header": "Import Date"},
    ],
)


def _export_bytes() -> bytes:
    # D1 = stage transition, D2 = transition to closed-won, D3 = new deal,
    # D4 = update with UNCHANGED stage (must emit nothing).
    return _xlsx(
        "Export",
        ["Opportunity ID", "SAV ID", "Stage"],
        [
            ("D1", "S1", "Negotiate"),
            ("D2", "S2", "Closed Won"),
            ("D3", "S3", "Prospecting"),
            ("D4", "S4", "Prospecting"),
        ],
    )


def _target_bytes() -> bytes:
    return _xlsx(
        "Funnel",
        ["Deal ID", "SAV ID", "Stage", "Import Date"],
        [
            ("D1", "S1", "1_prospect", None),
            ("D2", "S2", "3_negotiate", None),
            ("D4", "S4", "1_prospect", None),
            ("D9", "S9", "5_closed_won", None),  # sheet-only, kept unmatched
        ],
    )


def _fake_sp() -> _FakeSP:
    return _FakeSP(
        files={"exp1": _export_bytes(), "wb1": _target_bytes()},
        children=[
            {"id": "exp1", "name": "sfdc-export-2026-07-06.xlsx", "is_folder": False}
        ],
    )


def _wire(monkeypatch: pytest.MonkeyPatch, sp: _FakeSP) -> None:
    monkeypatch.setattr("se_engine.sync.importer.sp", sp)
    target = _target_bytes()

    class _FakeFileOps:
        def __init__(self, settings: Any, client: Any) -> None:
            pass

        async def edit(
            self, file_id: str, sheet: str, mutate: Any, request_id: str | None = None
        ) -> tuple[Any, str]:
            wb = load_workbook(io.BytesIO(target))
            n = mutate(wb[sheet])
            return n, "etag2"

    monkeypatch.setattr("se_engine.sync.importer.FileWriteOps", _FakeFileOps)


def _factory() -> _DBFactory:
    return _DBFactory(
        map_row=SimpleNamespace(spec=dict(SIG_MAP_SPEC), enabled=True),
        registry_row=SIG_REGISTRY_ROW,
    )


async def _signals(redis: Any) -> list[dict[str, str]]:
    out = []
    for _eid, raw in await redis.xrange(SIGNALS_STREAM):
        out.append({k.decode(): v.decode() for k, v in raw.items()})
    return out


async def test_real_run_emits_signals_including_closed_won(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = fakeredis.aioredis.FakeRedis()
    _wire(monkeypatch, _fake_sp())
    imp = Importer(_factory(), _FakeAudit(), redis=redis)
    try:
        report = await imp.run("sfdc_funnel", "gaby@cisco.com", "req-sig-1")

        assert report["result"] == "ok"
        (f,) = report["files"]
        assert f["new_deals"] == 1
        assert f["updated_deals"] == 3
        assert "signals" not in f  # internal detail, not part of the report

        sigs = await _signals(redis)
        # D4's stage is unchanged -> exactly three signals, in mapped order.
        assert [s["kind"] for s in sigs] == ["stage_change", "closed_won", "new_deal"]

        stage_change, closed_won, new_deal = sigs
        assert stage_change["deal_id"] == "D1"
        assert stage_change["sav_id"] == "S1"
        assert stage_change["from_stage"] == "1_prospect"
        assert stage_change["to_stage"] == "3_negotiate"

        # 5_closed_won transitions are kind=closed_won, NOT stage_change.
        assert closed_won["deal_id"] == "D2"
        assert closed_won["from_stage"] == "3_negotiate"
        assert closed_won["to_stage"] == "5_closed_won"

        # New rows are new_deal regardless of stage; unknown fields = "".
        assert new_deal["deal_id"] == "D3"
        assert new_deal["sav_id"] == "S3"
        assert new_deal["from_stage"] == ""
        assert new_deal["to_stage"] == "1_prospect"

        assert all(s["request_id"] == "req-sig-1" for s in sigs)
        assert all(s["ts"] for s in sigs)
    finally:
        await redis.aclose()


async def test_dry_run_emits_no_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = fakeredis.aioredis.FakeRedis()
    _wire(monkeypatch, _fake_sp())
    imp = Importer(_factory(), _FakeAudit(), redis=redis)
    try:
        report = await imp.run(
            "sfdc_funnel", "gaby@cisco.com", "req-sig-2", dry_run=True
        )
        assert report["result"] == "ok"
        assert report["dry_run"] is True
        assert await redis.xlen(SIGNALS_STREAM) == 0
    finally:
        await redis.aclose()


async def test_redis_none_skips_signals_silently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(monkeypatch, _fake_sp())
    imp = Importer(_factory(), _FakeAudit())  # no redis handle at all
    report = await imp.run("sfdc_funnel", "gaby@cisco.com", "req-sig-3")
    assert report["result"] == "ok"
    (f,) = report["files"]
    assert f["new_deals"] == 1  # the run itself is unaffected
