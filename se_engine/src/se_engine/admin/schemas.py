"""Pydantic models shared across route modules.

Anything that's purely internal to a single route file stays inline there;
this module is for shapes that cross route boundaries (or that the SPA
consumes more than once).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# ────────── tables ──────────

ALLOWED_SQL_TYPES = Literal[
    "TEXT", "BIGINT", "NUMERIC", "BOOLEAN", "DATE", "TIMESTAMPTZ"
]
ALLOWED_STATUSES = Literal["pending", "live", "disabled"]

# A registered internal_name becomes a ``data.<internal_name>`` SQL identifier,
# so it must be a plain identifier — no quotes, whitespace, or other characters
# that could break out of the quoted table reference in
# ``routes.tables.sample_rows``. This mirrors ``se_engine.sync.schema_writer``'s
# ``_IDENT_RE`` (the CREATE-path guard); it is replicated here rather than
# imported because importing schema_writer cold pulls in se_engine.sync.ingester
# and trips a circular import. Keep the two patterns in lockstep.
_INTERNAL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

# Lowercase-slug rule shared by the dictionary surfaces (taxonomies, keys,
# rules): matches routes/taxonomies.py's value guard.
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,62}$")

# Engine (portfolio project) tags additionally allow hyphens: the canonical
# tenant slugs from dictionary/tables/*.yaml are hyphenated
# ("1-pipeline-activities-be", "10-ecosystem-communities", …).
_ENGINE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


class ColumnSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    sql_type: ALLOWED_SQL_TYPES
    nullable: bool = True
    source_header: str


class TableRegistryRow(BaseModel):
    internal_name: str
    sharepoint_file_id: str
    sharepoint_path: str
    sheet_name: str = "Sheet1"
    pk_column: str
    columns: list[ColumnSpec]
    last_seen_etag: str | None = None
    last_synced_at: datetime | None = None
    status: ALLOWED_STATUSES = "pending"
    created_at: datetime | None = None
    confirmed_at: datetime | None = None


class RegisterTableBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    internal_name: str = Field(min_length=1, max_length=48)
    sharepoint_file_id: str = Field(min_length=1)
    sharepoint_path: str = ""
    sheet_name: str = "Sheet1"
    pk_column: str
    columns: list[ColumnSpec]
    create_pk_in_sharepoint: bool = False
    pk_fill: Literal["sequential_int"] = "sequential_int"
    engine: str | None = None  # portfolio tenant tag (optional)

    @field_validator("internal_name")
    @classmethod
    def _check_internal_name(cls, v: str) -> str:
        # Charset guard: internal_name is interpolated into a data.<name> SQL
        # identifier downstream, so reject anything that isn't a plain
        # identifier before it is ever persisted. See _INTERNAL_NAME_RE.
        if not _INTERNAL_NAME_RE.match(v):
            raise ValueError(
                "internal_name must be a plain SQL identifier matching "
                r"^[A-Za-z_][A-Za-z0-9_]{0,62}$"
            )
        return v

    @field_validator("engine")
    @classmethod
    def _check_engine(cls, v: str | None) -> str | None:
        if v is not None and not _ENGINE_SLUG_RE.match(v):
            raise ValueError("engine must be a lowercase slug ([a-z0-9_-], max 63)")
        return v


class EditTableBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pk_column: str | None = None
    sheet_name: str | None = None
    columns: list[ColumnSpec] | None = None


# ────────── table structure editor (W1) ──────────


class SheetColumnSpec(ColumnSpec):
    """Register-shape column plus the optional dictionary rule keys the
    registry ``columns`` JSONB may carry (taxonomy drives sheet dropdowns)."""

    taxonomy: str | None = None
    key: str | None = None
    format: str | None = None
    multi_value: bool | None = None
    ref: str | None = None


class CreateSheetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sharepoint_file_id: str = Field(min_length=1)
    sharepoint_path: str = ""
    sheet_name: str = Field(min_length=1)
    internal_name: str = Field(min_length=1, max_length=48)
    engine: str | None = None
    pk_column: str
    pk_strategy: Literal["natural", "surrogate_seq"] = "natural"
    columns: list[SheetColumnSpec]

    @field_validator("internal_name")
    @classmethod
    def _check_internal_name(cls, v: str) -> str:
        if not _INTERNAL_NAME_RE.match(v):
            raise ValueError(
                "internal_name must be a plain SQL identifier matching "
                r"^[A-Za-z_][A-Za-z0-9_]{0,62}$"
            )
        return v

    @field_validator("engine")
    @classmethod
    def _check_engine(cls, v: str | None) -> str | None:
        if v is not None and not _ENGINE_SLUG_RE.match(v):
            raise ValueError("engine must be a lowercase slug ([a-z0-9_-], max 63)")
        return v


class AddColumnApiBody(BaseModel):
    """POST /api/tables/{name}/columns — add one column to a LIVE table."""

    model_config = ConfigDict(extra="forbid")
    name: str
    sql_type: ALLOWED_SQL_TYPES
    source_header: str
    nullable: bool = True
    taxonomy: str | None = None
    key: str | None = None
    format: str | None = None
    multi_value: bool | None = None
    ref: str | None = None


class EditColumnApiBody(BaseModel):
    """PUT /api/tables/{name}/columns/{col} — rule fields + source_header only.
    ``null`` clears a rule field; absent fields are untouched (model_fields_set).
    sql_type / nullable are deliberately NOT accepted (extra=forbid)."""

    model_config = ConfigDict(extra="forbid")
    taxonomy: str | None = None
    key: str | None = None
    format: str | None = None
    multi_value: bool | None = None
    ref: str | None = None
    source_header: str | None = None


class PatchTableBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str

    @field_validator("engine")
    @classmethod
    def _check_engine(cls, v: str) -> str:
        if not _ENGINE_SLUG_RE.match(v):
            raise ValueError("engine must be a lowercase slug ([a-z0-9_-], max 63)")
        return v


# ────────── identity ──────────


class UserRow(BaseModel):
    id: int
    webex_email: str
    webex_person_id: str | None = None
    display_name: str | None = None
    active: bool
    roles: list[str] = []


class PatchUserBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: bool | None = None
    display_name: str | None = None


class RoleRow(BaseModel):
    name: str
    description: str | None = None


class CreateRoleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    description: str | None = None


class PermissionRow(BaseModel):
    id: int
    role_name: str
    action: str
    resource_pattern: str


class CreatePermissionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role_name: str
    action: Literal["read", "write", "delete", "create", "admin"]
    resource_pattern: str


# ────────── audit ──────────


class AuditEvent(BaseModel):
    id: int
    ts: datetime
    request_id: str
    actor_email: str | None = None
    service: str
    action: str
    resource: str | None = None
    payload: dict[str, Any] | None = None
    result: str
    error: str | None = None


# ────────── chat history ──────────


class ChatThread(BaseModel):
    webex_thread_id: str
    person_email: str
    last_text: str
    last_ts: str
    turn_count: int


class ChatTurn(BaseModel):
    request_id: str
    ts: str
    user_text: str
    bot_markdown: str | None = None
    incoming_id: str
    outgoing_id: str | None = None


class ChatMessagesResponse(BaseModel):
    thread_id: str
    person_email: str
    turns: list[ChatTurn]
    oldest_id: str | None = None
    has_more: bool = False
