"""Route each write to the Graph workbook API or the file-level fallback (C4).

The workbook API is preferred (fine-grained, no whole-file churn), but it
rejects openpyxl-authored files with ``501 FileCorruptTryRepair``. On the first
such rejection for a file, the router flips that file into **file mode** for
the process lifetime and replays the operation through
:class:`~se_engine.sharepoint.writes_file.FileWriteOps` — callers never see the
rejection. Excel-authored files stay on the workbook API.
"""

from __future__ import annotations

from typing import Any

import structlog

from se_engine import telemetry

from .errors import Upstream
from .writes import WriteOps
from .writes_file import FileWriteOps

log = structlog.get_logger(__name__)

_FALLBACK_OPS = {"append_row", "update_row", "delete_row", "add_column", "set_cell"}


def _is_wbapi_reject(e: Exception) -> bool:
    return (
        isinstance(e, Upstream)
        and e.status == 501
        and "FileCorruptTryRepair" in (getattr(e, "body", "") or "")
    )


class WriteRouter:
    """Same public surface as WriteOps; adds the per-file fallback."""

    def __init__(self, api: WriteOps, file_ops: FileWriteOps) -> None:
        self._api = api
        self._file = file_ops
        self._file_mode: set[str] = set()

    def __getattr__(self, name: str) -> Any:
        # Non-write helpers (e.g. _invalidate) pass straight through.
        if name not in _FALLBACK_OPS:
            return getattr(self._api, name)

        async def routed(file_id: str, req: Any, request_id: str | None = None) -> Any:
            with telemetry.tracer.start_as_current_span(
                f"sharepoint.write {name}",
                attributes={"se.sharepoint.op": name, "se.sharepoint.file_id": file_id},
            ) as span:
                return await _routed(file_id, req, request_id, span)

        async def _routed(
            file_id: str, req: Any, request_id: str | None, span: telemetry.Span
        ) -> Any:
            # add_column with fill="empty" is a STRUCTURAL op (W1 column-add):
            # the workbook API path only implements the sequential_int
            # registration fill, so route empty fills straight to file mode
            # like the other structural ops (create_sheet, rename_header).
            if name == "add_column" and getattr(req, "fill", None) == "empty":
                span.set_attribute("se.write_mode", "file")
                return await self._file.add_column(file_id, req, request_id=request_id)
            if file_id in self._file_mode:
                span.set_attribute("se.write_mode", "file (cached)")
                return await getattr(self._file, name)(
                    file_id, req, request_id=request_id
                )
            try:
                span.set_attribute("se.write_mode", "workbook_api")
                return await getattr(self._api, name)(
                    file_id, req, request_id=request_id
                )
            except Upstream as e:
                if not _is_wbapi_reject(e):
                    raise
                self._file_mode.add(file_id)
                # Graph's workbook API refuses openpyxl-authored files (501
                # FileCorruptTryRepair); the fallback downloads, edits and PUTs
                # the whole file. Visible in the trace as this event + the
                # extra GET/PUT spans that follow.
                span.add_event("workbook_api_rejected", {"http.response.status_code": 501})
                span.set_attribute("se.write_mode", "file (fallback)")
                log.info(
                    "workbook_api_rejected_file_mode_fallback",
                    file_id=file_id, op=name,
                )
                return await getattr(self._file, name)(
                    file_id, req, request_id=request_id
                )

        return routed
