"""In-process adapter over ``se_engine.sharepoint`` (P1: HTTP hop removed).

Streaming download into memory (workbooks are small). Same public surface
(``SPClient.download`` returning bytes) and local error types, so the pipeline is
untouched."""

from __future__ import annotations

import io

import structlog

from se_engine import sharepoint as sp
from se_engine.sharepoint import AuthError as SPAuthError
from se_engine.sharepoint import NotFound as SPNotFound
from se_engine.sharepoint import Throttled as SPThrottled
from se_engine.sharepoint import Upstream as SPUpstream

from .config import Settings
from .errors import NotFound, Throttled, Upstream

log = structlog.get_logger(__name__)


class SPClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def aclose(self) -> None:
        await sp.reset_facade()

    async def download(self, file_id: str, request_id: str | None = None) -> bytes:
        buf = io.BytesIO()
        try:
            async for chunk in sp.stream_content(file_id, request_id=request_id):
                buf.write(chunk)
        except SPThrottled as e:
            raise Throttled(e.retry_after_seconds) from e
        except SPNotFound as e:
            raise NotFound(str(e)) from e
        except SPAuthError as e:
            raise Upstream(502, str(e)) from e
        except SPUpstream as e:
            raise Upstream(e.status, e.body) from e
        return buf.getvalue()

    async def set_cell(
        self,
        file_id: str,
        sheet: str,
        row_number: int,
        column_header: str,
        value: object,
        request_id: str | None = None,
    ) -> None:
        """Surrogate-PK backfill (P8-1): write one cell addressed by sheet row."""
        try:
            await sp.set_cell(
                file_id,
                sp.SetCellRequest(
                    sheet=sheet,
                    row_number=row_number,
                    column_header=column_header,
                    value=value,
                    require_empty=True,  # rows may have moved since our download
                ),
                request_id=request_id,
            )
        except SPThrottled as e:
            raise Throttled(e.retry_after_seconds) from e
        except SPNotFound as e:
            raise NotFound(str(e)) from e
        except SPAuthError as e:
            raise Upstream(502, str(e)) from e
        except SPUpstream as e:
            raise Upstream(e.status, e.body) from e

    async def healthz(self) -> bool:
        return await sp.healthz()
