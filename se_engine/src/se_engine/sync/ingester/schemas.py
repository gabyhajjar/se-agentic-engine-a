"""Internal dataclasses — kept separate from sql_type enum logic."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class ColumnSpec:
    name: str
    sql_type: str
    nullable: bool
    source_header: str


@dataclass
class TableRegistryEntry:
    id: int
    internal_name: str
    pk_column: str
    columns: list[ColumnSpec]
    sharepoint_file_id: str
    sharepoint_path: str
    sheet_name: str
    last_seen_etag: str | None
    last_synced_at: datetime | None
    status: str
    pk_strategy: str = "natural"  # 'natural' | 'surrogate_seq' (P8-1 backfill)


@dataclass
class ParsedRow:
    source_row: int
    raw_values: dict[str, Any]


@dataclass
class RowError:
    source_row: int
    column: str
    value_repr: str
    message: str


@dataclass
class CoercedRow:
    source_row: int
    values: dict[str, Any]
    row_hash: str = ""


@dataclass
class SyncEvent:
    request_id: str
    file_id: str
    internal_name: str
    etag: str
    last_modified: str
    detected_at: str


@dataclass
class ProcessResult:
    table: str
    result: str  # ok | no_change | skipped | aborted | error | throttled
    rows_added: int = 0
    rows_changed: int = 0
    rows_removed: int = 0
    rows_error: int = 0
    rows_quarantined: int = 0   # dictionary violations (P8-1)
    rows_pk_assigned: int = 0   # surrogate PKs backfilled (P8-1)
    etag: str | None = None
    error: str | None = None
    row_errors: list[RowError] = field(default_factory=list)
