"""File-level workbook writes — the fallback when the Graph workbook API
refuses a file (C4).

Graph's workbook REST API returns ``501 FileCorruptTryRepair`` for xlsx files
serialized by openpyxl (verified empirically 2026-07-03: Excel-authored files
pass, openpyxl files fail regardless of content or zip packaging). Since our
generated pilot workbooks are openpyxl output, every fine-grained sheet write
would fail against them.

This module implements the same write operations at the FILE level instead:

    download bytes → mutate with openpyxl in-process → ETag-conditional upload

The upload sends ``If-Match: <etag from the download>`` so a concurrent editor
(human in Excel, another writer) causes a ``412`` and the whole
read-modify-write retries from a fresh download — optimistic locking, no lost
updates. Works for ANY xlsx the ingester can parse, openpyxl- or
Excel-authored, forever.

Wired via :class:`~se_engine.sharepoint.writes_router.WriteRouter`: the
workbook API is tried first (cheaper, no whole-file churn) and a
FileCorruptTryRepair rejection flips the file into file-mode permanently
(cached for the process lifetime).
"""

from __future__ import annotations

import asyncio
import io
import re
from typing import Callable

import zipfile

import structlog
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from .client import GraphClient
from .config import Settings
from .errors import InputError, NotFound, Upstream
from .schemas import (
    AddColumnRequest,
    AddColumnResponse,
    AppendRowRequest,
    AppendRowResponse,
    DeleteRowRequest,
    SetCellRequest,
    UpdateRowRequest,
    WriteRowResponse,
)

from .formula_guard import row_still_waiting, set_cell as set_text_safe

log = structlog.get_logger(__name__)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_CONFLICT_RETRIES = 3
LOCK_RETRY_BACKOFF_SECONDS = 2.0  # base backoff between 423-locked retries

# _Lists mechanics mirror pilots/generate_workbooks.py: one taxonomy per column
# on a hidden "_Lists" sheet, dropdown DataValidations on data sheets reference
# absolute single-column ranges like ``_Lists!$C$2:$C$8``.
LISTS_SHEET = "_Lists"
DV_ROWS = 500  # data rows covered by each dropdown validation (rows 2..500)
LISTS_TAIL_ROWS = 500  # rows to clear below a taxonomy's values in _Lists
_LISTS_RANGE_RE = re.compile(r"^_Lists!\$([A-Z]+)\$2:\$\1\$(\d+)$")


def _lists_range_ref(letter: str, n_values: int) -> str:
    return f"_Lists!${letter}$2:${letter}${n_values + 1}"


def _ddv_name(taxonomy: str) -> str:
    """Workbook-scoped defined name backing a taxonomy's dropdown."""
    return f"ddv_{taxonomy}"


def _ddv_definition(letter: str) -> str:
    """A DYNAMIC named range over a ``_Lists`` column: it auto-sizes to the
    non-blank cells (header excluded), so a dropdown pointed at the NAME reflects
    add/disable purely from cell-value changes — no data-validation edit needed.
    INDEX/COUNTA (non-volatile) rather than OFFSET. Because it is a name, not a
    cross-sheet range, Excel keeps the validation in the PLAIN form (never x14),
    which openpyxl can round-trip — sidestepping the x14-drop hazard too."""
    return (
        f"_Lists!${letter}$2:INDEX(_Lists!${letter}:${letter},"
        f"COUNTA(_Lists!${letter}:${letter}))"
    )


def _set_defined_name(wb: Workbook, name: str, definition: str) -> None:
    from openpyxl.workbook.defined_name import DefinedName

    try:
        if name in wb.defined_names:
            del wb.defined_names[name]
    except (KeyError, TypeError):
        pass
    dn = DefinedName(name=name, attr_text=definition)
    try:
        wb.defined_names.add(dn)
    except AttributeError:  # older openpyxl mapping API
        wb.defined_names[name] = dn


def _headers(ws: Worksheet) -> list[str]:
    return [str(c.value).strip() if c.value is not None else "" for c in ws[1]]


def _col_index(ws: Worksheet, header: str) -> int:
    """1-based column index for a header; raises NotFound if absent."""
    headers = _headers(ws)
    if header in headers:
        return headers.index(header) + 1
    raise NotFound(f"column header {header!r} not found (headers: {headers})")


def _clear_column_dv(ws: Worksheet, col_idx: int) -> None:
    """Drop every data validation that applies to column ``col_idx`` so a fresh
    one can be added without duplicating (openpyxl keys DVs by object, not by
    range, so re-adding would leave a stale duplicate)."""
    kept = [
        dv
        for dv in ws.data_validations.dataValidation
        if not any(
            rng.min_col <= col_idx <= rng.max_col for rng in dv.sqref.ranges
        )
    ]
    ws.data_validations.dataValidation = kept


# ---------- extension (x14) data-validation preservation ----------
#
# Excel and the Graph workbook API store list validations that reference another
# worksheet (our ``_Lists`` dropdowns) in the ``x14``/``extLst`` extension.
# openpyxl CANNOT read those — it warns "Data Validation extension is not
# supported and will be removed" and silently drops them on load, so any
# file-mode structural edit (create_sheet / rename_header) would wipe them on
# save. These helpers capture the ext blocks from the ORIGINAL bytes and splice
# them back into openpyxl's output, keyed by sheet name. Purely additive and
# fully guarded: any parsing anomaly falls back to the openpyxl output unchanged
# (never worse than the status quo). ``rewrite_lists`` opts OUT — it rebuilds
# fresh plain validations from truth, so re-adding stale x14 would duplicate.

_EXT_BLOCK_RE = re.compile(r"<(?:x14:)?ext\b[^>]*>.*?</(?:x14:)?ext>", re.DOTALL)
_X14_NS = "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"
_XM_NS = "http://schemas.microsoft.com/office/excel/2006/main"
_SHEET_EL_RE = re.compile(r"<sheet\b[^>]*/?>")
_REL_EL_RE = re.compile(r"<Relationship\b[^>]*/?>")


def _attr(el: str, name: str) -> str | None:
    m = re.search(rf'(?:^|\s){re.escape(name)}="([^"]*)"', el)
    return m.group(1) if m else None


def _norm_target(target: str) -> str:
    """A workbook.xml.rels sheet Target → its zip path. Targets vary: absolute
    ``/xl/worksheets/sheet1.xml`` (openpyxl), relative ``worksheets/sheet1.xml``
    (Excel), or ``../...``."""
    t = target.lstrip("/")
    while t.startswith("../"):
        t = t[3:]
    return t if t.startswith("xl/") else "xl/" + t


def _sheet_xml_paths(zf: zipfile.ZipFile) -> dict[str, str]:
    """Map sheet display name → its ``xl/worksheets/sheetN.xml`` zip path.
    Attribute-order-independent (openpyxl and Excel order them differently)."""
    try:
        wb = zf.read("xl/workbook.xml").decode("utf-8")
        rels = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    except KeyError:
        return {}
    rid_to_target = {}
    for el in _REL_EL_RE.findall(rels):
        rid, target = _attr(el, "Id"), _attr(el, "Target")
        if rid and target:
            rid_to_target[rid] = target
    out: dict[str, str] = {}
    for el in _SHEET_EL_RE.findall(wb):
        name, rid = _attr(el, "name"), _attr(el, "r:id")
        target = rid_to_target.get(rid) if rid else None
        if name and target:
            out[name] = _norm_target(target)
    return out


def _capture_ext_dvs(data: bytes) -> dict[str, list[str]]:
    """Extract self-contained ``<ext>`` blocks carrying x14 dataValidations,
    keyed by sheet name. Empty on any trouble (best-effort)."""
    out: dict[str, list[str]] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            paths = _sheet_xml_paths(zf)
            for name, path in paths.items():
                try:
                    xml = zf.read(path).decode("utf-8")
                except KeyError:
                    continue
                blocks = [
                    _selfcontain_ext(b)
                    for b in _EXT_BLOCK_RE.findall(xml)
                    if "dataValidations" in b
                ]
                if blocks:
                    out[name] = blocks
    except Exception as e:  # noqa: BLE001 — preservation is best-effort
        log.warning("ext_dv_capture_failed", error=str(e))
        return {}
    return out


def _selfcontain_ext(ext: str) -> str:
    """Ensure the x14/xm namespace prefixes are declared on the ``<ext>``
    element so the fragment is valid when reinjected under a worksheet root that
    does not declare them."""
    head_end = ext.find(">")
    head = ext[:head_end]
    add = ""
    if "xmlns:x14=" not in head:
        add += f' xmlns:x14="{_X14_NS}"'
    if "xmlns:xm=" not in head and "xm:" in ext:
        add += f' xmlns:xm="{_XM_NS}"'
    return head + add + ext[head_end:] if add else ext


def _reinject_ext_dvs(saved: bytes, by_sheet: dict[str, list[str]]) -> bytes:
    """Splice captured ext-DV blocks back into openpyxl's output, by sheet name.
    Returns ``saved`` unchanged on any trouble."""
    if not by_sheet:
        return saved
    try:
        with zipfile.ZipFile(io.BytesIO(saved)) as zf:
            paths = _sheet_xml_paths(zf)
            patched: dict[str, str] = {}
            for name, blocks in by_sheet.items():
                path = paths.get(name)
                if not path or path not in zf.namelist():
                    continue
                xml = zf.read(path).decode("utf-8")
                if "dataValidations" in xml and "x14:" in xml:
                    continue  # openpyxl already carried them (unexpected) — skip
                joined = "".join(blocks)
                if "<extLst>" in xml:
                    new_xml = xml.replace("</extLst>", joined + "</extLst>", 1)
                else:
                    new_xml = xml.replace(
                        "</worksheet>", f"<extLst>{joined}</extLst></worksheet>", 1
                    )
                if new_xml != xml:
                    patched[path] = new_xml
            if not patched:
                return saved
            out = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(saved)) as zin, \
                    zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    body = zin.read(item.filename)
                    if item.filename in patched:
                        body = patched[item.filename].encode("utf-8")
                    zout.writestr(item, body)
            return out.getvalue()
    except Exception as e:  # noqa: BLE001 — never corrupt; fall back to openpyxl output
        log.warning("ext_dv_reinject_failed", error=str(e))
        return saved


def _find_row_by_pk(ws: Worksheet, pk_col: int, pk_value: object) -> int | None:
    """1-based worksheet row whose pk cell matches (string-compared)."""
    for row in ws.iter_rows(min_row=2):
        cell = row[pk_col - 1]
        if cell.value is not None and str(cell.value) == str(pk_value):
            return cell.row
    return None


class _AlreadyPresent(Exception):
    """Raised inside a mutation to stop before the upload: nothing to write."""

    def __init__(self, row: int) -> None:
        super().__init__(row)
        self.row = row


def _first_empty_row(ws: Worksheet) -> int:
    """First worksheet row with no values (scanning from the bottom up)."""
    last = ws.max_row
    while last > 1:
        if any(c.value is not None for c in ws[last]):
            break
        last -= 1
    return last + 1


class FileWriteOps:
    """Read-modify-write operations over whole workbook files."""

    def __init__(self, settings: Settings, client: GraphClient) -> None:
        self.settings = settings
        self.client = client

    # ---------- transport ----------

    def _item_path(self, file_id: str) -> str:
        return (
            f"/sites/{self.settings.SHAREPOINT_SITE_ID}/drive/items/{file_id}"
        )

    async def _download(
        self, file_id: str, request_id: str | None
    ) -> tuple[bytes, str | None]:
        meta = await self.client.request(
            "GET", self._item_path(file_id) + "?$select=eTag",
            op="sp_file_meta", request_id=request_id,
        )
        etag = meta.json().get("eTag")
        buf = bytearray()
        async for chunk in self.client.stream(
            self._item_path(file_id) + "/content",
            op="sp_file_download", request_id=request_id,
        ):
            buf.extend(chunk)
        return bytes(buf), etag

    async def _upload(
        self, file_id: str, data: bytes, etag: str | None, request_id: str | None
    ) -> str | None:
        headers = {"Content-Type": XLSX_MIME}
        if etag:
            headers["If-Match"] = etag
        resp = await self.client.request(
            "PUT", self._item_path(file_id) + "/content",
            op="sp_file_upload", content=data,
            request_id=request_id, headers_extra=headers,
        )
        return resp.json().get("eTag") or resp.headers.get("ETag")

    @staticmethod
    def _apply_edit(
        data: bytes, mutate: Callable[[Workbook], object], preserve_ext_dvs: bool
    ) -> tuple[object, bytes]:
        ext_dvs = _capture_ext_dvs(data) if preserve_ext_dvs else {}
        wb = load_workbook(io.BytesIO(data))
        result = mutate(wb)
        out = io.BytesIO()
        wb.save(out)
        body = _reinject_ext_dvs(out.getvalue(), ext_dvs) if ext_dvs else out.getvalue()
        return result, body

    async def edit_workbook(
        self,
        file_id: str,
        mutate: Callable[[Workbook], object],
        request_id: str | None = None,
        *,
        preserve_ext_dvs: bool = True,
    ) -> tuple[object, str | None]:
        """Download → mutate(workbook) → conditional upload, with 412 retry.

        Returns (mutate's return value, the new eTag). Workbook-level entry
        point for operations spanning sheets (create_sheet, rewrite_lists);
        single-sheet ops go through :meth:`edit`.

        ``preserve_ext_dvs`` (default on) splices back the x14/extLst data
        validations openpyxl drops on load, so a structural edit doesn't wipe
        Excel/Graph-authored dropdowns. ``rewrite_lists`` passes False — it
        rebuilds those validations from truth, so re-adding stale ones would
        duplicate.
        """
        last_exc: Exception | None = None
        for attempt in range(MAX_CONFLICT_RETRIES):
            data, etag = await self._download(file_id, request_id)
            # Load, edit and save off the event loop (CPU-bound on a large file).
            result, body = await asyncio.to_thread(
                self._apply_edit, data, mutate, preserve_ext_dvs
            )
            try:
                new_etag = await self._upload(
                    file_id, body, etag, request_id
                )
                if attempt:
                    log.info("file_write_conflict_resolved", file_id=file_id,
                             attempts=attempt + 1)
                return result, new_etag
            except Upstream as e:
                if e.status == 412 and attempt < MAX_CONFLICT_RETRIES - 1:
                    log.warning("file_write_etag_conflict_retry",
                                file_id=file_id, attempt=attempt + 1)
                    last_exc = e
                    continue
                if e.status == 423 and attempt < MAX_CONFLICT_RETRIES - 1:
                    # Locked — the file is open in Excel. Retry briefly in case
                    # it's a transient save-lock; a genuinely-open file stays
                    # locked and the 423 is raised for the caller to surface.
                    log.warning("file_write_locked_retry",
                                file_id=file_id, attempt=attempt + 1)
                    last_exc = e
                    await asyncio.sleep(LOCK_RETRY_BACKOFF_SECONDS * (attempt + 1))
                    continue
                raise
        raise last_exc or Upstream(412, "conditional upload kept conflicting")

    async def edit(
        self,
        file_id: str,
        sheet: str,
        mutate: Callable[[Worksheet], object],
        request_id: str | None = None,
    ) -> tuple[object, str | None]:
        """Download → mutate(worksheet) → conditional upload, with 412 retry.

        Returns (mutate's return value, the new eTag).
        """

        def mutate_wb(wb: Workbook) -> object:
            if sheet not in wb.sheetnames:
                raise NotFound(
                    f"sheet {sheet!r} not found in workbook (have: {wb.sheetnames})"
                )
            return mutate(wb[sheet])

        return await self.edit_workbook(file_id, mutate_wb, request_id)

    # ---------- operations (same contracts as WriteOps) ----------

    async def append_row(
        self, file_id: str, req: AppendRowRequest, request_id: str | None = None
    ) -> AppendRowResponse:
        def mutate(ws: Worksheet) -> int:
            headers = _headers(ws)
            key = req.row.get(req.pk_column) if req.pk_column in headers else None
            if key not in (None, ""):
                existing = _find_row_by_pk(ws, headers.index(req.pk_column) + 1, key)
                if existing is not None:
                    raise _AlreadyPresent(existing)
            target = _first_empty_row(ws)
            for i, h in enumerate(headers, start=1):
                if not h:
                    continue
                v = req.row.get(h)
                if v is not None:
                    set_text_safe(ws, target, i, v)
            return target

        try:
            target_row, etag = await self.edit(file_id, req.sheet, mutate, request_id)
        except _AlreadyPresent as e:
            log.info("append_skipped_already_present", sheet=req.sheet, row_number=e.row - 2)
            return AppendRowResponse(ok=True, row_number=e.row - 2, already_present=True)
        return AppendRowResponse(ok=True, row_number=int(target_row) - 2, etag=etag)

    async def update_row(
        self, file_id: str, req: UpdateRowRequest, request_id: str | None = None
    ) -> WriteRowResponse:
        def mutate(ws: Worksheet) -> None:
            pk_col = _col_index(ws, req.pk_column)
            rownum = _find_row_by_pk(ws, pk_col, req.pk_value)
            if rownum is None:
                raise NotFound(
                    f"no row with {req.pk_column!r} == {req.pk_value!r}"
                )
            for header, value in req.changes.items():
                set_text_safe(ws, rownum, _col_index(ws, header), value)

        _, etag = await self.edit(file_id, req.sheet, mutate, request_id)
        return WriteRowResponse(ok=True, etag=etag)

    async def delete_row(
        self, file_id: str, req: DeleteRowRequest, request_id: str | None = None
    ) -> WriteRowResponse:
        def mutate(ws: Worksheet) -> None:
            pk_col = _col_index(ws, req.pk_column)
            rownum = _find_row_by_pk(ws, pk_col, req.pk_value)
            if rownum is None:
                raise NotFound(
                    f"no row with {req.pk_column!r} == {req.pk_value!r}"
                )
            ws.delete_rows(rownum)

        _, etag = await self.edit(file_id, req.sheet, mutate, request_id)
        return WriteRowResponse(ok=True, etag=etag)

    async def set_cell(
        self, file_id: str, req: SetCellRequest, request_id: str | None = None
    ) -> WriteRowResponse:
        def mutate(ws: Worksheet) -> None:
            col = _col_index(ws, req.column_header)
            if req.require_empty:
                row = [c.value for c in ws[req.row_number]] if req.row_number <= ws.max_row else []
                if not row_still_waiting(row, col - 1):
                    raise Upstream(409, f"row {req.row_number} changed since download")
            set_text_safe(ws, req.row_number, col, req.value)

        _, etag = await self.edit(file_id, req.sheet, mutate, request_id)
        return WriteRowResponse(ok=True, etag=etag)

    async def add_column(
        self, file_id: str, req: AddColumnRequest, request_id: str | None = None
    ) -> AddColumnResponse:
        """Append a header cell in the next free column.

        ``fill="sequential_int"`` (the registration-time surrogate-key path)
        backfills 1..N down the existing data rows; ``fill="empty"`` (the W1
        column-add path) writes ONLY the header cell — the sheet has no values
        for the new column yet.
        """
        if req.fill not in ("sequential_int", "empty"):
            raise InputError(
                f"fill {req.fill!r} not supported; "
                "expected 'sequential_int' or 'empty'"
            )

        def mutate(ws: Worksheet) -> int:
            headers = _headers(ws)
            if req.column_name in headers:
                if req.fill == "empty":
                    # Excel-first flow: the human already added the column in
                    # the sheet and is now registering it through the portal —
                    # header present is success, not conflict. (sequential_int
                    # stays a 409: a surrogate-key backfill onto an existing
                    # column would overwrite data.)
                    return 0
                raise Upstream(409, f"column {req.column_name!r} already exists")
            col = len([h for h in headers if h]) + 1
            ws.cell(row=1, column=col, value=req.column_name)
            if req.fill == "empty":
                return 0
            filled = 0
            last_data = _first_empty_row(ws) - 1
            for rownum in range(2, last_data + 1):
                filled += 1
                ws.cell(row=rownum, column=col, value=filled)  # sequential 1..N
            return filled

        filled, etag = await self.edit(file_id, req.sheet, mutate, request_id)
        return AddColumnResponse(
            ok=True, column_name=req.column_name, rows_filled=int(filled), etag=etag
        )

    # ---------- structural operations (file-mode only — no workbook-API twin) ----------

    async def rename_header(
        self,
        file_id: str,
        sheet: str,
        old_header: str,
        new_header: str,
        request_id: str | None = None,
    ) -> WriteRowResponse:
        """Rewrite one header cell in row 1 (W1 source_header rename)."""

        def mutate(ws: Worksheet) -> None:
            headers = _headers(ws)
            if new_header in headers:
                raise Upstream(409, f"column {new_header!r} already exists")
            col = _col_index(ws, old_header)  # NotFound if absent
            ws.cell(row=1, column=col, value=new_header)

        _, etag = await self.edit(file_id, sheet, mutate, request_id)
        log.info(
            "file_rename_header_ok",
            file_id=file_id, sheet=sheet,
            old_header=old_header, new_header=new_header,
        )
        return WriteRowResponse(ok=True, etag=etag)

    async def create_sheet(
        self,
        file_id: str,
        sheet_name: str,
        headers: list[str],
        dropdowns: dict[str, str] | None = None,
        lists: dict[str, list[str]] | None = None,
        tab_color: str | None = None,
        request_id: str | None = None,
    ) -> WriteRowResponse:
        """Add a brand-new worksheet: header row, frozen panes, dropdowns.

        ``dropdowns`` maps header → taxonomy name; each dropdown column gets an
        openpyxl DataValidation list rule over rows 2..DV_ROWS referencing that
        taxonomy's column on the hidden ``_Lists`` sheet. Missing ``_Lists``
        columns are appended from ``lists`` (taxonomy → values) — the values
        come from the CALLER; this layer never reads the DB.
        """

        def mutate(wb: Workbook) -> None:
            if sheet_name in wb.sheetnames:
                raise Upstream(409, f"sheet {sheet_name!r} already exists")
            ws = wb.create_sheet(sheet_name)
            if tab_color:
                ws.sheet_properties.tabColor = tab_color
            for i, h in enumerate(headers, start=1):
                ws.cell(row=1, column=i, value=h)
            ws.freeze_panes = "A2"
            for header, taxonomy in (dropdowns or {}).items():
                if header not in headers:
                    raise InputError(
                        f"dropdown header {header!r} not in headers {headers}"
                    )
                ref = self._ensure_lists_ref(
                    wb, taxonomy, (lists or {}).get(taxonomy)
                )
                letter = get_column_letter(headers.index(header) + 1)
                dv = DataValidation(
                    type="list", formula1=ref,
                    allow_blank=True, showErrorMessage=True,
                )
                dv.error = (
                    f"Value must come from taxonomy '{taxonomy}' "
                    "(see _Lists sheet)"
                )
                ws.add_data_validation(dv)
                dv.add(f"{letter}2:{letter}{DV_ROWS}")

        _, etag = await self.edit_workbook(file_id, mutate, request_id)
        log.info(
            "file_create_sheet_ok",
            file_id=file_id, sheet=sheet_name,
            headers=len(headers), dropdowns=len(dropdowns or {}),
        )
        return WriteRowResponse(ok=True, etag=etag)

    async def rewrite_lists(
        self,
        file_id: str,
        taxonomies: dict[str, list[str]],
        dropdowns: dict[str, dict[str, str]] | None = None,
        request_id: str | None = None,
    ) -> dict:
        """Re-propagate taxonomy values into the hidden ``_Lists`` sheet, and
        (re)assert the data-sheet dropdowns.

        For each taxonomy: rewrite its ``_Lists`` column (creating it when
        missing) and clear the stale tail below the new list.

        ``dropdowns`` (sheet → {header: taxonomy}) is the AUTHORITATIVE dropdown
        plan the caller derives from the registry — every taxonomy dropdown the
        file should carry. When supplied, each listed column's list validation
        is **rebuilt** as a plain ``<dataValidation>`` over rows 2..DV_ROWS
        pointing at that taxonomy's ``_Lists`` range. This is deliberate: Excel
        and the Graph workbook API store cross-sheet list validations in the
        ``x14``/``extLst`` extension, which openpyxl **silently drops on load**
        (``UserWarning: Data Validation extension is not supported``); merely
        extending the surviving plain DVs would leave every dropped dropdown
        gone (the 2026-07-17 "dropdowns disappeared after propagate" incident).
        Rebuilding from truth is idempotent and self-healing regardless of the
        form — or absence — of the validations on load.

        With no ``dropdowns`` (legacy callers), it falls back to extending the
        ranges of whatever plain DVs openpyxl still sees.

        Returns ``{"updated": [names], "dropdowns_rebuilt": n, "validations_fixed": n}``.
        """

        def mutate(wb: Workbook) -> dict:
            ws = self._lists_sheet(wb)
            updated: list[str] = []
            tax_ref: dict[str, str] = {}
            tax_letter: dict[str, str] = {}
            for name, values in sorted(taxonomies.items()):
                lists_headers = _headers(ws)
                if name in lists_headers:
                    col = lists_headers.index(name) + 1
                else:
                    col = len([h for h in lists_headers if h]) + 1
                    ws.cell(row=1, column=col, value=name).font = Font(bold=True)
                letter = get_column_letter(col)
                for r, v in enumerate(values, start=2):
                    ws.cell(row=r, column=col, value=v)
                for r in range(len(values) + 2, ws.max_row + 1):
                    # cell(value=None) is a no-op in openpyxl; assign explicitly.
                    ws.cell(row=r, column=col).value = None  # clear stale tail
                tax_ref[name] = _lists_range_ref(letter, len(values))
                tax_letter[name] = letter
                updated.append(name)

            rebuilt = 0
            fixed = 0
            if dropdowns is not None:
                # Install a DYNAMIC named range per taxonomy and point each
                # dropdown at the NAME. Value changes then only touch _Lists
                # cells (lock-safe via the workbook API) — no data-validation
                # edit, so add/disable work even while the file is open in Excel.
                for sheet_name, header_map in dropdowns.items():
                    if sheet_name not in wb.sheetnames:
                        continue
                    dsheet = wb[sheet_name]
                    headers = _headers(dsheet)
                    for header, taxonomy in header_map.items():
                        letter = tax_letter.get(taxonomy)
                        if letter is None or header not in headers:
                            continue
                        _set_defined_name(
                            wb, _ddv_name(taxonomy), _ddv_definition(letter)
                        )
                        col_idx = headers.index(header) + 1
                        letter_col = get_column_letter(col_idx)
                        _clear_column_dv(dsheet, col_idx)
                        dv = DataValidation(
                            type="list", formula1=_ddv_name(taxonomy),
                            allow_blank=True, showErrorMessage=True,
                        )
                        dv.error = (
                            f"Value must come from taxonomy '{taxonomy}' "
                            "(see _Lists sheet)"
                        )
                        dsheet.add_data_validation(dv)
                        dv.add(f"{letter_col}2:{letter_col}{DV_ROWS}")
                        rebuilt += 1
            else:
                for name, ref in tax_ref.items():
                    m_ref = _LISTS_RANGE_RE.match(ref)
                    if not m_ref:
                        continue
                    letter, new_end = m_ref.group(1), int(m_ref.group(2))
                    for other in wb.worksheets:
                        if other.title == LISTS_SHEET:
                            continue
                        for dv in other.data_validations.dataValidation:
                            m = _LISTS_RANGE_RE.match(dv.formula1 or "")
                            if m and m.group(1) == letter and int(m.group(2)) < new_end:
                                dv.formula1 = ref
                                fixed += 1
            return {
                "updated": updated,
                "dropdowns_rebuilt": rebuilt,
                "validations_fixed": fixed,
            }

        summary, _ = await self.edit_workbook(
            file_id, mutate, request_id, preserve_ext_dvs=False
        )
        log.info(
            "file_rewrite_lists_ok",
            file_id=file_id,
            updated=summary["updated"],  # type: ignore[index]
            dropdowns_rebuilt=summary["dropdowns_rebuilt"],  # type: ignore[index]
            validations_fixed=summary["validations_fixed"],  # type: ignore[index]
        )
        return summary  # type: ignore[return-value]

    async def dropdowns_migrated(
        self,
        file_id: str,
        taxonomies: set[str] | list[str],
        request_id: str | None = None,
    ) -> bool:
        """True if EVERY given taxonomy already has its dynamic ``ddv_*`` named
        range — i.e. the workbook is migrated and value updates are lock-safe
        (workbook-API cell writes). A read (download); always works, even while
        the file is open in Excel."""
        data, _ = await self._download(file_id, request_id)
        wb = await asyncio.to_thread(load_workbook, io.BytesIO(data))
        try:
            names = set(wb.defined_names.keys())
        except AttributeError:  # older openpyxl mapping API
            names = {d.name for d in wb.defined_names.definedName}
        return bool(taxonomies) and all(
            _ddv_name(t) in names for t in taxonomies
        )

    # ---------- _Lists helpers ----------

    @staticmethod
    def _lists_sheet(wb: Workbook) -> Worksheet:
        """The hidden ``_Lists`` sheet, created (hidden) when absent."""
        if LISTS_SHEET in wb.sheetnames:
            return wb[LISTS_SHEET]
        ws = wb.create_sheet(LISTS_SHEET)
        ws.sheet_state = "hidden"
        return ws

    @classmethod
    def _ensure_lists_ref(
        cls, wb: Workbook, taxonomy: str, values: list[str] | None
    ) -> str:
        """Range ref for a taxonomy's ``_Lists`` column, appending the column
        (from caller-supplied *values*) when it does not exist yet."""
        ws = cls._lists_sheet(wb)
        headers = _headers(ws)
        if taxonomy in headers:
            col = headers.index(taxonomy) + 1
            n = 0
            while ws.cell(row=n + 2, column=col).value is not None:
                n += 1
            return _lists_range_ref(get_column_letter(col), n)
        if not values:
            raise InputError(
                f"taxonomy {taxonomy!r} not in {LISTS_SHEET} and no values provided"
            )
        col = len([h for h in headers if h]) + 1
        ws.cell(row=1, column=col, value=taxonomy).font = Font(bold=True)
        for r, v in enumerate(values, start=2):
            ws.cell(row=r, column=col, value=v)
        return _lists_range_ref(get_column_letter(col), len(values))
