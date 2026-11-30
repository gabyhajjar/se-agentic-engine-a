"""Hourly dashboard-TTL sweep (R2).

Deletes expired ephemeral dashboards from ``app.dashboards``. Under the redesign
this maintenance ``DELETE`` moved **out** of the read-only ``dashboard`` render
process (which is now pure ``app_ro`` and cannot ``DELETE``) and **into** the
``worker``, which already holds ``app_rw`` — see
``architecture-redesign/03-topology-and-compose.md`` § R2 and
``architecture/06-operations.md`` § "Cleaning up ephemeral dashboards". The old
``dashboard_sweeper`` role is retired; this is its single replacement.

IMPORT BOUNDARY NOTE: this module issues a raw ``app.dashboards`` maintenance
``DELETE`` via a SQLAlchemy ``text`` clause. That is an ``app.*`` statement (NOT a
``data.*`` / LLM-driven query — those still route exclusively through
``secure_query``), in the same spirit as the already-allow-listed
``orchestrator/sessions.py`` / ``actions/*dashboard*.py`` ``app.*`` builders.
Because ``se_engine/worker/`` is not yet on
``ops/ci/check-import-boundaries.sh`` rule (2)'s allow-list, the ``SWEEP_SQL`` line
below trips that check until ``se_engine/worker/`` (or this file) is added — see
the build summary's allow-list request.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from se_engine.audit import AuditWriter

log = structlog.get_logger(__name__)

# Parameterless maintenance DELETE. Kept as a module constant so tests can assert
# the exact statement the sweeper issues. Mirrors architecture/06-operations.md.
SWEEP_SQL = text(
    "DELETE FROM app.dashboards WHERE persistent = false AND expires_at < now()"
)

DEFAULT_SWEEP_INTERVAL_SECONDS = 3600  # hourly


class DashboardSweeper:
    """Background task that periodically deletes expired ephemeral dashboards.

    ``start()`` is synchronous (spawns the loop task) to match the ``Poller`` /
    ``DelayedQueue`` lifecycle the supervisor already drives; ``stop()`` is async.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker,
        *,
        interval_seconds: int = DEFAULT_SWEEP_INTERVAL_SECONDS,
        audit: AuditWriter | None = None,
        runtime: Any = None,
    ) -> None:
        self.factory = session_factory
        self.interval = interval_seconds
        self.audit = audit
        # Optional RuntimeSettings (kill switch features.dashboard_sweep_enabled).
        self.runtime = runtime
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def _enabled(self) -> bool:
        """``features.dashboard_sweep_enabled``, failing OPEN (true) on any error."""
        if self.runtime is None:
            return True
        try:
            return bool(await self.runtime.get("features.dashboard_sweep_enabled"))
        except Exception:
            return True

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def sweep_once(self) -> int:
        """Run the DELETE once under the worker's ``app_rw`` role. Returns the
        number of rows removed."""
        async with self.factory() as db:
            result = await db.execute(SWEEP_SQL)
            await db.commit()
            deleted = int(result.rowcount or 0)
        if deleted:
            log.info("dashboard_sweep_deleted", rows=deleted)
            if self.audit is not None:
                await self.audit.write(
                    request_id="",
                    action="sweep_dashboards",
                    result="ok",
                    resource="table:app.dashboards",
                    payload={"rows_deleted": deleted},
                )
        return deleted

    async def _loop(self) -> None:
        while not self._stop.is_set():
            if not await self._enabled():
                log.info("dashboard_sweep_skipped_disabled")
            else:
                try:
                    await self.sweep_once()
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # never let a bad sweep kill the loop
                    log.warning("dashboard_sweep_failed", error=str(e))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except TimeoutError:
                continue
