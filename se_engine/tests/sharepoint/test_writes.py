"""Tests for write operations (moved from sharepoint-gateway)."""

from __future__ import annotations

import json
import re

import httpx
import pytest
import respx

from se_engine.sharepoint.errors import InputError, NotFound
from se_engine.sharepoint.schemas import (
    AddColumnRequest,
    AppendRowRequest,
    DeleteRowRequest,
    UpdateRowRequest,
)
from se_engine.sharepoint.writes import WriteOps


def _no_tables(mock: respx.MockRouter, file_id: str, sheet: str = "Sheet1") -> None:
    mock.get(
        re.compile(
            rf"https://graph\.test/v1\.0/sites/site-1/drive/items/{file_id}"
            rf"/workbook/worksheets\('{sheet}'\)/tables"
        )
    ).mock(return_value=httpx.Response(200, json={"value": []}))


def _used_range(
    mock: respx.MockRouter,
    file_id: str,
    values: list[list[object]],
    row_index: int = 0,
    column_index: int = 0,
    sheet: str = "Sheet1",
) -> None:
    mock.get(
        re.compile(
            rf"https://graph\.test/v1\.0/sites/site-1/drive/items/{file_id}"
            rf"/workbook/worksheets\('{sheet}'\)/usedRange"
        )
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "values": values,
                "rowIndex": row_index,
                "columnIndex": column_index,
            },
        )
    )


def _token(mock: respx.MockRouter) -> None:
    mock.post(re.compile(r"https://login\.test/.*")).mock(
        return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
    )


def _tables(mock: respx.MockRouter, file_id: str, table: str = "tbl") -> None:
    mock.get(
        re.compile(
            rf"https://graph\.test/v1\.0/sites/site-1/drive/items/{file_id}/workbook/worksheets\('Sheet1'\)/tables"
        )
    ).mock(return_value=httpx.Response(200, json={"value": [{"name": table}]}))


def _columns(
    mock: respx.MockRouter, file_id: str, table: str, headers: list[str]
) -> None:
    mock.get(
        re.compile(
            rf"https://graph\.test/v1\.0/sites/site-1/drive/items/{file_id}/workbook/tables/{table}/columns"
        )
    ).mock(return_value=httpx.Response(200, json={"value": [{"name": h} for h in headers]}))


@pytest.mark.asyncio
async def test_append_row_maps_headers_in_order(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _tables(mock, "F1")
        _columns(mock, "F1", "tbl", ["ProjectID", "Name", "StartDate"])
        add = mock.post(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook/tables/tbl/rows/add"
            )
        ).mock(return_value=httpx.Response(
            200, json={"index": 47}, headers={"ETag": "\"e,2\""}
        ))

        resp = await writes.append_row(
            "F1",
            AppendRowRequest(
                sheet="Sheet1",
                row={"Name": "Atlas", "ProjectID": "P-42"},  # deliberately out of order
            ),
        )
    assert resp.row_number == 47
    assert resp.etag == "\"e,2\""

    sent = json.loads(add.calls.last.request.content)
    assert sent == {"values": [["P-42", "Atlas", ""]]}  # header order, missing → ""


@pytest.mark.asyncio
async def test_append_falls_back_to_range_when_no_table(writes: WriteOps) -> None:
    # A tableless sheet: header row + two data rows in the used range.
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _no_tables(mock, "F1")
        _used_range(
            mock,
            "F1",
            values=[
                ["ProjectID", "Name", "StartDate"],
                ["P-1", "Alpha", "2026-01-01"],
                ["P-7", "Bravo", "2026-02-01"],
            ],
        )
        patch = mock.patch(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook"
                r"/worksheets\('Sheet1'\)/range\(address='A4:C4'\)"
            )
        ).mock(return_value=httpx.Response(200, json={}, headers={"ETag": "\"r,1\""}))

        resp = await writes.append_row(
            "F1",
            AppendRowRequest(
                sheet="Sheet1",
                row={"Name": "Atlas", "ProjectID": "P-42"},  # out of order
            ),
        )
    assert resp.ok
    assert resp.etag == "\"r,1\""
    sent = json.loads(patch.calls.last.request.content)
    # header order preserved, missing StartDate → "", written to the first empty row (A4:C4).
    assert sent == {"values": [["P-42", "Atlas", ""]]}


@pytest.mark.asyncio
async def test_range_append_respects_used_range_offset(writes: WriteOps) -> None:
    # Header not at A1: used range starts at B2 (row_index=1, column_index=1).
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _no_tables(mock, "F1")
        _used_range(
            mock,
            "F1",
            values=[["ID", "Name"], ["1", "Alpha"]],
            row_index=1,
            column_index=1,
        )
        patch = mock.patch(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook"
                r"/worksheets\('Sheet1'\)/range\(address='B4:C4'\)"
            )
        ).mock(return_value=httpx.Response(200, json={}, headers={"ETag": "\"r,2\""}))

        resp = await writes.append_row(
            "F1", AppendRowRequest(row={"ID": "2", "Name": "Beta"})
        )
    assert resp.ok
    sent = json.loads(patch.calls.last.request.content)
    assert sent == {"values": [["2", "Beta"]]}


@pytest.mark.asyncio
async def test_range_update_patches_matching_row(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _no_tables(mock, "F1")
        _used_range(
            mock,
            "F1",
            values=[
                ["ProjectID", "Name", "Status"],
                ["P-1", "Alpha", "active"],
                ["P-42", "Atlas", "draft"],
            ],
        )
        patch = mock.patch(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook"
                r"/worksheets\('Sheet1'\)/range\(address='A3:C3'\)"
            )
        ).mock(return_value=httpx.Response(200, json={}, headers={"ETag": "\"r,3\""}))

        resp = await writes.update_row(
            "F1",
            UpdateRowRequest(
                pk_column="ProjectID", pk_value="P-42", changes={"Status": "active"}
            ),
        )
    assert resp.ok
    sent = json.loads(patch.calls.last.request.content)
    assert sent == {"values": [["P-42", "Atlas", "active"]]}


@pytest.mark.asyncio
async def test_range_update_not_found(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _no_tables(mock, "F1")
        _used_range(
            mock, "F1", values=[["ProjectID", "Name"], ["P-1", "Alpha"]]
        )
        with pytest.raises(NotFound):
            await writes.update_row(
                "F1",
                UpdateRowRequest(
                    pk_column="ProjectID", pk_value="P-missing", changes={"Name": "Z"}
                ),
            )


@pytest.mark.asyncio
async def test_range_delete_shifts_row_up(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _no_tables(mock, "F1")
        _used_range(
            mock,
            "F1",
            values=[["ProjectID", "Name"], ["P-1", "X"], ["P-2", "Y"]],
        )
        delete = mock.post(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook"
                r"/worksheets\('Sheet1'\)/range\(address='A3:B3'\)/delete"
            )
        ).mock(return_value=httpx.Response(200, json={}, headers={"ETag": "\"r,4\""}))

        resp = await writes.delete_row(
            "F1", DeleteRowRequest(pk_column="ProjectID", pk_value="P-2")
        )
    assert resp.ok
    assert json.loads(delete.calls.last.request.content) == {"shift": "Up"}


@pytest.mark.asyncio
async def test_range_add_column_backfills(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _no_tables(mock, "F1")
        _used_range(
            mock,
            "F1",
            values=[["Name", "Status"], ["Alpha", "active"], ["Bravo", "draft"]],
        )
        # New column lands at C (index 2); header at C1, backfill C2:C3.
        patch = mock.patch(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook"
                r"/worksheets\('Sheet1'\)/range\(address='C1:C3'\)"
            )
        ).mock(return_value=httpx.Response(200, json={}, headers={"ETag": "\"r,5\""}))

        resp = await writes.add_column(
            "F1", AddColumnRequest(column_name="RowID", fill="sequential_int")
        )
    assert resp.ok
    assert resp.column_name == "RowID"
    assert resp.rows_filled == 2
    sent = json.loads(patch.calls.last.request.content)
    assert sent == {"values": [["RowID"], [1], [2]]}


@pytest.mark.asyncio
async def test_range_add_column_rejects_duplicate(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _no_tables(mock, "F1")
        _used_range(mock, "F1", values=[["Name", "Status"], ["Alpha", "active"]])
        with pytest.raises(InputError):
            await writes.add_column(
                "F1", AddColumnRequest(column_name="Name", fill="sequential_int")
            )


@pytest.mark.asyncio
async def test_update_finds_row_and_patches(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _tables(mock, "F1")
        _columns(mock, "F1", "tbl", ["ProjectID", "Name", "Status"])
        mock.get(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook/tables/tbl/rows$"
            )
        ).mock(return_value=httpx.Response(200, json={"value": [
            {"values": [["P-1", "Alpha", "active"]]},
            {"values": [["P-42", "Atlas", "draft"]]},
            {"values": [["P-7", "Bravo", "active"]]},
        ]}))
        # current values of itemAt(index=1)
        mock.get(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook/tables/tbl/rows/itemAt\(index=1\)$"
            )
        ).mock(return_value=httpx.Response(200, json={
            "values": [["P-42", "Atlas", "draft"]]
        }))
        patch = mock.patch(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook/tables/tbl/rows/itemAt\(index=1\)"
            )
        ).mock(return_value=httpx.Response(200, json={}, headers={"ETag": "\"e,3\""}))

        resp = await writes.update_row(
            "F1",
            UpdateRowRequest(
                pk_column="ProjectID", pk_value="P-42", changes={"Status": "active"}
            ),
        )
    assert resp.ok
    assert resp.etag == "\"e,3\""
    sent = json.loads(patch.calls.last.request.content)
    assert sent == {"values": [["P-42", "Atlas", "active"]]}


@pytest.mark.asyncio
async def test_update_row_not_found(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _tables(mock, "F1")
        _columns(mock, "F1", "tbl", ["ProjectID", "Name"])
        mock.get(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook/tables/tbl/rows$"
            )
        ).mock(return_value=httpx.Response(200, json={"value": [
            {"values": [["P-1", "X"]]},
        ]}))

        with pytest.raises(NotFound):
            await writes.update_row(
                "F1",
                UpdateRowRequest(
                    pk_column="ProjectID", pk_value="P-missing", changes={"Name": "Y"}
                ),
            )


@pytest.mark.asyncio
async def test_update_rejects_unknown_columns(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _tables(mock, "F1")
        _columns(mock, "F1", "tbl", ["ProjectID", "Name"])
        with pytest.raises(InputError):
            await writes.update_row(
                "F1",
                UpdateRowRequest(
                    pk_column="ProjectID", pk_value="P-1",
                    changes={"NoSuchCol": "x"},
                ),
            )


@pytest.mark.asyncio
async def test_delete_row(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token(mock)
        _tables(mock, "F1")
        _columns(mock, "F1", "tbl", ["ProjectID", "Name"])
        mock.get(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook/tables/tbl/rows$"
            )
        ).mock(return_value=httpx.Response(200, json={"value": [
            {"values": [["P-1", "X"]]},
            {"values": [["P-2", "Y"]]},
        ]}))
        delete = mock.delete(
            re.compile(
                r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook/tables/tbl/rows/itemAt\(index=1\)"
            )
        ).mock(return_value=httpx.Response(204, headers={"ETag": "\"e,4\""}))

        resp = await writes.delete_row(
            "F1",
            DeleteRowRequest(pk_column="ProjectID", pk_value="P-2"),
        )
    assert resp.ok
    assert delete.called


# ────────── lock-safe _Lists refresh via the workbook API ──────────

_WB = r"https://graph\.test/v1\.0/sites/site-1/drive/items/F1/workbook"


@pytest.mark.asyncio
async def test_update_lists_values_writes_and_clears(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=False) as mock:
        _token(mock)
        mock.get(re.compile(_WB + r"/worksheets\('_Lists'\)/range\(address='A1:CV1'\)")).mock(
            return_value=httpx.Response(200, json={"values": [["activity_intent", "activity_type"]]})
        )
        mock.post(re.compile(_WB + r"/createSession")).mock(
            return_value=httpx.Response(201, json={"id": "sess-1"})
        )
        patch = mock.patch(re.compile(_WB + r"/worksheets\('_Lists'\)/range\(address='A2:A4'\)")).mock(
            return_value=httpx.Response(200, json={})
        )
        clear = mock.post(re.compile(_WB + r"/worksheets\('_Lists'\)/range\(address='A5:A\d+'\)/clear")).mock(
            return_value=httpx.Response(200, json={})
        )
        mock.post(re.compile(_WB + r"/closeSession")).mock(return_value=httpx.Response(204))

        res = await writes.update_lists_values("F1", {"activity_intent": ["a", "b", "c"]})

    assert res["updated"] == ["activity_intent"]
    assert res["missing"] == []
    assert res["mode"] == "workbook_api"
    # values written as a column vector into the taxonomy's _Lists column
    assert json.loads(patch.calls.last.request.content) == {"values": [["a"], ["b"], ["c"]]}
    # the tail below the values is cleared
    assert json.loads(clear.calls.last.request.content) == {"applyTo": "Contents"}
    # the write used the co-authoring session (lock-safe)
    assert patch.calls.last.request.headers.get("workbook-session-id") == "sess-1"


@pytest.mark.asyncio
async def test_update_lists_values_reports_missing_column(writes: WriteOps) -> None:
    with respx.mock(assert_all_called=False) as mock:
        _token(mock)
        mock.get(re.compile(_WB + r"/worksheets\('_Lists'\)/range\(address='A1:CV1'\)")).mock(
            return_value=httpx.Response(200, json={"values": [["activity_intent"]]})
        )
        mock.post(re.compile(_WB + r"/createSession")).mock(
            return_value=httpx.Response(201, json={"id": "s"})
        )
        mock.patch(re.compile(_WB + r"/worksheets\('_Lists'\)/range\(address='A2:A3'\)")).mock(
            return_value=httpx.Response(200, json={})
        )
        mock.post(re.compile(_WB + r"/worksheets\('_Lists'\)/range\(address='A4:A\d+'\)/clear")).mock(
            return_value=httpx.Response(200, json={})
        )
        mock.post(re.compile(_WB + r"/closeSession")).mock(return_value=httpx.Response(204))

        res = await writes.update_lists_values(
            "F1", {"activity_intent": ["x", "y"], "unknown_tax": ["z"]}
        )
    # the taxonomy with a _Lists column is updated; the one without is reported
    # missing (caller falls back to a file-mode rebuild)
    assert res["updated"] == ["activity_intent"]
    assert res["missing"] == ["unknown_tax"]
