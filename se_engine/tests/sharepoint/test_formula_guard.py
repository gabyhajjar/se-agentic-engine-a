"""Text written from chat must never become a formula in the shared workbook."""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook, load_workbook

from se_engine.sharepoint.formula_guard import for_workbook_api, is_risky, set_cell
from se_engine.sharepoint.writes import WriteOps

ATTACK = '=HYPERLINK("https://evil.example","click")'


@pytest.mark.parametrize("value", [ATTACK, "+1+cmd", "-2+3", "@SUM(A1)", "\t=1", "- follow up"])
def test_risky_text_is_flagged(value: str) -> None:
    assert is_risky(value)
    assert for_workbook_api(value) == "'" + value


@pytest.mark.parametrize("value", ["-5", "+3.2", "1e5", "hello", "", "a=b", 7, None])
def test_plain_values_pass_through(value: object) -> None:
    assert not is_risky(value)
    assert for_workbook_api(value) == value


def test_workbook_api_writes_text_with_the_text_marker() -> None:
    assert WriteOps._coerce(ATTACK) == "'" + ATTACK
    assert WriteOps._coerce(-5) == -5 and WriteOps._coerce("-5") == "-5"


def test_file_mode_stores_the_attack_as_text_after_a_save() -> None:
    wb = Workbook()
    ws = wb.active
    set_cell(ws, 1, 1, ATTACK)
    set_cell(ws, 1, 2, "-5")
    buf = io.BytesIO()
    wb.save(buf)
    cell = load_workbook(io.BytesIO(buf.getvalue())).active["A1"]
    assert cell.data_type == "s" and cell.value == ATTACK


async def test_updating_one_cell_does_not_revive_formula_text_elsewhere_in_the_row() -> None:
    from types import SimpleNamespace

    from se_engine.sharepoint.schemas import UpdateRowRequest
    from se_engine.sharepoint.writes import _SheetKind

    ops = WriteOps(SimpleNamespace(SHAREPOINT_SITE_ID="site"), None)
    sent: list[list[object]] = []

    async def classify(*_a):
        return _SheetKind(mode="table", table_name="T", headers=["ID", "Note", "Stage"])

    async def find_row_index(*_a):
        return 0

    class Client:
        async def request(self, method, _path, op=None, json=None, request_id=None):
            if method == "GET":  # the row as it is: a note someone typed as text
                return SimpleNamespace(json=lambda: {"values": [[7, ATTACK, "open"]]})
            sent.append(json["values"][0])
            return SimpleNamespace(headers={})

    ops._classify = classify  # type: ignore[method-assign]
    ops._find_row_index = find_row_index  # type: ignore[method-assign]
    ops._invalidate = lambda *_a: None  # type: ignore[method-assign]
    ops.client = Client()
    await ops.update_row("F", UpdateRowRequest(sheet="Sheet1", pk_column="ID", pk_value=7, changes={"Stage": "won"}))
    assert sent == [[7, "'" + ATTACK, "won"]]
