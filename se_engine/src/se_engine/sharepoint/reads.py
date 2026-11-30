"""Read-side Graph operations: list files, get metadata, stream content.

Moved verbatim from sharepoint-gateway (P1)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import structlog

from .client import GraphClient
from .config import Settings
from .schemas import FileInfo

log = structlog.get_logger(__name__)


def _to_file_info(item: dict, root_path: str | None) -> FileInfo:
    parent_ref = item.get("parentReference") or {}
    name = item.get("name") or ""
    parent_path = parent_ref.get("path") or ""
    # parent_path looks like "/drives/.../root:/Shared Documents/Data"
    # strip the "/drives/.../root:" prefix to get just the SharePoint path.
    if ":" in parent_path:
        parent_path = parent_path.split(":", 1)[1]
    full_path = f"{parent_path}/{name}" if parent_path else name

    return FileInfo(
        id=item.get("id", ""),
        name=name,
        path=full_path,
        etag=item.get("eTag"),
        last_modified=item.get("lastModifiedDateTime"),
        size=item.get("size"),
    )


class ReadOps:
    def __init__(self, settings: Settings, client: GraphClient) -> None:
        self.settings = settings
        self.client = client
        self._root_item_id: str | None = None

    async def resolve_root(self) -> str:
        """Resolve SHAREPOINT_ROOT_FOLDER to a drive item id. Cache it.

        ``SHAREPOINT_ROOT_FOLDER`` is relative to the default drive's root (which
        is already inside the document library). Empty / "/" → the drive root
        itself.
        """
        if self._root_item_id is not None:
            return self._root_item_id

        folder = self.settings.SHAREPOINT_ROOT_FOLDER.strip()
        # Graph treats /drive/root:/<path>: as a path inside the library, and
        # /drive/root (no colons) as the library root.
        if folder in ("", "/"):
            path = f"/sites/{self.settings.SHAREPOINT_SITE_ID}/drive/root"
        else:
            if not folder.startswith("/"):
                folder = "/" + folder
            path = (
                f"/sites/{self.settings.SHAREPOINT_SITE_ID}"
                f"/drive/root:{folder}"
            )
        resp = await self.client.request("GET", path, op="sp_resolve_root")
        item = resp.json()
        self._root_item_id = item["id"]
        log.info("sp_root_resolved", item_id=self._root_item_id, folder=folder)
        return self._root_item_id  # type: ignore[return-value]

    async def list_files(self, request_id: str | None = None) -> list[FileInfo]:
        """List .xlsx files under the configured root, recursing one level into
        subfolders. Pagination via @odata.nextLink is honoured."""
        root_id = await self.resolve_root()
        children: list[dict] = await self._list_children(root_id, request_id)

        files: list[FileInfo] = []
        for item in children:
            if "folder" in item:
                sub = await self._list_children(item["id"], request_id)
                children.extend(sub)
                continue
            name = item.get("name") or ""
            if name.lower().endswith(".xlsx"):
                files.append(_to_file_info(item, self.settings.SHAREPOINT_ROOT_FOLDER))
        return files

    async def _list_children(
        self, item_id: str, request_id: str | None
    ) -> list[dict]:
        url = (
            f"/sites/{self.settings.SHAREPOINT_SITE_ID}"
            f"/drive/items/{item_id}/children"
        )
        out: list[dict] = []
        next_url: str | None = url
        while next_url:
            resp = await self.client.request(
                "GET", next_url, op="sp_list_children", request_id=request_id
            )
            payload = resp.json()
            out.extend(payload.get("value", []))
            next_url = payload.get("@odata.nextLink")
        return out

    async def get_metadata(
        self, file_id: str, request_id: str | None = None
    ) -> FileInfo:
        path = (
            f"/sites/{self.settings.SHAREPOINT_SITE_ID}"
            f"/drive/items/{file_id}"
        )
        resp = await self.client.request(
            "GET", path, op="sp_get_metadata", request_id=request_id
        )
        return _to_file_info(resp.json(), self.settings.SHAREPOINT_ROOT_FOLDER)

    async def stream_content(
        self, file_id: str, request_id: str | None = None
    ) -> AsyncIterator[bytes]:
        path = (
            f"/sites/{self.settings.SHAREPOINT_SITE_ID}"
            f"/drive/items/{file_id}/content"
        )
        async for chunk in self.client.stream(
            path, op="sp_get_content", request_id=request_id
        ):
            yield chunk
