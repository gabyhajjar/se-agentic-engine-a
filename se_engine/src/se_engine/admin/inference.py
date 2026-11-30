"""Schema inference for the Register-table wizard.

Reads up to SAMPLE_ROWS data rows of a worksheet and decides a sql_type
for each column, plus picks a plausible primary-key column.

Inference rules (per column, evaluated against the non-empty sample):
  - BIGINT   if every value parses as int and fits in int64
  - NUMERIC  if every value parses as float/Decimal
  - BOOLEAN  if every value matches {true,false,yes,no,0,1,t,f} case-insensitive
  - DATE     if every value parses as date (no time component)
  - TIMESTAMPTZ if every value parses as datetime (with or without tz)
  - TEXT     fallback

PK detection: first column whose sample values are all non-null AND all
distinct (after str-normalization). 100 rows is enough signal to suggest
a default; the admin can override.

This module purposefully does NOT touch the DB or the network. Callers
hand it bytes; it returns a typed result.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from openpyxl import load_workbook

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

SAMPLE_ROWS = 100
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1
_BOOLISH_TRUE = {"true", "t", "yes", "y", "1"}
_BOOLISH_FALSE = {"false", "f", "no", "n", "0"}


@dataclass
class InferredColumn:
    name: str
    source_header: str
    sql_type: str
    nullable: bool
    sample_values: list[str]  # first up to 5 stringified, for the UI


@dataclass
class InferenceResult:
    sheet_name: str
    sheet_names: list[str]
    columns: list[InferredColumn]
    detected_pk: str | None
    row_count: int  # number of data rows examined (<= SAMPLE_ROWS)


class InferenceError(Exception):
    """Workbook can't be parsed or has no usable sheet/header."""


def infer_workbook(content: bytes, sheet_name: str | None) -> InferenceResult:
    content = _normalize_xlsx(content)
    try:
        wb = load_workbook(
            io.BytesIO(content), read_only=True, data_only=True
        )
    except Exception as e:
        raise InferenceError(f"cannot parse workbook: {e}") from e

    sheet_names = list(wb.sheetnames)
    if not sheet_names:
        raise InferenceError(
            "openpyxl returned no sheets after parsing — the file may be "
            "in an unsupported variant of xlsx (.xlsb, password-protected, "
            "or empty)"
        )
    target = sheet_name if sheet_name in sheet_names else sheet_names[0]
    ws = wb[target]

    rows_iter = ws.iter_rows(values_only=True)
    try:
        header_row = next(rows_iter)
    except StopIteration as e:
        raise InferenceError(f"sheet {target!r} is empty") from e

    # Trim trailing all-empty columns from the header.
    headers: list[str] = []
    last_real = -1
    for i, h in enumerate(header_row):
        if h is not None and str(h).strip() != "":
            last_real = i
        headers.append("" if h is None else str(h).strip())
    headers = headers[: last_real + 1]
    if not headers:
        raise InferenceError(f"sheet {target!r} has no header row")

    # Read up to SAMPLE_ROWS data rows.
    sample: list[list[Any]] = []
    for row in rows_iter:
        if len(sample) >= SAMPLE_ROWS:
            break
        if row is None:
            continue
        if all(c is None or (isinstance(c, str) and c.strip() == "") for c in row):
            continue
        # Right-pad / truncate to header width.
        padded = list(row[: len(headers)]) + [None] * max(
            0, len(headers) - len(row)
        )
        sample.append(padded)

    cols: list[InferredColumn] = []
    for i, h in enumerate(headers):
        values = [r[i] for r in sample]
        sql_type = _infer_type(values)
        nullable = any(
            v is None or (isinstance(v, str) and v.strip() == "") for v in values
        )
        previews = [
            _stringify_preview(v) for v in values if v is not None and v != ""
        ][:5]
        cols.append(
            InferredColumn(
                name=_slug(h) or f"col_{i + 1}",
                source_header=h,
                sql_type=sql_type,
                nullable=nullable,
                sample_values=previews,
            )
        )

    # Deduplicate column names (slug collisions get `_2`, `_3`, ...).
    seen: dict[str, int] = {}
    for c in cols:
        n = c.name
        if n in seen:
            seen[n] += 1
            c.name = f"{n}_{seen[n]}"
        else:
            seen[n] = 1

    detected_pk = _detect_pk(cols, sample)
    return InferenceResult(
        sheet_name=target,
        sheet_names=sheet_names,
        columns=cols,
        detected_pk=detected_pk,
        row_count=len(sample),
    )


def _infer_type(values: list[Any]) -> str:
    """Walk candidates from most-specific to TEXT. A column with zero
    non-empty samples defaults to TEXT — admin can change it."""
    non_empty = [
        v for v in values if not (v is None or (isinstance(v, str) and v.strip() == ""))
    ]
    if not non_empty:
        return "TEXT"

    if all(_is_bigint(v) for v in non_empty):
        return "BIGINT"
    if all(_is_numeric(v) for v in non_empty):
        return "NUMERIC"
    if all(_is_boolean(v) for v in non_empty):
        return "BOOLEAN"
    if all(_is_date(v) for v in non_empty):
        return "DATE"
    if all(_is_datetime(v) for v in non_empty):
        return "TIMESTAMPTZ"
    return "TEXT"


def _is_bigint(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return INT64_MIN <= v <= INT64_MAX
    if isinstance(v, float):
        if v.is_integer():
            return INT64_MIN <= int(v) <= INT64_MAX
        return False
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return False
        try:
            n = int(s)
            return INT64_MIN <= n <= INT64_MAX
        except ValueError:
            return False
    return False


def _is_numeric(v: Any) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return True
    if isinstance(v, Decimal):
        return True
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return False
        try:
            Decimal(s)
            return True
        except InvalidOperation:
            return False
    return False


def _is_boolean(v: Any) -> bool:
    if isinstance(v, bool):
        return True
    if isinstance(v, str):
        s = v.strip().lower()
        return s in _BOOLISH_TRUE or s in _BOOLISH_FALSE
    return False


def _is_date(v: Any) -> bool:
    if isinstance(v, datetime):
        return v.hour == 0 and v.minute == 0 and v.second == 0
    if isinstance(v, date):
        return True
    if isinstance(v, str):
        s = v.strip()
        if len(s) != 10:
            return False
        try:
            date.fromisoformat(s)
            return True
        except ValueError:
            return False
    return False


def _is_datetime(v: Any) -> bool:
    if isinstance(v, datetime):
        return True
    if isinstance(v, str):
        s = v.strip().replace("Z", "+00:00")
        try:
            datetime.fromisoformat(s)
            return True
        except ValueError:
            return False
    return False


def _detect_pk(
    cols: list[InferredColumn], sample: list[list[Any]]
) -> str | None:
    """Pick the first column where every sample value is non-empty AND distinct."""
    if not sample:
        return None
    for i, col in enumerate(cols):
        seen: set[str] = set()
        ok = True
        for row in sample:
            v = row[i] if i < len(row) else None
            if v is None or (isinstance(v, str) and v.strip() == ""):
                ok = False
                break
            key = str(v)
            if key in seen:
                ok = False
                break
            seen.add(key)
        if ok:
            return col.name
    return None


def _stringify_preview(v: Any) -> str:
    s = str(v)
    return s if len(s) <= 40 else s[:37] + "..."


def _normalize_xlsx(content: bytes) -> bytes:
    """If the workbook is OOXML Strict, rewrite namespaces in-place so
    openpyxl can read it. Returns content unchanged otherwise.

    Strict OOXML is what Mac Excel writes when 'Strict Open XML Spreadsheet'
    is selected; openpyxl can't read it natively. The transform copies the
    zip entry by entry and replaces the four spreadsheetml namespaces, plus
    strips the conformance="strict" attribute on the root <workbook> element.
    """
    if not content[:4] == b"PK\x03\x04":
        return content  # not a zip; let openpyxl raise its own error.
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as src:
            names = src.namelist()
            # Peek at workbook.xml to decide if we need to rewrite.
            if "xl/workbook.xml" not in names:
                return content
            wb_xml = src.read("xl/workbook.xml")
            if b"purl.oclc.org/ooxml/spreadsheetml/main" not in wb_xml:
                return content  # already transitional; nothing to do.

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


def _slug(s: str) -> str:
    out: list[str] = []
    prev_us = False
    for ch in s.lower():
        if ch.isalnum():
            out.append(ch)
            prev_us = False
        elif not prev_us:
            out.append("_")
            prev_us = True
    return "".join(out).strip("_")[:48]
