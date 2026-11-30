"""In-process adapter over ``se_engine.sharepoint`` (P1: HTTP hop to
sharepoint-gateway removed).

Same public surface (``SPClient`` + ``FileMetadata``) and local error types, so
the poller is untouched; only the transport flips from an HTTP call to the former
sharepoint-gateway to an in-process call into ``se_engine.sharepoint`` (the sole
MS Graph caller)."""

from __future__ import annotations

from dataclasses import dataclass

import structlog

from se_engine import sharepoint as sp
from se_engine.sharepoint import AuthError as SPAuthError
from se_engine.sharepoint import NotFound as SPNotFound
from se_engine.sharepoint import Throttled as SPThrottled
from se_engine.sharepoint import Upstream as SPUpstream

from .config import Settings
from .errors import NotFound, Throttled, Upstream

log = structlog.get_logger(__name__)


@dataclass
class FileMetadata:
    id: str
    name: str
    path: str
    etag: str | None
    last_modified: str | None
    size: int | None


class SPClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def aclose(self) -> None:
        # The Graph facade is a process-wide singleton owned by se_engine.sharepoint;
        # tearing it down on shutdown stops its single token-refresh loop (R4).
        await sp.reset_facade()

    async def get_metadata(
        self, file_id: str, request_id: str | None = None
    ) -> FileMetadata:
        try:
            info = await sp.get_metadata(file_id, request_id=request_id)
        except SPThrottled as e:
            raise Throttled(e.retry_after_seconds) from e
        except SPNotFound as e:
            raise NotFound(str(e)) from e
        except SPAuthError as e:
            raise Upstream(502, str(e)) from e
        except SPUpstream as e:
            raise Upstream(e.status, e.body) from e

        return FileMetadata(
            id=info.id,
            name=info.name,
            path=info.path,
            etag=info.etag,
            last_modified=info.last_modified,
            size=info.size,
        )

    async def healthz(self) -> bool:
        return await sp.healthz()
