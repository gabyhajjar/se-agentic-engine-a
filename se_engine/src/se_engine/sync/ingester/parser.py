"""openpyxl → list of ParsedRow. Header validation up front."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from typing import Any

import structlog
from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from .errors import SchemaMismatch
from .schemas import ColumnSpec, ParsedRow

log = structlog.get_logger(__name__)


# OOXML Strict → Transitional namespace rewrites. Files saved by Mac Excel
# with conformance="strict" use the ISO 29500 purl.oclc.org namespaces;
# openpyxl only understands the transitional schemas.openxmlformats.org
# variants and silently drops the sheets list otherwise.
_STRICT_TO_TRANSITIONAL: tuple[tuple[bytes, bytes], ...] = (
    (
        b"http://purl.oclc.org/ooxml/spreadsheetml/main",
        b"http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    ),
    (
        b"http://purl.oclc.org/ooxml/officeDocument/relationships",
        b"http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    ),
    (
        b"http://purl.oclc.org/ooxml/officeDocument/sharedTypes",
        b"http://schemas.openxmlformats.org/officeDocument/2006/sharedTypes",
    ),
    (
        b"http://purl.oclc.org/ooxml/drawingml/main",
        b"http://schemas.openxmlformats.org/drawingml/2006/main",
    ),
)


def _normalize_xlsx(content: bytes) -> bytes:
    """If the workbook is OOXML Strict, rewrite namespaces to transitional
    so openpyxl can read it. Returns content unchanged otherwise."""
    if content[:4] != b"PK\x03\x04":
        return content
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as src:
            names = src.namelist()
            if "xl/workbook.xml" not in names:
                return content
            wb_xml = src.read("xl/workbook.xml")
            if b"purl.oclc.org/ooxml/spreadsheetml/main" not in wb_xml:
                return content

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
                for name in names:
                    data = src.read(name)
                    if name.endswith((".xml", ".rels")):
                        for old, new in _STRICT_TO_TRANSITIONAL:
                            data = data.replace(old, new)
                        data = data.replace(b' conformance="strict"', b"")
                    dst.writestr(name, data)
            return buf.getvalue()
    except zipfile.BadZipFile:
        return content


def load_sheet(workbook_bytes: bytes, sheet_name: str) -> Worksheet:
    wb = load_workbook(
        io.BytesIO(_normalize_xlsx(workbook_bytes)),
        data_only=True,
        read_only=True,
    )
    if sheet_name not in wb.sheetnames:
        raise SchemaMismatch(
            f"sheet {sheet_name!r} not found in workbook; available: {wb.sheetnames}"
        )
    return wb[sheet_name]


def parse_rows(
    sheet: Worksheet, columns: list[ColumnSpec]
) -> Iterator[ParsedRow]:
    """Yield one ParsedRow per non-empty data row.

    Maps Excel header cells to registered column names via ``source_header``.
    Raises ``SchemaMismatch`` if any required header is missing.
    """
    rows_iter = sheet.iter_rows(values_only=True)
    try:
        header_row = next(rows_iter)
    except StopIteration as e:
        raise SchemaMismatch("worksheet is empty") from e

    headers = [str(h).strip() if h is not None else "" for h in header_row]
    header_to_idx: dict[str, int] = {}
    for i, h in enumerate(headers):
        if h:
            header_to_idx[h] = i

    by_col: dict[str, int] = {}
    missing: list[str] = []
    for col in columns:
        idx = header_to_idx.get(col.source_header)
        if idx is None:
            missing.append(col.source_header)
        else:
            by_col[col.name] = idx
    if missing:
        raise SchemaMismatch(
            f"missing source headers in workbook: {missing} (found: {list(header_to_idx)})"
        )

    for row_number, row in enumerate(rows_iter, start=2):
        if _all_empty(row):
            continue
        raw: dict[str, Any] = {}
        for col_name, idx in by_col.items():
            raw[col_name] = row[idx] if idx < len(row) else None
        yield ParsedRow(source_row=row_number, raw_values=raw)


def _all_empty(row: tuple) -> bool:
    return all(v is None or (isinstance(v, str) and not v.strip()) for v in row)
