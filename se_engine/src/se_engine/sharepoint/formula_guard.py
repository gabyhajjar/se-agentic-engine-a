"""Keep chat text from becoming a formula in the shared workbook.

A value such as ``=HYPERLINK("https://evil.example", "click")`` typed in chat
would otherwise be stored as a live formula and run for everyone who opens the
file (formula / CSV injection). Text is stored as text instead:

- workbook API (``values`` are parsed as if typed): a leading apostrophe, the
  Excel marker for "this is text"; Excel hides it and reads back the plain text;
- file mode (openpyxl): openpyxl turns a string starting with "=" into a
  formula, so the cell is forced to the text type.

Plain numbers ("-5", "+3.2") are left alone, so numeric columns keep numbers.
"""

from __future__ import annotations

import re
from typing import Any

from openpyxl.worksheet.worksheet import Worksheet

_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")
_NUMBER = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?")


def is_risky(value: Any) -> bool:
    return (
        isinstance(value, str)
        and value[:1] in _TRIGGERS
        and not _NUMBER.fullmatch(value.strip())
    )


def for_workbook_api(value: Any) -> Any:
    return "'" + value if is_risky(value) else value


def row_still_waiting(row: list[Any], idx: int) -> bool:
    """The row still has data and its cell ``idx`` is still empty: the row a
    key is about to be written into is still a row waiting for its key. (Kept
    here with the other cell rules; used by both write paths.)"""
    def empty(v: Any) -> bool:
        return v is None or (isinstance(v, str) and not v.strip())

    target = row[idx] if 0 <= idx < len(row) else None
    return empty(target) and any(not empty(v) for v in row)


def set_cell(ws: Worksheet, row: int, column: int, value: Any) -> None:
    cell = ws.cell(row=row, column=column, value=value)
    if isinstance(value, str) and cell.data_type == "f":
        cell.data_type = "s"
