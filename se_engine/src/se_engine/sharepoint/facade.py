"""Process-wide singleton facade over the MS Graph client (R4).

In-process callers (sync-detector/ingester/writeback today; the single ``worker``
after P2) import ``se_engine.sharepoint`` and call these module-level functions.
They are backed by ONE ``GraphLimiter`` + ONE Graph ``TokenManager`` refresh loop
per process — see the R4 GATE note in ``limiter.py``.

**TRANSIENT (P1→P2):** because the three sync callers are still separate
containers in P1, each builds its own facade (own limiter + own token loop). That
is the documented, bounded transient state; P2 folds them into one ``worker``
process where this singleton yields exactly one limiter + one token loop. It does
not change test behaviour: tests either inject a stub ``SPClient`` or patch these
module functions, so the real facade is never built under test.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

from redis.asyncio import Redis

from .client import GraphClient
from .config import Settings
from .errors import Upstream
from .limiter import GraphLimiter
from .reads import ReadOps
from .schemas import (
    AddColumnRequest,
    AddColumnResponse,
    AppendRowRequest,
    AppendRowResponse,
    DeleteRowRequest,
    FileInfo,
    SetCellRequest,
    UpdateRowRequest,
    WriteRowResponse,
)
from .tokens import TokenManager
from .writes import WriteOps
from .writes_file import FileWriteOps
from .writes_router import WriteRouter


@dataclass
class _Facade:
    settings: Settings
    redis: Redis
    token_mgr: TokenManager
    limiter: GraphLimiter
    client: GraphClient
    reads: ReadOps
    writes: WriteRouter
    # Structural ops (rename_header / create_sheet / rewrite_lists) have no
    # workbook-API twin — they always run file-mode. Same FileWriteOps
    # instance the router falls back to, so the shared GraphClient (one
    # limiter, one token loop) covers them too.
    file_writes: FileWriteOps


_facade: _Facade | None = None
_lock = asyncio.Lock()


async def get_facade() -> _Facade:
    """Return the process-wide singleton facade, building it on first use.

    R4: constructs exactly ONE GraphLimiter and starts ONE Graph token-refresh
    loop per process.
    """
    global _facade
    if _facade is None:
        async with _lock:
            if _facade is None:
                settings = Settings()  # type: ignore[call-arg]  # values from env
                redis = Redis.from_url(settings.REDIS_URL)
                token_mgr = TokenManager(settings, redis)
                limiter = GraphLimiter(
                    pool_size=settings.GRAPH_POOL_SIZE,
                    per_minute=settings.GRAPH_RATE_LIMIT_PER_MINUTE,
                )
                client = GraphClient(settings, token_mgr, limiter)
                reads = ReadOps(settings, client)
                # C4: workbook-API writes with automatic per-file fallback to
                # whole-file read-modify-write (openpyxl + ETag-conditional PUT)
                # for files the workbook API rejects (FileCorruptTryRepair).
                file_writes = FileWriteOps(settings, client)
                writes = WriteRouter(WriteOps(settings, client), file_writes)
                token_mgr.start_background()
                _facade = _Facade(
                    settings, redis, token_mgr, limiter, client, reads, writes,
                    file_writes,
                )
    return _facade


async def reset_facade() -> None:
    """Tear down the singleton (process shutdown / test isolation)."""
    global _facade
    if _facade is not None:
        await _facade.token_mgr.stop_background()
        await _facade.client.aclose()
        await _facade.redis.aclose()
        _facade = None


# ──────────────────────────────────────────────────────────────────────────
# Public read/write entry points
# ──────────────────────────────────────────────────────────────────────────


async def get_metadata(file_id: str, request_id: str | None = None) -> FileInfo:
    return await (await get_facade()).reads.get_metadata(file_id, request_id=request_id)


async def list_files(request_id: str | None = None) -> list[FileInfo]:
    return await (await get_facade()).reads.list_files(request_id=request_id)


async def stream_content(
    file_id: str, request_id: str | None = None
) -> AsyncIterator[bytes]:
    facade = await get_facade()
    async for chunk in facade.reads.stream_content(file_id, request_id=request_id):
        yield chunk


async def append_row(
    file_id: str, req: AppendRowRequest, request_id: str | None = None
) -> AppendRowResponse:
    return await (await get_facade()).writes.append_row(file_id, req, request_id=request_id)


async def update_row(
    file_id: str, req: UpdateRowRequest, request_id: str | None = None
) -> WriteRowResponse:
    return await (await get_facade()).writes.update_row(file_id, req, request_id=request_id)


async def delete_row(
    file_id: str, req: DeleteRowRequest, request_id: str | None = None
) -> WriteRowResponse:
    return await (await get_facade()).writes.delete_row(file_id, req, request_id=request_id)


async def add_column(
    file_id: str, req: AddColumnRequest, request_id: str | None = None
) -> AddColumnResponse:
    # req.fill passes through: "sequential_int" (registration surrogate key)
    # or "empty" (W1 column-add — header cell only, file-mode).
    return await (await get_facade()).writes.add_column(file_id, req, request_id=request_id)


# ── structural sheet ops (W1) — file-mode only, no workbook-API twin ──


async def rename_header(
    file_id: str,
    sheet: str,
    old_header: str,
    new_header: str,
    request_id: str | None = None,
) -> WriteRowResponse:
    return await (await get_facade()).file_writes.rename_header(
        file_id, sheet, old_header, new_header, request_id=request_id
    )


async def create_sheet(
    file_id: str,
    sheet_name: str,
    headers: list[str],
    dropdowns: dict[str, str] | None = None,
    lists: dict[str, list[str]] | None = None,
    tab_color: str | None = None,
    request_id: str | None = None,
) -> WriteRowResponse:
    return await (await get_facade()).file_writes.create_sheet(
        file_id, sheet_name, headers,
        dropdowns=dropdowns, lists=lists, tab_color=tab_color,
        request_id=request_id,
    )


async def rewrite_lists(
    file_id: str,
    taxonomies: dict[str, list[str]],
    dropdowns: dict[str, dict[str, str]] | None = None,
    request_id: str | None = None,
) -> dict:
    return await (await get_facade()).file_writes.rewrite_lists(
        file_id, taxonomies, dropdowns=dropdowns, request_id=request_id
    )


async def dropdowns_migrated(
    file_id: str, taxonomies: set[str] | list[str], request_id: str | None = None
) -> bool:
    return await (await get_facade()).file_writes.dropdowns_migrated(
        file_id, taxonomies, request_id=request_id
    )


async def update_lists_values(
    file_id: str,
    taxonomies: dict[str, list[str]],
    request_id: str | None = None,
) -> dict:
    """Lock-safe ``_Lists`` refresh via the workbook API (co-authoring). Routes
    to WriteOps through the WriteRouter's attribute passthrough."""
    return await (await get_facade()).writes.update_lists_values(
        file_id, taxonomies, request_id=request_id
    )


async def set_cell(
    file_id: str, req: SetCellRequest, request_id: str | None = None
) -> WriteRowResponse:
    return await (await get_facade()).writes.set_cell(file_id, req, request_id=request_id)


# ── drive-item helpers (importer P8-3: drop-folder listing + archival) ──


async def list_folder(path: str, request_id: str | None = None) -> list[dict]:
    """Children of a folder path (relative to the drive root). Raw dicts:
    ``{id, name, etag, last_modified}``. NotFound if the folder is absent."""
    f = await get_facade()
    clean = path.strip("/")
    resp = await f.client.request(
        "GET",
        f"/sites/{f.settings.SHAREPOINT_SITE_ID}/drive/root:/{clean}:/children"
        "?$select=id,name,eTag,lastModifiedDateTime,folder",
        op="sp_list_folder", request_id=request_id,
    )
    return [
        {"id": c["id"], "name": c["name"], "etag": c.get("eTag"),
         "last_modified": c.get("lastModifiedDateTime"),
         "is_folder": "folder" in c}
        for c in resp.json().get("value", [])
    ]


async def ensure_folder(path: str, request_id: str | None = None) -> None:
    """Create the folder (last segment) under its parent; no-op if it exists."""
    f = await get_facade()
    clean = path.strip("/")
    parent, _, name = clean.rpartition("/")
    parent_ref = f"root:/{parent}:" if parent else "root"
    try:
        await f.client.request(
            "POST",
            f"/sites/{f.settings.SHAREPOINT_SITE_ID}/drive/{parent_ref}/children",
            op="sp_ensure_folder", request_id=request_id,
            json={"name": name, "folder": {},
                  "@microsoft.graph.conflictBehavior": "fail"},
        )
    except Upstream as e:
        if e.status != 409:  # already exists
            raise


async def put_content(
    file_id: str, data: bytes, request_id: str | None = None
) -> str | None:
    """Replace a drive item's whole content (unconditional PUT — the demo
    workbook reset intentionally overwrites whatever is there). Returns the
    new eTag, which the detector will see as a change and re-ingest."""
    f = await get_facade()
    resp = await f.client.request(
        "PUT",
        f"/sites/{f.settings.SHAREPOINT_SITE_ID}/drive/items/{file_id}/content",
        op="sp_put_content", content=data, request_id=request_id,
        headers_extra={
            "Content-Type": (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )
        },
    )
    body = resp.json() if resp.content else {}
    return body.get("eTag") or resp.headers.get("ETag")


async def upload_to_path(
    path: str, data: bytes, request_id: str | None = None
) -> dict:
    """PUT content at a drive path (creates the item, replaces on conflict).
    Returns the Graph item dict."""
    f = await get_facade()
    clean = path.strip("/")
    resp = await f.client.request(
        "PUT",
        f"/sites/{f.settings.SHAREPOINT_SITE_ID}/drive/root:/{clean}:/content",
        op="sp_upload_path", content=data, request_id=request_id,
        headers_extra={
            "Content-Type": (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )
        },
    )
    return resp.json() if resp.content else {}


async def move_item(
    item_id: str, new_parent_path: str, request_id: str | None = None
) -> None:
    """Move a drive item into another folder (replace on name conflict)."""
    f = await get_facade()
    clean = new_parent_path.strip("/")
    await f.client.request(
        "PATCH",
        f"/sites/{f.settings.SHAREPOINT_SITE_ID}/drive/items/{item_id}",
        op="sp_move_item", request_id=request_id,
        json={"parentReference": {"path": f"/drive/root:/{clean}"},
              "@microsoft.graph.conflictBehavior": "replace"},
    )


async def healthz() -> bool:
    """In-process health: can we obtain a Graph token (cached or fresh)?

    Mirrors the old gateway's /healthz token check. Never raises."""
    try:
        facade = await get_facade()
        await facade.token_mgr.get()
        return True
    except Exception:
        return False
