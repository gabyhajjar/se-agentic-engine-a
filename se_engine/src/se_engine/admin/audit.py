"""Audit writer with service="admin-portal".

Same shape as ai-engine's PgAuditWriter; queued writes with an in-process
asyncio.Queue + background worker. Drops on overflow (the portal can't
afford to slow request handling because the audit DB is briefly slow).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Protocol

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)

log = structlog.get_logger(__name__)


class AuditWriter(Protocol):
    async def write(
        self,
        *,
        request_id: str,
        action: str,
        result: str,
        actor_email: str | None = None,
        resource: str | None = None,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None: ...

    async def aclose(self) -> None: ...


class PgAuditWriter:
    SERVICE = "admin-portal"

    def __init__(self, dsn: str, max_queue: int = 1000) -> None:
        self._engine: AsyncEngine = create_async_engine(dsn, pool_size=2, max_overflow=2)
        self._Session = async_sessionmaker(self._engine, expire_on_commit=False)
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=max_queue)
        self._worker_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        if self._worker_task is None:
            self._worker_task = asyncio.create_task(self._worker())

    async def write(
        self,
        *,
        request_id: str,
        action: str,
        result: str,
        actor_email: str | None = None,
        resource: str | None = None,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        row = {
            "request_id": request_id,
            "actor_email": actor_email,
            "service": self.SERVICE,
            "action": action,
            "resource": resource,
            "payload": payload or {},
            "result": result,
            "error": error,
        }
        try:
            self._queue.put_nowait(row)
        except asyncio.QueueFull:
            log.warning("audit_queue_full_dropping", action=action)

    async def aclose(self) -> None:
        self._stop_event.set()
        if self._worker_task is not None:
            try:
                await asyncio.wait_for(self._worker_task, timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                self._worker_task.cancel()
        await self._engine.dispose()

    async def _worker(self) -> None:
        while not self._stop_event.is_set() or not self._queue.empty():
            try:
                row = await asyncio.wait_for(self._queue.get(), timeout=0.5)
            except TimeoutError:
                continue
            try:
                await self._insert(row)
            except Exception as e:
                log.error("audit_insert_failed", error=str(e), action=row.get("action"))

    async def _insert(self, row: dict[str, Any]) -> None:
        stmt = text(
            """
            INSERT INTO audit.events
              (request_id, actor_email, service, action, resource, payload, result, error)
            VALUES
              (:request_id, :actor_email, :service, :action, :resource,
               CAST(:payload AS JSONB), :result, :error)
            """
        )
        async with self._Session() as session:
            await session.execute(
                stmt,
                {
                    **row,
                    "service": self.SERVICE,
                    "payload": json.dumps(row["payload"], default=str),
                },
            )
            await session.commit()


class NullAuditWriter:
    async def write(self, **_: Any) -> None:
        return None

    async def aclose(self) -> None:
        return None
