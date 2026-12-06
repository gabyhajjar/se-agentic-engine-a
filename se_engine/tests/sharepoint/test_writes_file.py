"""Unit tests for the file-level write fallback (C4) + structural ops (W1).

Stub GraphClient: canned metadata/download/upload; uploads captured so tests
re-open the produced workbook and assert the mutation. Covers all five ops,
the structural trio (rename_header / create_sheet / rewrite_lists), the
ETag-conditional retry on 412, and the WriteRouter's 501-triggered
fallback + per-file caching.
"""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet.datavalidation import DataValidation

import se_engine.sharepoint as se_sp
from se_engine.sharepoint import facade as sp_facade
from se_engine.sharepoint.errors import InputError, NotFound, Upstream
from se_engine.sharepoint.schemas import (
    AddColumnRequest,
    AppendRowRequest,
    DeleteRowRequest,
    SetCellRequest,
    UpdateRowRequest,
)
from se_engine.sharepoint.writes_file import FileWriteOps
from se_engine.sharepoint.writes_router import WriteRouter


def make_workbook_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Funnel_Creation"
    ws.append(["Idea ID", "Idea Title", "SE Owner"])
    ws.append([1, "First idea", "a@x.com"])
    ws.append([2, "Second idea", "b@x.com"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_workbook_with_lists_bytes() -> bytes:
    """Workbook shaped like the generator's output: a data sheet whose 'Stage'
    column has a dropdown DataValidation referencing a hidden _Lists sheet."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Funnel_Creation"
    ws.append(["Idea ID", "Idea Title", "Stage"])
    ws.append([1, "First idea", "a"])
    ws.append([2, "Second idea", "b"])
    lists_ws = wb.create_sheet("_Lists")
    lists_ws.cell(row=1, column=1, value="stage")
    for r, v in enumerate(["a", "b", "c"], start=2):
        lists_ws.cell(row=r, column=1, value=v)
    lists_ws.cell(row=1, column=2, value="region")
    for r, v in enumerate(["emea", "amer", "apjc", "global"], start=2):
        lists_ws.cell(row=r, column=2, value=v)
    lists_ws.sheet_state = "hidden"
    dv = DataValidation(type="list", formula1="_Lists!$A$2:$A$4",
                        allow_blank=True, showErrorMessage=True)
    ws.add_data_validation(dv)
    dv.add("C2:C500")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class FakeResp:
    def __init__(self, payload: dict[str, Any]):
        self._payload = payload
        self.headers: dict[str, str] = {}

    def json(self) -> dict[str, Any]:
        return self._payload


class StubClient:
    def __init__(self, workbook: bytes, fail_first_upload: bool = False):
        self.workbook = workbook
        self.uploads: list[bytes] = []
        self.if_match_seen: list[str | None] = []
        self.downloads = 0
        self._fail_first_upload = fail_first_upload

    async def request(self, method: str, path: str, *, op: str, content=None,
                      headers_extra=None, **kw) -> FakeResp:
        if method == "GET" and "$select=eTag" in path:
            return FakeResp({"eTag": f"e{self.downloads}"})
        if method == "PUT" and path.endswith("/content"):
            self.if_match_seen.append((headers_extra or {}).get("If-Match"))
            if self._fail_first_upload and not self.uploads:
                self.uploads.append(b"")  # mark the attempt
                raise Upstream(412, "precondition failed")
            self.uploads.append(content)
            self.workbook = content  # subsequent downloads see the new bytes
            return FakeResp({"eTag": "new"})
        raise AssertionError(f"unexpected request {method} {path}")

    async def stream(self, path: str, *, op: str, request_id=None):
        self.downloads += 1
        yield self.workbook


def make_ops(fail_first_upload: bool = False) -> tuple[FileWriteOps, StubClient]:
    client = StubClient(make_workbook_bytes(), fail_first_upload)
    settings = SimpleNamespace(SHAREPOINT_SITE_ID="site")
    return FileWriteOps(settings, client), client  # type: ignore[arg-type]


def last_sheet(client: StubClient):
    wb = load_workbook(io.BytesIO(client.uploads[-1]))
    return wb["Funnel_Creation"]


async def test_append_row_by_headers():
    ops, client = make_ops()
    resp = await ops.append_row(
        "f1",
        AppendRowRequest(sheet="Funnel_Creation",
                         row={"Idea ID": 3, "Idea Title": "Third", "SE Owner": "c@x.com"}),
    )
    assert resp.ok
    ws = last_sheet(client)
    assert [c.value for c in ws[4]] == [3, "Third", "c@x.com"]


async def test_update_row_by_pk():
    ops, client = make_ops()
    await ops.update_row(
        "f1",
        UpdateRowRequest(sheet="Funnel_Creation", pk_column="Idea ID", pk_value=2,
                         changes={"Idea Title": "Renamed"}),
    )
    ws = last_sheet(client)
    assert ws.cell(row=3, column=2).value == "Renamed"


async def test_update_missing_pk_raises_notfound():
    ops, _ = make_ops()
    with pytest.raises(NotFound):
        await ops.update_row(
            "f1",
            UpdateRowRequest(sheet="Funnel_Creation", pk_column="Idea ID",
                             pk_value=99, changes={"Idea Title": "x"}),
        )


async def test_delete_row():
    ops, client = make_ops()
    await ops.delete_row(
        "f1", DeleteRowRequest(sheet="Funnel_Creation", pk_column="Idea ID", pk_value=1)
    )
    ws = last_sheet(client)
    assert ws.cell(row=2, column=1).value == 2  # row 2 shifted up


async def test_set_cell_by_row_number():
    ops, client = make_ops()
    await ops.set_cell(
        "f1", SetCellRequest(sheet="Funnel_Creation", row_number=3,
                             column_header="Idea ID", value=42)
    )
    ws = last_sheet(client)
    assert ws.cell(row=3, column=1).value == 42


async def test_add_column_sequential_fill():
    ops, client = make_ops()
    resp = await ops.add_column(
        "f1", AddColumnRequest(sheet="Funnel_Creation", column_name="RowNum")
    )
    assert resp.rows_filled == 2
    ws = last_sheet(client)
    assert ws.cell(row=1, column=4).value == "RowNum"
    assert ws.cell(row=2, column=4).value == 1
    assert ws.cell(row=3, column=4).value == 2


async def test_add_column_empty_fill_writes_header_only():
    ops, client = make_ops()
    resp = await ops.add_column(
        "f1", AddColumnRequest(sheet="Funnel_Creation", column_name="Status",
                               fill="empty")
    )
    assert resp.rows_filled == 0
    ws = last_sheet(client)
    assert ws.cell(row=1, column=4).value == "Status"
    assert ws.cell(row=2, column=4).value is None  # no backfill
    assert ws.cell(row=3, column=4).value is None


async def test_add_column_unknown_fill_rejected():
    ops, client = make_ops()
    with pytest.raises(InputError):
        await ops.add_column(
            "f1", AddColumnRequest(sheet="Funnel_Creation", column_name="X",
                                   fill="zeros")
        )
    assert client.uploads == []  # rejected before any Graph traffic


async def test_etag_conflict_retries_with_fresh_download():
    ops, client = make_ops(fail_first_upload=True)
    resp = await ops.set_cell(
        "f1", SetCellRequest(sheet="Funnel_Creation", row_number=2,
                             column_header="Idea Title", value="v2")
    )
    assert resp.ok
    assert client.downloads == 2  # re-downloaded after the 412


# ────────── structural ops (W1) ──────────


async def test_rename_header_rewrites_cell():
    ops, client = make_ops()
    resp = await ops.rename_header("f1", "Funnel_Creation", "Idea Title", "Title")
    assert resp.ok
    ws = last_sheet(client)
    assert [c.value for c in ws[1]] == ["Idea ID", "Title", "SE Owner"]
    assert ws.cell(row=2, column=2).value == "First idea"  # data untouched


async def test_rename_header_missing_raises_notfound():
    ops, _ = make_ops()
    with pytest.raises(NotFound):
        await ops.rename_header("f1", "Funnel_Creation", "Nope", "Title")


async def test_rename_header_target_exists_409():
    ops, _ = make_ops()
    with pytest.raises(Upstream) as ei:
        await ops.rename_header("f1", "Funnel_Creation", "Idea Title", "SE Owner")
    assert ei.value.status == 409


async def test_rename_header_retries_on_412():
    ops, client = make_ops(fail_first_upload=True)
    resp = await ops.rename_header("f1", "Funnel_Creation", "Idea Title", "Title")
    assert resp.ok
    assert client.downloads == 2  # re-downloaded after the 412


async def test_create_sheet_with_dropdowns_builds_lists_and_validation():
    ops, client = make_ops()
    resp = await ops.create_sheet(
        "f1", "Handoffs",
        headers=["Handoff ID", "Status", "Owner"],
        dropdowns={"Status": "handoff_status"},
        lists={"handoff_status": ["pending", "accepted", "closed"]},
        tab_color="EFC08C",
    )
    assert resp.ok
    wb = load_workbook(io.BytesIO(client.uploads[-1]))
    ws = wb["Handoffs"]
    assert [c.value for c in ws[1]][:3] == ["Handoff ID", "Status", "Owner"]
    assert ws.freeze_panes == "A2"
    lists_ws = wb["_Lists"]
    assert lists_ws.sheet_state == "hidden"
    assert lists_ws.cell(row=1, column=1).value == "handoff_status"
    assert [lists_ws.cell(row=r, column=1).value for r in (2, 3, 4)] == [
        "pending", "accepted", "closed"
    ]
    dvs = ws.data_validations.dataValidation
    assert len(dvs) == 1
    assert dvs[0].formula1 == "_Lists!$A$2:$A$4"
    assert str(dvs[0].sqref) == "B2:B500"


async def test_create_sheet_reuses_existing_lists_column():
    client = StubClient(make_workbook_with_lists_bytes())
    ops = FileWriteOps(SimpleNamespace(SHAREPOINT_SITE_ID="site"), client)  # type: ignore[arg-type]
    await ops.create_sheet(
        "f1", "Handoffs",
        headers=["Handoff ID", "Stage"],
        dropdowns={"Stage": "stage"},  # already on _Lists — no values needed
    )
    wb = load_workbook(io.BytesIO(client.uploads[-1]))
    dvs = wb["Handoffs"].data_validations.dataValidation
    assert dvs[0].formula1 == "_Lists!$A$2:$A$4"  # existing 3-value range reused
    # _Lists untouched: still exactly two taxonomy columns
    assert wb["_Lists"].cell(row=1, column=3).value is None


async def test_create_sheet_existing_name_409():
    ops, _ = make_ops()
    with pytest.raises(Upstream) as ei:
        await ops.create_sheet("f1", "Funnel_Creation", headers=["A"])
    assert ei.value.status == 409


async def test_create_sheet_dropdown_without_values_rejected():
    ops, _ = make_ops()
    with pytest.raises(InputError):
        await ops.create_sheet(
            "f1", "New_Sheet", headers=["Status"],
            dropdowns={"Status": "missing_tax"},  # not on _Lists, no lists arg
        )


async def test_rewrite_lists_updates_clears_tail_and_fixes_ranges():
    client = StubClient(make_workbook_with_lists_bytes())
    ops = FileWriteOps(SimpleNamespace(SHAREPOINT_SITE_ID="site"), client)  # type: ignore[arg-type]
    summary = await ops.rewrite_lists(
        "f1",
        {
            "stage": ["a", "b", "c", "d", "e"],  # grew 3 → 5
            "region": ["emea", "amer"],          # shrank 4 → 2
            "brand_new": ["x", "y"],             # created
        },
    )
    assert summary == {
        "updated": ["brand_new", "region", "stage"],
        "dropdowns_rebuilt": 0,
        "validations_fixed": 1,
    }
    wb = load_workbook(io.BytesIO(client.uploads[-1]))
    lists_ws = wb["_Lists"]
    assert [lists_ws.cell(row=r, column=1).value for r in range(2, 8)] == [
        "a", "b", "c", "d", "e", None
    ]
    # shrunk region list: stale tail values cleared
    assert [lists_ws.cell(row=r, column=2).value for r in range(2, 7)] == [
        "emea", "amer", None, None, None
    ]
    # new taxonomy appended in the next free column
    assert lists_ws.cell(row=1, column=3).value == "brand_new"
    assert [lists_ws.cell(row=r, column=3).value for r in (2, 3)] == ["x", "y"]
    # grown stage list: the referencing DataValidation was extended to $A$6
    dvs = wb["Funnel_Creation"].data_validations.dataValidation
    assert dvs[0].formula1 == "_Lists!$A$2:$A$6"


async def test_rewrite_lists_shrink_leaves_validation_range_alone():
    client = StubClient(make_workbook_with_lists_bytes())
    ops = FileWriteOps(SimpleNamespace(SHAREPOINT_SITE_ID="site"), client)  # type: ignore[arg-type]
    summary = await ops.rewrite_lists("f1", {"stage": ["a", "b"]})
    assert summary == {"updated": ["stage"], "dropdowns_rebuilt": 0,
                       "validations_fixed": 0}
    wb = load_workbook(io.BytesIO(client.uploads[-1]))
    dvs = wb["Funnel_Creation"].data_validations.dataValidation
    assert dvs[0].formula1 == "_Lists!$A$2:$A$4"  # only grown lists rewrite it


# ────────── rewrite_lists REBUILD-from-plan (2026-07-17 dropdown-loss fix) ──────────


def make_workbook_lists_no_dv_bytes() -> bytes:
    """Same shape as make_workbook_with_lists_bytes but with NO data validation
    on the Stage column — simulates the state after openpyxl dropped the
    file's x14/extLst dropdowns on load."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Funnel_Creation"
    ws.append(["Idea ID", "Idea Title", "Stage"])
    ws.append([1, "First idea", "a"])
    lists_ws = wb.create_sheet("_Lists")
    lists_ws.cell(row=1, column=1, value="stage")
    for r, v in enumerate(["a", "b", "c"], start=2):
        lists_ws.cell(row=r, column=1, value=v)
    lists_ws.sheet_state = "hidden"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def test_rewrite_lists_rebuilds_dropdown_when_absent():
    """The authoritative fix: even when the data sheet has NO validations left,
    the plan rebuilds the dropdown pointing at the taxonomy's DYNAMIC named
    range (which auto-sizes to the _Lists column)."""
    client = StubClient(make_workbook_lists_no_dv_bytes())
    ops = FileWriteOps(SimpleNamespace(SHAREPOINT_SITE_ID="site"), client)  # type: ignore[arg-type]
    summary = await ops.rewrite_lists(
        "f1",
        {"stage": ["a", "b", "c", "d"]},  # grew 3 → 4 (networking_lunch-style add)
        dropdowns={"Funnel_Creation": {"Stage": "stage"}},
    )
    assert summary["dropdowns_rebuilt"] == 1
    wb = load_workbook(io.BytesIO(client.uploads[-1]))
    dvs = list(wb["Funnel_Creation"].data_validations.dataValidation)
    assert len(dvs) == 1
    assert dvs[0].formula1 == "ddv_stage"               # named range, not tight range
    assert str(dvs[0].sqref) == "C2:C500"               # on the Stage column
    # the dynamic named range is defined over the _Lists column with INDEX/COUNTA
    names = (set(wb.defined_names.keys()) if hasattr(wb.defined_names, "keys")
             else {d.name for d in wb.defined_names.definedName})
    assert "ddv_stage" in names
    defn = (wb.defined_names["ddv_stage"].attr_text if hasattr(wb.defined_names, "keys")
            else next(d.value for d in wb.defined_names.definedName if d.name == "ddv_stage"))
    assert "INDEX(_Lists!$A:$A" in defn and "COUNTA(_Lists!$A:$A)" in defn
    # _Lists column A holds the new value set
    ls = load_workbook(io.BytesIO(client.uploads[-1]))["_Lists"]
    assert [ls.cell(row=r, column=1).value for r in range(2, 6)] == ["a", "b", "c", "d"]


async def test_rewrite_lists_plan_replaces_not_duplicates():
    """A surviving plain DV on the column is replaced, not duplicated; a header
    absent from the sheet is skipped."""
    client = StubClient(make_workbook_with_lists_bytes())
    ops = FileWriteOps(SimpleNamespace(SHAREPOINT_SITE_ID="site"), client)  # type: ignore[arg-type]
    summary = await ops.rewrite_lists(
        "f1",
        {"stage": ["a", "b", "c", "d"]},
        dropdowns={"Funnel_Creation": {"Stage": "stage", "Ghost": "stage"}},
    )
    assert summary["dropdowns_rebuilt"] == 1  # Ghost header skipped
    wb = load_workbook(io.BytesIO(client.uploads[-1]))
    dvs = list(wb["Funnel_Creation"].data_validations.dataValidation)
    assert len(dvs) == 1  # replaced, not duplicated
    assert dvs[0].formula1 == "ddv_stage"


async def test_dropdowns_migrated_detection():
    """False before the named ranges are installed, True after."""
    client = StubClient(make_workbook_with_lists_bytes())
    ops = FileWriteOps(SimpleNamespace(SHAREPOINT_SITE_ID="site"), client)  # type: ignore[arg-type]
    assert await ops.dropdowns_migrated("f1", ["stage"]) is False
    await ops.rewrite_lists(
        "f1", {"stage": ["a", "b", "c"]}, dropdowns={"Funnel_Creation": {"Stage": "stage"}}
    )
    # StubClient serves the last upload on the next download
    assert await ops.dropdowns_migrated("f1", ["stage"]) is True
    assert await ops.dropdowns_migrated("f1", ["stage", "region"]) is False  # region not migrated


# ────────── facade pass-through for the structural ops ──────────


async def test_facade_delegates_structural_ops(monkeypatch):
    captured: dict[str, object] = {}

    class _FileWrites:
        async def rename_header(self, file_id, sheet, old_header, new_header,
                                request_id=None):
            captured["rename"] = (file_id, sheet, old_header, new_header, request_id)
            return "renamed"

        async def create_sheet(self, file_id, sheet_name, headers, dropdowns=None,
                               lists=None, tab_color=None, request_id=None):
            captured["create"] = (file_id, sheet_name, headers, dropdowns,
                                  lists, tab_color, request_id)
            return "created"

        async def rewrite_lists(self, file_id, taxonomies, dropdowns=None,
                                request_id=None):
            captured["rewrite"] = (file_id, taxonomies, dropdowns, request_id)
            return {"updated": ["t"], "dropdowns_rebuilt": 0, "validations_fixed": 0}

    stub = SimpleNamespace(file_writes=_FileWrites())

    async def _get() -> SimpleNamespace:
        return stub

    monkeypatch.setattr(sp_facade, "get_facade", _get)

    assert await se_sp.rename_header("F1", "S", "a", "b", request_id="r1") == "renamed"
    assert captured["rename"] == ("F1", "S", "a", "b", "r1")

    assert await se_sp.create_sheet(
        "F1", "New", ["H"], dropdowns={"H": "t"}, lists={"t": ["v"]},
        tab_color="AABBCC", request_id="r2",
    ) == "created"
    assert captured["create"] == (
        "F1", "New", ["H"], {"H": "t"}, {"t": ["v"]}, "AABBCC", "r2"
    )

    assert await se_sp.rewrite_lists("F1", {"t": ["v"]}, request_id="r3") == {
        "updated": ["t"], "dropdowns_rebuilt": 0, "validations_fixed": 0
    }
    assert captured["rewrite"] == ("F1", {"t": ["v"]}, None, "r3")


# ────────── WriteRouter fallback ──────────


class RejectingAPI:
    def __init__(self):
        self.calls = 0

    async def set_cell(self, file_id, req, request_id=None):
        self.calls += 1
        raise Upstream(501, '{"error":{"code":"FileCorruptTryRepair"}}')


class RecordingFileOps:
    def __init__(self):
        self.calls: list[str] = []

    async def set_cell(self, file_id, req, request_id=None):
        self.calls.append(file_id)
        return "file-mode-result"


async def test_router_falls_back_on_501_and_caches():
    api, file_ops = RejectingAPI(), RecordingFileOps()
    router = WriteRouter(api, file_ops)  # type: ignore[arg-type]
    req = SetCellRequest(sheet="S", row_number=2, column_header="H", value=1)
    assert await router.set_cell("f1", req) == "file-mode-result"
    assert await router.set_cell("f1", req) == "file-mode-result"
    assert api.calls == 1              # second call skipped the workbook API
    assert file_ops.calls == ["f1", "f1"]


async def test_router_propagates_other_upstreams():
    class OtherErr:
        async def set_cell(self, file_id, req, request_id=None):
            raise Upstream(500, "boom")

    router = WriteRouter(OtherErr(), RecordingFileOps())  # type: ignore[arg-type]
    with pytest.raises(Upstream):
        await router.set_cell(
            "f1", SetCellRequest(sheet="S", row_number=2, column_header="H", value=1)
        )


async def test_add_column_empty_fill_existing_header_is_noop():
    """Excel-first flow: registering a column the sheet already carries must
    succeed as a no-op, not 409 (only sequential_int keeps the conflict)."""
    ops, client = make_ops()
    resp = await ops.add_column(
        "f1", AddColumnRequest(sheet="Funnel_Creation", column_name="Idea Title",
                               fill="empty")
    )
    assert resp.ok and resp.rows_filled == 0
    ws = last_sheet(client)
    headers = [c.value for c in ws[1]]
    assert headers.count("Idea Title") == 1  # no duplicate header written


async def test_add_column_sequential_existing_header_still_409():
    ops, client = make_ops()
    with pytest.raises(Upstream):
        await ops.add_column(
            "f1", AddColumnRequest(sheet="Funnel_Creation", column_name="Idea Title")
        )


# ────────── x14/extLst data-validation preservation shim (Part B) ──────────


def _to_x14_dv_bytes(data: bytes, sheet_path: str = "xl/worksheets/sheet1.xml") -> bytes:
    """Move a sheet's plain <dataValidations> into the x14/extLst extension
    form Excel/Graph use for cross-sheet list validations (which openpyxl drops
    on load) — so tests reproduce the real-world file state."""
    import re
    import zipfile

    zin = zipfile.ZipFile(io.BytesIO(data))
    x = zin.read(sheet_path).decode()
    m = re.search(r"<dataValidations.*?</dataValidations>", x, re.S)
    assert m, "expected a plain dataValidations block to convert"
    plain = m.group(0)
    items = ""
    for attrs, f1 in re.findall(
        r'<dataValidation ([^>]*?)>\s*<formula1>(.*?)</formula1>\s*</dataValidation>',
        plain, re.S,
    ):
        sqref = re.search(r'sqref="([^"]+)"', attrs).group(1)
        items += (f'<x14:dataValidation type="list" allowBlank="1">'
                  f'<x14:formula1><xm:f>{f1}</xm:f></x14:formula1>'
                  f'<xm:sqref>{sqref}</xm:sqref></x14:dataValidation>')
    ext = ('<extLst><ext uri="{CCE6A557-97BC-4b89-ADB6-D9C93CAAB3DF}" '
           'xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main">'
           '<x14:dataValidations xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main" '
           f'count="1">{items}</x14:dataValidations></ext></extLst>')
    x_new = x.replace(plain, "").replace("</worksheet>", ext + "</worksheet>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for n in zin.namelist():
            zo.writestr(n, x_new.encode() if n == sheet_path else zin.read(n))
    return out.getvalue()


def _sheet_xml_for(data: bytes, sheet_name: str) -> str:
    from se_engine.sharepoint.writes_file import _sheet_xml_paths
    import zipfile

    zf = zipfile.ZipFile(io.BytesIO(data))
    return zf.read(_sheet_xml_paths(zf)[sheet_name]).decode()


def test_openpyxl_drops_x14_but_capture_reinject_restores_it():
    from se_engine.sharepoint.writes_file import (
        _capture_ext_dvs, _reinject_ext_dvs,
    )

    x14_bytes = _to_x14_dv_bytes(make_workbook_with_lists_bytes())
    # openpyxl silently drops the x14 validation on a plain round-trip
    wb = load_workbook(io.BytesIO(x14_bytes))
    buf = io.BytesIO()
    wb.save(buf)
    assert "x14:dataValidation" not in _sheet_xml_for(buf.getvalue(), "Funnel_Creation")

    # capture from the original + reinject into openpyxl's output restores it
    captured = _capture_ext_dvs(x14_bytes)
    assert "Funnel_Creation" in captured
    restored = _reinject_ext_dvs(buf.getvalue(), captured)
    xml = _sheet_xml_for(restored, "Funnel_Creation")
    assert "x14:dataValidation" in xml and "_Lists!$A$2:$A$4" in xml


async def test_edit_workbook_preserves_x14_dvs_through_structural_edit():
    """A structural edit (here a trivial mutate) must NOT wipe the file's
    x14/extLst dropdowns — the regression behind the 2026-07-17 incident."""
    client = StubClient(_to_x14_dv_bytes(make_workbook_with_lists_bytes()))
    ops = FileWriteOps(SimpleNamespace(SHAREPOINT_SITE_ID="site"), client)  # type: ignore[arg-type]

    def mutate(wb):
        wb["Funnel_Creation"].cell(row=1, column=1, value="Idea ID")  # no-op-ish
        return "ok"

    await ops.edit_workbook("f1", mutate)
    xml = _sheet_xml_for(client.uploads[-1], "Funnel_Creation")
    assert "x14:dataValidation" in xml  # dropdown preserved


async def test_rewrite_lists_opts_out_of_preservation_no_duplicate():
    """rewrite_lists rebuilds fresh plain DVs, so it must NOT also reinject the
    stale x14 ones (that would double the dropdown)."""
    client = StubClient(_to_x14_dv_bytes(make_workbook_with_lists_bytes()))
    ops = FileWriteOps(SimpleNamespace(SHAREPOINT_SITE_ID="site"), client)  # type: ignore[arg-type]
    await ops.rewrite_lists(
        "f1", {"stage": ["a", "b", "c", "d"]},
        dropdowns={"Funnel_Creation": {"Stage": "stage"}},
    )
    xml = _sheet_xml_for(client.uploads[-1], "Funnel_Creation")
    assert "x14:dataValidation" not in xml           # no stale x14 reinjected
    assert xml.count("<dataValidation ") == 1        # exactly one fresh plain DV
    wb = load_workbook(io.BytesIO(client.uploads[-1]))
    assert wb["Funnel_Creation"].data_validations.dataValidation[0].formula1 == "ddv_stage"
