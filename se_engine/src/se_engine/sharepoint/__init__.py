"""se_engine.sharepoint — the ONLY caller of Microsoft Graph / SharePoint.

Folded in P1 from the former ``sharepoint-gateway`` HTTP service (the HTTP hop is
removed; callers invoke the module-level functions in-process). It uses ``httpx``
directly — the ``msgraph`` SDK is intentionally not imported, and the import
boundary check (ops/ci/check-import-boundaries.sh, rule 1) enforces that nothing
else imports ``msgraph``.

Public API (module-level functions, backed by a process-wide singleton facade —
R4: one limiter + one Graph token-refresh loop):
- ``get_metadata`` / ``list_files`` / ``stream_content`` (reads)
- ``append_row`` / ``update_row`` / ``delete_row`` / ``add_column`` (writes)
- ``rename_header`` / ``create_sheet`` / ``rewrite_lists`` (structural sheet
  ops, W1 — always file-mode)
- ``healthz`` — in-process token-availability probe
- ``get_facade`` / ``reset_facade`` — singleton lifecycle
- request/response schemas + error types; ``ReadOps`` / ``WriteOps`` /
  ``GraphClient`` / ``GraphLimiter`` / ``TokenManager`` for direct construction.
"""

from __future__ import annotations

from se_engine.sharepoint.client import GraphClient
from se_engine.sharepoint.config import Settings
from se_engine.sharepoint.errors import (
    AuthError,
    GatewayError,
    InputError,
    NotFound,
    Throttled,
    Upstream,
)
from se_engine.sharepoint.facade import (
    add_column,
    append_row,
    create_sheet,
    delete_row,
    ensure_folder,
    get_facade,
    get_metadata,
    healthz,
    list_files,
    list_folder,
    move_item,
    put_content,
    upload_to_path,
    rename_header,
    reset_facade,
    rewrite_lists,
    dropdowns_migrated,
    update_lists_values,
    set_cell,
    stream_content,
    update_row,
)
from se_engine.sharepoint.limiter import GraphLimiter
from se_engine.sharepoint.reads import ReadOps
from se_engine.sharepoint.schemas import (
    AddColumnRequest,
    AddColumnResponse,
    AppendRowRequest,
    AppendRowResponse,
    DeleteRowRequest,
    FileInfo,
    FilesResponse,
    SetCellRequest,
    UpdateRowRequest,
    WriteRowResponse,
)
from se_engine.sharepoint.tokens import REDIS_KEY, TokenManager
from se_engine.sharepoint.writes import WriteOps

__all__ = [
    # facade entry points
    "get_metadata",
    "list_files",
    "stream_content",
    "append_row",
    "update_row",
    "delete_row",
    "add_column",
    "set_cell",
    "rename_header",
    "create_sheet",
    "rewrite_lists",
    "dropdowns_migrated",
    "update_lists_values",
    "healthz",
    "get_facade",
    "reset_facade",
    "list_folder",
    "ensure_folder",
    "move_item",
    "put_content",
    "upload_to_path",
    # building blocks
    "Settings",
    "GraphClient",
    "GraphLimiter",
    "TokenManager",
    "REDIS_KEY",
    "ReadOps",
    "WriteOps",
    # schemas
    "FileInfo",
    "FilesResponse",
    "AppendRowRequest",
    "AppendRowResponse",
    "UpdateRowRequest",
    "DeleteRowRequest",
    "SetCellRequest",
    "AddColumnRequest",
    "AddColumnResponse",
    "WriteRowResponse",
    # errors
    "GatewayError",
    "AuthError",
    "Throttled",
    "NotFound",
    "InputError",
    "Upstream",
]
