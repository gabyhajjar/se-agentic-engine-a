"""Pydantic request/response models for the MS Graph client.

Moved verbatim from sharepoint-gateway (P1)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class FileInfo(BaseModel):
    id: str
    name: str
    path: str
    etag: str | None = None
    last_modified: str | None = None
    size: int | None = None


class FilesResponse(BaseModel):
    files: list[FileInfo]


class AppendRowRequest(BaseModel):
    sheet: str = "Sheet1"
    row: dict[str, Any]
    # When set, the append is skipped if a row with this key is already in the
    # sheet: a retried writeback (at-least-once) must not add the row twice.
    pk_column: str | None = None


class UpdateRowRequest(BaseModel):
    sheet: str = "Sheet1"
    pk_column: str
    pk_value: Any
    changes: dict[str, Any]


class SetCellRequest(BaseModel):
    """One cell addressed by worksheet ROW NUMBER (1-based, header = row 1).

    Exists for the ingester's surrogate-PK backfill (P8-1): the target row's PK
    cell is empty, so PK-keyed update_row cannot locate the row.
    """

    sheet: str = "Sheet1"
    row_number: int
    column_header: str
    value: Any
    # Refuse (409) unless the cell is still empty in a non-empty row: the row
    # number comes from an earlier download, and rows may have moved since.
    require_empty: bool = False


class DeleteRowRequest(BaseModel):
    sheet: str = "Sheet1"
    pk_column: str
    pk_value: Any


class AppendRowResponse(BaseModel):
    ok: bool = True
    row_number: int | None = None
    etag: str | None = None
    already_present: bool = False


class WriteRowResponse(BaseModel):
    ok: bool = True
    etag: str | None = None


class AddColumnRequest(BaseModel):
    sheet: str = "Sheet1"
    column_name: str
    fill: str = "sequential_int"  # or "empty" (header only; file-mode, W1)


class AddColumnResponse(BaseModel):
    ok: bool = True
    column_name: str
    rows_filled: int
    etag: str | None = None


class HealthResponse(BaseModel):
    token_age_seconds: int
    graph_reachable: bool
    pause_active: bool
    pause_remaining_seconds: int = 0
