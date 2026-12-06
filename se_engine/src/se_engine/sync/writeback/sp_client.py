"""In-process adapter over ``se_engine.sharepoint`` (P1: HTTP hop removed).

Same public surface (``SPClient.append_row`` / ``update_row`` / ``delete_row``)
and local error types, so the processor is untouched; only the transport flips
from an HTTP call to the former sharepoint-gateway to an in-process call into
``se_engine.sharepoint`` (the sole MS Graph caller)."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any, TypeVar

import structlog

from se_engine import sharepoint as sp
from se_engine.sharepoint import (
    AppendRowRequest,
    DeleteRowRequest,
    UpdateRowRequest,
)
from se_engine.sharepoint import AuthError as SPAuthError
from se_engine.sharepoint import InputError as SPInputError
from se_engine.sharepoint import NotFound as SPNotFound
from se_engine.sharepoint import Throttled as SPThrottled
from se_engine.sharepoint import Upstream as SPUpstream

from .config import Settings
from .errors import InputError, NotFound, Throttled, Upstream

log = structlog.get_logger(__name__)

_T = TypeVar("_T")


class SPClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def aclose(self) -> None:
        await sp.reset_facade()

    async def append_row(
        self,
        file_id: str,
        sheet: str,
        row: dict[str, Any],
        request_id: str,
        pk_column: str | None = None,
    ) -> dict[str, Any]:
        resp = await self._guard(
            sp.append_row(
                file_id,
                AppendRowRequest(sheet=sheet, row=row, pk_column=pk_column),
                request_id=request_id,
            )
        )
        return resp.model_dump(exclude_none=True)

    async def update_row(
        self,
        file_id: str,
        sheet: str,
        pk_column: str,
        pk_value: Any,
        changes: dict[str, Any],
        request_id: str,
    ) -> dict[str, Any]:
        resp = await self._guard(
            sp.update_row(
                file_id,
                UpdateRowRequest(
                    sheet=sheet, pk_column=pk_column, pk_value=pk_value, changes=changes
                ),
                request_id=request_id,
            )
        )
        return resp.model_dump(exclude_none=True)

    async def delete_row(
        self, file_id: str, sheet: str, pk_column: str, pk_value: Any, request_id: str
    ) -> dict[str, Any]:
        resp = await self._guard(
            sp.delete_row(
                file_id,
                DeleteRowRequest(sheet=sheet, pk_column=pk_column, pk_value=pk_value),
                request_id=request_id,
            )
        )
        return resp.model_dump(exclude_none=True)

    async def healthz(self) -> bool:
        return await sp.healthz()

    @staticmethod
    async def _guard(coro: Awaitable[_T]) -> _T:
        try:
            return await coro
        except SPThrottled as e:
            raise Throttled(e.retry_after_seconds) from e
        except SPNotFound as e:
            raise NotFound(str(e)) from e
        except SPInputError as e:
            raise InputError(str(e)) from e
        except SPAuthError as e:
            raise Upstream(502, str(e)) from e
        except SPUpstream as e:
            raise Upstream(e.status, e.body) from e
