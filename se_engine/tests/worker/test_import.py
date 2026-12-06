"""`python -c "import se_engine.worker"` must import cleanly and expose the app +
public wiring API — plus the importer's DB-first map loading and dry-run mode."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook

from se_engine.sharepoint import NotFound
from se_engine.sync.importer import Importer


def test_import_worker_package() -> None:
    import se_engine.worker as w

    assert hasattr(w, "app")
    assert callable(w.create_app)
    assert callable(w.build_supervisor)
    assert w.WORKER_TASK_NAMES == (
        "orchestrator_consumer",
        "sync_detector",
        "sync_ingester",
        "sync_writeback",
        "writeback_delayed_queue",
        "dashboard_sweep",
        "rules_engine",
        "signals_consumer",
        "interactions_scanner",
        "ragaas_publisher",
    )


# ────────── importer fixtures: fake DB, fake sharepoint, in-memory workbooks ──


MAP_SPEC: dict[str, Any] = {
    "target_table": "funnel",
    "source": {"drop_folder": "Imports/SFDC", "filename_glob": "*.xlsx"},
    "header_map": {"Opportunity ID": "deal_id", "Stage": "stage"},
    "value_maps": {"stage": {"Prospecting": "prospect", "Closed Won": "closed_won"}},
    "transforms": {},
    "defaults": {"import_date": "{import_date}"},
    "preserve_on_upsert": ["notes"],
}

REGISTRY_ROW = SimpleNamespace(
    sharepoint_file_id="wb1",
    sheet_name="Funnel",
    pk_column="deal_id",
    columns=[
        {"name": "deal_id", "source_header": "Deal ID"},
        {"name": "stage", "source_header": "Stage"},
        {"name": "import_date", "source_header": "Import Date"},
        {"name": "notes", "source_header": "Notes"},
    ],
)


def _xlsx(sheet: str, headers: list[str], rows: list[tuple]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(headers)
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _export_bytes() -> bytes:
    # D1 = update, D2 = new, D3 = quarantined (unmapped stage value).
    return _xlsx(
        "Export",
        ["Opportunity ID", "Stage"],
        [("D1", "Prospecting"), ("D2", "Closed Won"), ("D3", "Weird Stage")],
    )


def _target_bytes() -> bytes:
    # D1 exists (curated note to preserve); D9 is sheet-only (kept unmatched).
    return _xlsx(
        "Funnel",
        ["Deal ID", "Stage", "Import Date", "Notes"],
        [("D1", "prospect", None, "keep me"), ("D9", "closed_won", None, "old row")],
    )


@dataclass
class _Res:
    row: Any

    def first(self) -> Any:
        return self.row


@dataclass
class _DBSession:
    f: "_DBFactory"

    async def __aenter__(self) -> "_DBSession":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> _Res:
        sql = str(stmt)
        self.f.executes.append((sql, params))
        if "app.import_maps" in sql:
            if self.f.raise_on_maps:
                raise RuntimeError('relation "app.import_maps" does not exist')
            return _Res(self.f.map_row)
        if "app.table_registry" in sql:
            return _Res(self.f.registry_row)
        return _Res(None)


class _DBFactory:
    def __init__(
        self, map_row: Any = None, registry_row: Any = None, raise_on_maps: bool = False
    ) -> None:
        self.map_row = map_row
        self.registry_row = registry_row
        self.raise_on_maps = raise_on_maps
        self.executes: list[tuple[str, Any]] = []

    def __call__(self) -> _DBSession:
        return _DBSession(self)


class _FakeAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def write(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    def actions(self) -> list[str]:
        return [c["action"] for c in self.calls]


@dataclass
class _FakeSP:
    """Stands in for the `se_engine.sharepoint` module inside the importer."""

    files: dict[str, bytes]
    children: list[dict[str, Any]]
    NotFound: type = NotFound
    moved: list[tuple[str, str]] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)
    facade_calls: int = 0

    async def list_folder(self, path: str, request_id: str | None = None) -> list[dict]:
        return self.children

    def stream_content(self, file_id: str, request_id: str | None = None):
        data = self.files[file_id]

        async def gen():
            yield data

        return gen()

    async def ensure_folder(self, path: str, request_id: str | None = None) -> None:
        self.folders.append(path)

    async def move_item(
        self, item_id: str, dest: str, request_id: str | None = None
    ) -> None:
        self.moved.append((item_id, dest))

    async def get_facade(self) -> SimpleNamespace:
        self.facade_calls += 1
        return SimpleNamespace(settings=None, client=None)


def _fake_sp() -> _FakeSP:
    return _FakeSP(
        files={"exp1": _export_bytes(), "wb1": _target_bytes()},
        children=[{"id": "exp1", "name": "sfdc-export-2026-07-01.xlsx", "is_folder": False}],
    )


def _wire(monkeypatch: pytest.MonkeyPatch, sp: _FakeSP) -> None:
    monkeypatch.setattr("se_engine.sync.importer.sp", sp)


# ────────── dry run: full report, zero writes ──────────


async def test_dry_run_reports_counts_without_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sp = _fake_sp()
    _wire(monkeypatch, sp)
    factory = _DBFactory(
        map_row=SimpleNamespace(spec=dict(MAP_SPEC), enabled=True),
        registry_row=REGISTRY_ROW,
    )
    audit = _FakeAudit()
    imp = Importer(factory, audit)

    report = await imp.run("sfdc_funnel", "gaby@cisco.com", "req-1", dry_run=True)

    assert report["result"] == "ok"
    assert report["dry_run"] is True
    assert report["would_add"] == 1        # D2
    assert report["would_upsert"] == 1     # D1
    sample = report["quarantined_sample"]
    assert len(sample) == 1
    assert sample[0]["column"] == "stage"
    assert "unmapped value" in sample[0]["error_message"]

    (f,) = report["files"]
    assert f["result"] == "ok"
    assert f["rows_in_file"] == 3
    assert f["rows_mapped"] == 2
    assert f["rows_quarantined"] == 1
    assert f["rows_written"] == 0          # nothing written on a dry run
    assert f["kept_unmatched"] == 1        # D9 stays

    # No sheet rewrite, no archive move, no write-capable client at all.
    assert sp.moved == []
    assert sp.folders == []
    assert sp.facade_calls == 0

    # One summary breadcrumb (import_dry_run/ok); no per-row error audits.
    assert audit.actions() == ["import_dry_run"]
    assert audit.calls[0]["result"] == "ok"
    assert audit.calls[0]["payload"]["dry_run"] is True


# ────────── real run baseline: sheet rewrite + archive move ──────────


async def test_real_run_writes_sheet_and_archives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sp = _fake_sp()
    _wire(monkeypatch, sp)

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

    factory = _DBFactory(
        map_row=SimpleNamespace(spec=dict(MAP_SPEC), enabled=True),
        registry_row=REGISTRY_ROW,
    )
    audit = _FakeAudit()
    imp = Importer(factory, audit)

    report = await imp.run("sfdc_funnel", "gaby@cisco.com", "req-2")

    assert report["result"] == "ok"
    assert "dry_run" not in report
    (f,) = report["files"]
    assert f["rows_written"] == 3          # 2 imported + 1 kept-unmatched (D9)
    assert f["new_deals"] == 1
    assert f["updated_deals"] == 1
    assert f["kept_unmatched"] == 1
    assert sp.facade_calls == 1
    assert sp.folders == ["Imports/SFDC/processed"]
    assert sp.moved == [("exp1", "Imports/SFDC/processed")]
    # Summary + one per-row error breadcrumb.
    assert audit.actions() == ["import_completed", "import_row_error"]


# ────────── DB-first map loading with YAML fallback ──────────


async def test_map_loaded_db_first_decodes_json_string(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # DB spec (a JSON string, as asyncpg may hand JSONB back) names a target
    # that is not registered — proving the DB row won over the YAML pack.
    db_spec = json.dumps({**MAP_SPEC, "target_table": "db_only_table"})
    factory = _DBFactory(
        map_row=SimpleNamespace(spec=db_spec, enabled=True), registry_row=None
    )
    monkeypatch.setattr(
        "se_engine.sync.importer.load_import_map",
        lambda name: pytest.fail("YAML fallback must not be consulted"),
    )
    imp = Importer(factory, _FakeAudit())
    out = await imp.run("sfdc_funnel", "gaby@cisco.com", "req-3")
    assert out == {"result": "target_not_registered", "table": "db_only_table"}


async def test_map_falls_back_to_yaml_when_table_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Old stack: app.import_maps does not exist -> the SELECT raises -> YAML wins.
    factory = _DBFactory(raise_on_maps=True, registry_row=None)
    monkeypatch.setattr(
        "se_engine.sync.importer.load_import_map",
        lambda name: {**MAP_SPEC, "target_table": "yaml_table"},
    )
    imp = Importer(factory, _FakeAudit())
    out = await imp.run("sfdc_funnel", "gaby@cisco.com", "req-4")
    assert out == {"result": "target_not_registered", "table": "yaml_table"}


async def test_map_falls_back_to_yaml_when_row_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _DBFactory(map_row=None, registry_row=None)
    monkeypatch.setattr(
        "se_engine.sync.importer.load_import_map",
        lambda name: {**MAP_SPEC, "target_table": "yaml_table"},
    )
    imp = Importer(factory, _FakeAudit())
    out = await imp.run("sfdc_funnel", "gaby@cisco.com", "req-5")
    assert out == {"result": "target_not_registered", "table": "yaml_table"}


async def test_disabled_db_row_refuses_and_never_falls_back_to_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A DISABLED seeded map must actually be disabled: no YAML fallback, no
    # processing — a {result: disabled} summary plus an import_denied audit row.
    factory = _DBFactory(
        map_row=SimpleNamespace(spec=dict(MAP_SPEC), enabled=False),
        registry_row=REGISTRY_ROW,
    )
    monkeypatch.setattr(
        "se_engine.sync.importer.load_import_map",
        lambda name: pytest.fail("YAML fallback must not be consulted for a disabled row"),
    )
    audit = _FakeAudit()
    imp = Importer(factory, audit)

    out = await imp.run("sfdc_funnel", "gaby@cisco.com", "req-disabled")

    assert out == {"result": "disabled", "map": "sfdc_funnel"}
    assert audit.actions() == ["import_denied"]
    assert audit.calls[0]["result"] == "denied"
    assert audit.calls[0]["resource"] == "import_map:sfdc_funnel"
    assert "disabled" in audit.calls[0]["error"]


async def test_unknown_map_everywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = _DBFactory(map_row=None)
    monkeypatch.setattr("se_engine.sync.importer.load_import_map", lambda name: None)
    imp = Importer(factory, _FakeAudit())
    out = await imp.run("nope", "gaby@cisco.com", "req-6")
    assert out == {"result": "unknown_map", "map": "nope"}


# ────────── dry-run date default sanity (the {import_date} stamp) ──────────


async def test_dry_run_stamps_import_date_from_filename(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    class _Validator:
        async def validate_row(self, table: str, row: dict[str, Any]) -> list:
            seen.append(dict(row))
            return []

    sp = _fake_sp()
    _wire(monkeypatch, sp)
    factory = _DBFactory(
        map_row=SimpleNamespace(spec=dict(MAP_SPEC), enabled=True),
        registry_row=REGISTRY_ROW,
    )
    imp = Importer(factory, _FakeAudit(), validator=_Validator())
    await imp.run("sfdc_funnel", "gaby@cisco.com", "req-7", dry_run=True)
    assert all(r["import_date"] == date(2026, 7, 1) for r in seen)
