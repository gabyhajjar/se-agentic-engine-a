"""Write-side Graph operations: append / update / delete row, add column.

Each registered sheet is written in one of two modes, auto-detected per sheet:

* **table** — the sheet has an Excel Table (ListObject). Writes go through
  Graph's ``/tables/{name}/...`` endpoints. This is the original v1 path.
* **range** — the sheet holds a plain range of cells (no Table). Writes go
  through the worksheet ``usedRange`` + ``range(address=...)`` endpoints. The
  header row is row 0 of the used range; data rows follow it.

Mode is discovered by listing the sheet's tables: one or more → table mode,
none → range mode. Reads never depend on this (the ingester parses the
downloaded workbook bytes), so a range-mode sheet is fully queryable and now
fully writable too.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import structlog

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

from .formula_guard import for_workbook_api
from .formula_guard import row_still_waiting as _row_still_waiting

log = structlog.get_logger(__name__)


@dataclass
class _SheetKind:
    """How a given (file, sheet) is written. Cached per sheet.

    ``mode == "table"`` carries the Table name + its column headers (header
    order is stable for a Table). ``mode == "range"`` carries neither — range
    ops read the current header row + geometry fresh from ``usedRange`` on each
    call, because a plain range has no server-side row/column identity.
    """

    mode: str  # "table" | "range"
    table_name: str | None = None
    headers: list[str] | None = None


class WriteOps:
    """Discovery cache: (file_id, sheet) -> (_SheetKind, expires_at).

    Cache is invalidated on every successful write to that sheet (its eTag
    changes anyway, so reusing across writes is unsafe).
    """

    def __init__(self, settings: Settings, client: GraphClient) -> None:
        self.settings = settings
        self.client = client
        self._cache: dict[tuple[str, str], tuple[_SheetKind, float]] = {}

    # ---------- sheet-kind discovery ----------

    async def _classify(
        self, file_id: str, sheet: str, request_id: str | None
    ) -> _SheetKind:
        key = (file_id, sheet)
        entry = self._cache.get(key)
        if entry and entry[1] > time.monotonic():
            return entry[0]

        # List tables on the worksheet. Presence decides the write mode.
        path_tables = self._sheet_path(file_id, sheet) + "/tables"
        resp = await self.client.request(
            "GET", path_tables, op="sp_list_tables", request_id=request_id
        )
        tables = resp.json().get("value") or []

        if tables:
            table_name = tables[0]["name"]
            # Table's columns (= header names, in order).
            path_cols = (
                self._wb_path(file_id)
                + f"/tables/{table_name}/columns?$select=name"
            )
            resp = await self.client.request(
                "GET", path_cols, op="sp_list_columns", request_id=request_id
            )
            headers = [c["name"] for c in resp.json().get("value", [])]
            kind = _SheetKind(mode="table", table_name=table_name, headers=headers)
        else:
            kind = _SheetKind(mode="range")

        self._cache[key] = (
            kind,
            time.monotonic() + self.settings.HEADER_CACHE_TTL_SECONDS,
        )
        return kind

    def _invalidate(self, file_id: str, sheet: str) -> None:
        self._cache.pop((file_id, sheet), None)

    async def _used_range(
        self, file_id: str, sheet: str, request_id: str | None
    ) -> tuple[list[str], int, int, list[list[object]]]:
        """Fetch the sheet's used range. Returns (headers, row0, col0, data_rows).

        ``row0``/``col0`` are the 0-based worksheet coordinates of the top-left
        used cell (the header cell). ``headers`` is row 0 of the used range;
        ``data_rows`` are the rows beneath it (may be ragged / contain nulls).
        """
        path = (
            self._sheet_path(file_id, sheet)
            + "/usedRange?$select=values,rowIndex,columnIndex"
        )
        resp = await self.client.request(
            "GET", path, op="sp_used_range", request_id=request_id
        )
        body = resp.json()
        values = body.get("values") or []
        row0 = int(body.get("rowIndex") or 0)
        col0 = int(body.get("columnIndex") or 0)
        headers = [str(h) for h in values[0]] if values else []
        data_rows = [list(r) for r in values[1:]]
        return headers, row0, col0, data_rows

    # ---------- public operations ----------

    async def append_row(
        self, file_id: str, req: AppendRowRequest, request_id: str | None = None
    ) -> AppendRowResponse:
        kind = await self._classify(file_id, req.sheet, request_id)
        if kind.mode == "range":
            return await self._append_row_range(file_id, req, request_id)

        table, headers = kind.table_name, kind.headers or []
        if req.pk_column in headers and req.row.get(req.pk_column) not in (None, ""):
            existing = await self._find_row_index(
                file_id, table, headers, req.pk_column, req.row[req.pk_column], request_id
            )
            if existing is not None:
                log.info("append_skipped_already_present", table=table, row_number=existing)
                return AppendRowResponse(ok=True, row_number=existing, already_present=True)
        values = [[self._coerce(req.row.get(h, "")) for h in headers]]

        path = self._wb_path(file_id) + f"/tables/{table}/rows/add"
        resp = await self.client.request(
            "POST",
            path,
            op="sp_append_row",
            json={"values": values},
            request_id=request_id,
        )
        self._invalidate(file_id, req.sheet)
        body = resp.json() if resp.content else {}
        return AppendRowResponse(
            ok=True,
            row_number=body.get("index"),
            etag=resp.headers.get("ETag"),
        )

    async def _append_row_range(
        self, file_id: str, req: AppendRowRequest, request_id: str | None
    ) -> AppendRowResponse:
        headers, row0, col0, data_rows = await self._used_range(
            file_id, req.sheet, request_id
        )
        if req.pk_column in headers and req.row.get(req.pk_column) not in (None, ""):
            existing = self._find_data_row(
                data_rows, headers.index(req.pk_column), req.row[req.pk_column]
            )
            if existing is not None:
                log.info("append_skipped_already_present", sheet=req.sheet, row_number=existing)
                return AppendRowResponse(ok=True, row_number=existing, already_present=True)
        row_values = [self._coerce(req.row.get(h, "")) for h in headers]

        # First empty worksheet row after the last data row (1-based Excel row).
        target_row1 = row0 + len(data_rows) + 2
        addr = self._row_addr(col0, len(headers), target_row1)

        resp = await self.client.request(
            "PATCH",
            self._range_path(file_id, req.sheet, addr),
            op="sp_append_row_range",
            json={"values": [row_values]},
            request_id=request_id,
        )
        self._invalidate(file_id, req.sheet)
        return AppendRowResponse(
            ok=True,
            row_number=len(data_rows),  # 0-based index among data rows
            etag=resp.headers.get("ETag"),
        )

    async def update_row(
        self, file_id: str, req: UpdateRowRequest, request_id: str | None = None
    ) -> WriteRowResponse:
        kind = await self._classify(file_id, req.sheet, request_id)
        if kind.mode == "range":
            return await self._update_row_range(file_id, req, request_id)

        table, headers = kind.table_name, kind.headers or []
        if req.pk_column not in headers:
            raise InputError(
                f"pk_column {req.pk_column!r} not in table headers: {headers}"
            )
        if any(c not in headers for c in req.changes):
            unknown = [c for c in req.changes if c not in headers]
            raise InputError(f"unknown columns in changes: {unknown}")

        row_index = await self._find_row_index(
            file_id, table, headers, req.pk_column, req.pk_value, request_id
        )
        if row_index is None:
            raise NotFound(
                f"row with {req.pk_column}={req.pk_value!r} not found in table {table}"
            )

        # Fetch the row's current values, mutate the changed columns, PATCH back.
        row_path = (
            self._wb_path(file_id)
            + f"/tables/{table}/rows/itemAt(index={row_index})"
        )
        resp = await self.client.request(
            "GET", row_path, op="sp_get_row", request_id=request_id
        )
        current = resp.json().get("values") or [[""] * len(headers)]
        if not current:
            raise NotFound("row body unexpectedly empty")
        # The whole row is written back: every text cell goes through the
        # guard, not just the changed ones, or untouched text such as
        # "=HYPERLINK(...)" would be re-sent raw and become a live formula.
        new_row = [self._coerce(v) for v in current[0]]
        for col, val in req.changes.items():
            new_row[headers.index(col)] = self._coerce(val)

        patch = await self.client.request(
            "PATCH",
            row_path,
            op="sp_update_row",
            json={"values": [new_row]},
            request_id=request_id,
        )
        self._invalidate(file_id, req.sheet)
        return WriteRowResponse(ok=True, etag=patch.headers.get("ETag"))

    async def _update_row_range(
        self, file_id: str, req: UpdateRowRequest, request_id: str | None
    ) -> WriteRowResponse:
        headers, row0, col0, data_rows = await self._used_range(
            file_id, req.sheet, request_id
        )
        if req.pk_column not in headers:
            raise InputError(
                f"pk_column {req.pk_column!r} not in sheet headers: {headers}"
            )
        if any(c not in headers for c in req.changes):
            unknown = [c for c in req.changes if c not in headers]
            raise InputError(f"unknown columns in changes: {unknown}")

        j = self._find_data_row(data_rows, headers.index(req.pk_column), req.pk_value)
        if j is None:
            raise NotFound(
                f"row with {req.pk_column}={req.pk_value!r} not found in sheet {req.sheet!r}"
            )

        # Pad the source row to the header width before mutating.
        new_row: list[object] = [self._coerce(v) for v in data_rows[j]] + [""] * (
            len(headers) - len(data_rows[j])
        )  # every cell guarded: the whole row is written back
        for col, val in req.changes.items():
            new_row[headers.index(col)] = self._coerce(val)

        target_row1 = row0 + j + 2  # header at row0 (0-based) → data row j below it
        addr = self._row_addr(col0, len(headers), target_row1)
        patch = await self.client.request(
            "PATCH",
            self._range_path(file_id, req.sheet, addr),
            op="sp_update_row_range",
            json={"values": [new_row]},
            request_id=request_id,
        )
        self._invalidate(file_id, req.sheet)
        return WriteRowResponse(ok=True, etag=patch.headers.get("ETag"))

    async def add_column(
        self, file_id: str, req: AddColumnRequest, request_id: str | None = None
    ) -> AddColumnResponse:
        """Append a new column to the sheet and backfill values 1..N.

        Table mode uses Graph's ``/tables/{name}/columns/add`` (header + values
        in one call). Range mode PATCHes a single-column range spanning the
        header cell and the data rows beneath it.
        """
        if req.fill != "sequential_int":
            raise InputError(
                f"fill {req.fill!r} not supported; only 'sequential_int' in v1"
            )

        kind = await self._classify(file_id, req.sheet, request_id)
        if kind.mode == "range":
            return await self._add_column_range(file_id, req, request_id)

        table, headers = kind.table_name, kind.headers or []
        if req.column_name in headers:
            raise InputError(
                f"column {req.column_name!r} already present on table {table}"
            )

        # Discover current row count so we can backfill 1..N.
        rows_path = self._wb_path(file_id) + f"/tables/{table}/rows"
        rows_resp = await self.client.request(
            "GET", rows_path, op="sp_scan_rows", request_id=request_id
        )
        row_count = len(rows_resp.json().get("value") or [])

        # values is (1 header row + row_count data rows) × 1 column.
        values: list[list[object]] = [[req.column_name]]
        values.extend([[i + 1] for i in range(row_count)])

        add_path = self._wb_path(file_id) + f"/tables/{table}/columns/add"
        resp = await self.client.request(
            "POST",
            add_path,
            op="sp_add_column",
            json={"index": len(headers), "values": values, "name": req.column_name},
            request_id=request_id,
        )
        self._invalidate(file_id, req.sheet)
        log.info(
            "sp_add_column_ok",
            file_id=file_id,
            sheet=req.sheet,
            column_name=req.column_name,
            rows_filled=row_count,
        )
        return AddColumnResponse(
            ok=True,
            column_name=req.column_name,
            rows_filled=row_count,
            etag=resp.headers.get("ETag"),
        )

    async def _add_column_range(
        self, file_id: str, req: AddColumnRequest, request_id: str | None
    ) -> AddColumnResponse:
        headers, row0, col0, data_rows = await self._used_range(
            file_id, req.sheet, request_id
        )
        if req.column_name in headers:
            raise InputError(
                f"column {req.column_name!r} already present on sheet {req.sheet!r}"
            )

        row_count = len(data_rows)
        new_col = col0 + len(headers)  # column just past the last used one
        letter = self._col_letter(new_col)
        top1 = row0 + 1
        bottom1 = row0 + 1 + row_count  # header cell + one cell per data row
        addr = f"{letter}{top1}:{letter}{bottom1}"

        # header cell + 1..N backfill, as an (N+1)×1 column.
        values: list[list[object]] = [[req.column_name]]
        values.extend([[i + 1] for i in range(row_count)])

        resp = await self.client.request(
            "PATCH",
            self._range_path(file_id, req.sheet, addr),
            op="sp_add_column_range",
            json={"values": values},
            request_id=request_id,
        )
        self._invalidate(file_id, req.sheet)
        log.info(
            "sp_add_column_range_ok",
            file_id=file_id,
            sheet=req.sheet,
            column_name=req.column_name,
            rows_filled=row_count,
        )
        return AddColumnResponse(
            ok=True,
            column_name=req.column_name,
            rows_filled=row_count,
            etag=resp.headers.get("ETag"),
        )

    async def delete_row(
        self, file_id: str, req: DeleteRowRequest, request_id: str | None = None
    ) -> WriteRowResponse:
        kind = await self._classify(file_id, req.sheet, request_id)
        if kind.mode == "range":
            return await self._delete_row_range(file_id, req, request_id)

        table, headers = kind.table_name, kind.headers or []
        if req.pk_column not in headers:
            raise InputError(
                f"pk_column {req.pk_column!r} not in table headers: {headers}"
            )

        row_index = await self._find_row_index(
            file_id, table, headers, req.pk_column, req.pk_value, request_id
        )
        if row_index is None:
            raise NotFound(
                f"row with {req.pk_column}={req.pk_value!r} not found in table {table}"
            )

        del_path = (
            self._wb_path(file_id)
            + f"/tables/{table}/rows/itemAt(index={row_index})"
        )
        resp = await self.client.request(
            "DELETE", del_path, op="sp_delete_row", request_id=request_id
        )
        self._invalidate(file_id, req.sheet)
        return WriteRowResponse(ok=True, etag=resp.headers.get("ETag"))

    async def _delete_row_range(
        self, file_id: str, req: DeleteRowRequest, request_id: str | None
    ) -> WriteRowResponse:
        headers, row0, col0, data_rows = await self._used_range(
            file_id, req.sheet, request_id
        )
        if req.pk_column not in headers:
            raise InputError(
                f"pk_column {req.pk_column!r} not in sheet headers: {headers}"
            )

        j = self._find_data_row(data_rows, headers.index(req.pk_column), req.pk_value)
        if j is None:
            raise NotFound(
                f"row with {req.pk_column}={req.pk_value!r} not found in sheet {req.sheet!r}"
            )

        # Delete the data row across the used columns, shifting rows below up so
        # the range stays contiguous (mirrors Table row deletion).
        target_row1 = row0 + j + 2
        addr = self._row_addr(col0, len(headers), target_row1)
        resp = await self.client.request(
            "POST",
            self._range_path(file_id, req.sheet, addr) + "/delete",
            op="sp_delete_row_range",
            json={"shift": "Up"},
            request_id=request_id,
        )
        self._invalidate(file_id, req.sheet)
        return WriteRowResponse(ok=True, etag=resp.headers.get("ETag"))

    # ---------- helpers ----------

    async def set_cell(
        self, file_id: str, req: SetCellRequest, request_id: str | None = None
    ) -> WriteRowResponse:
        """Write ONE cell addressed by worksheet row number (not by PK).

        Used by the ingester's surrogate-PK backfill (P8-1): the target row's
        PK cell is empty, so the PK-keyed ``update_row`` cannot locate it. The
        cell is addressed at the worksheet layer, which works for both range-
        and table-backed sheets.
        """
        headers, row0, col0, data_rows = await self._used_range(
            file_id, req.sheet, request_id
        )
        if req.column_header not in headers:
            raise NotFound(
                f"column header {req.column_header!r} not found in sheet "
                f"{req.sheet!r} (headers: {headers})"
            )
        idx = headers.index(req.column_header)
        if req.require_empty:
            j = req.row_number - row0 - 2  # 0-based among data rows (header at row0 + 1)
            row = data_rows[j] if 0 <= j < len(data_rows) else []
            if not _row_still_waiting(row, idx):
                raise Upstream(409, f"row {req.row_number} changed since download")
        addr = f"{self._col_letter(col0 + idx)}{req.row_number}"
        resp = await self.client.request(
            "PATCH",
            self._range_path(file_id, req.sheet, addr),
            op="sp_set_cell",
            json={"values": [[self._coerce(req.value)]]},
            request_id=request_id,
        )
        self._invalidate(file_id, req.sheet)
        return WriteRowResponse(ok=True, etag=resp.headers.get("ETag"))

    async def _find_row_index(
        self,
        file_id: str,
        table: str,
        headers: list[str],
        pk_column: str,
        pk_value: object,
        request_id: str | None,
    ) -> int | None:
        path = self._wb_path(file_id) + f"/tables/{table}/rows"
        resp = await self.client.request(
            "GET", path, op="sp_scan_rows", request_id=request_id
        )
        rows = resp.json().get("value") or []
        pk_idx = headers.index(pk_column)
        for i, row in enumerate(rows):
            vals = row.get("values") or []
            if not vals:
                continue
            cell = vals[0][pk_idx] if pk_idx < len(vals[0]) else None
            if str(cell) == str(pk_value):
                return i
        return None

    @staticmethod
    def _find_data_row(
        data_rows: list[list[object]], pk_idx: int, pk_value: object
    ) -> int | None:
        """Index (0-based, among data rows) of the row whose PK cell matches."""
        for j, row in enumerate(data_rows):
            cell = row[pk_idx] if pk_idx < len(row) else None
            if str(cell) == str(pk_value):
                return j
        return None

    def _wb_path(self, file_id: str) -> str:
        return (
            f"/sites/{self.settings.SHAREPOINT_SITE_ID}"
            f"/drive/items/{file_id}/workbook"
        )

    def _sheet_path(self, file_id: str, sheet: str) -> str:
        return self._wb_path(file_id) + f"/worksheets('{sheet}')"

    def _range_path(self, file_id: str, sheet: str, address: str) -> str:
        # Address is relative to the worksheet, so no sheet prefix is needed.
        return self._sheet_path(file_id, sheet) + f"/range(address='{address}')"

    def _row_addr(self, col0: int, ncols: int, row1: int) -> str:
        """A1-style address for one full data row: e.g. col0=0,ncols=4,row1=5 → 'A5:D5'."""
        first = self._col_letter(col0)
        last = self._col_letter(col0 + max(ncols, 1) - 1)
        return f"{first}{row1}:{last}{row1}"

    @staticmethod
    def _col_letter(idx0: int) -> str:
        """0-based column index → Excel column letters (0→A, 25→Z, 26→AA)."""
        letters = ""
        n = idx0
        while True:
            n, rem = divmod(n, 26)
            letters = chr(65 + rem) + letters
            if n == 0:
                break
            n -= 1
        return letters

    @staticmethod
    def _coerce(value: object) -> object:
        # Excel cells accept str/number/bool. Everything else → str.
        if value is None:
            return ""
        if isinstance(value, str):
            return for_workbook_api(value)  # text stays text, never a formula
        if isinstance(value, (int, float, bool)):
            return value
        return for_workbook_api(str(value))

    # ---------- lock-safe _Lists refresh (workbook API, co-authoring) ----------

    async def update_lists_values(
        self,
        file_id: str,
        taxonomies: dict[str, list[str]],
        request_id: str | None = None,
    ) -> dict:
        """Refresh each taxonomy's ``_Lists`` column via the WORKBOOK API — a
        cell-value write that succeeds even while the file is open in Excel
        (co-authoring), unlike the file-mode whole-file replace which 423-locks.

        Requires the ``_Lists`` column to exist and the dropdown to already be
        the dynamic named-range form (migrated) so the change reflects without a
        data-validation edit. Taxonomies whose column is absent are returned in
        ``missing`` for the caller to fall back to a file-mode rebuild.
        """
        _LISTS = "_Lists"
        _TAIL = 500  # rows to clear below the values

        hdr = await self.client.request(
            "GET",
            self._range_path(file_id, _LISTS, "A1:CV1") + "?$select=values",
            op="sp_lists_headers", request_id=request_id,
        )
        header_row = (hdr.json().get("values") or [[]])[0]
        col_of: dict[str, str] = {}
        for i, h in enumerate(header_row):
            if h not in (None, ""):
                col_of[str(h).strip()] = self._col_letter(i)

        updated: list[str] = []
        missing: list[str] = []
        sid: str | None = None
        try:
            sess = await self.client.request(
                "POST", self._wb_path(file_id) + "/createSession",
                op="sp_session", json={"persistChanges": True},
                request_id=request_id,
            )
            sid = sess.json().get("id")
            hx = {"workbook-session-id": sid} if sid else None
            for name in sorted(taxonomies):
                letter = col_of.get(name)
                if letter is None:
                    missing.append(name)
                    continue
                values = taxonomies[name]
                if values:
                    addr = f"{letter}2:{letter}{len(values) + 1}"
                    await self.client.request(
                        "PATCH", self._range_path(file_id, _LISTS, addr),
                        op="sp_lists_write",
                        json={"values": [[v] for v in values]},
                        headers_extra=hx, request_id=request_id,
                    )
                first_blank = len(values) + 2
                clr = f"{letter}{first_blank}:{letter}{first_blank + _TAIL}"
                await self.client.request(
                    "POST", self._range_path(file_id, _LISTS, clr) + "/clear",
                    op="sp_lists_clear", json={"applyTo": "Contents"},
                    headers_extra=hx, request_id=request_id,
                )
                updated.append(name)
        finally:
            if sid:
                try:
                    await self.client.request(
                        "POST", self._wb_path(file_id) + "/closeSession",
                        op="sp_session_close",
                        headers_extra={"workbook-session-id": sid},
                        request_id=request_id,
                    )
                except Exception:  # noqa: BLE001 — best-effort session close
                    pass
        return {"updated": updated, "missing": missing, "mode": "workbook_api"}
