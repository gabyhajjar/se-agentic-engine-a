"""Polling loop. Cron-via-sleep; no separate scheduler."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import structlog
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from ulid import ULID

from se_engine import telemetry
from se_engine.audit import AuditWriter

from . import metrics
from .config import Settings
from .errors import NotFound, Throttled, Upstream
from .sp_client import SPClient

log = structlog.get_logger(__name__)


@dataclass
class RegistryRow:
    internal_name: str
    sharepoint_file_id: str
    last_seen_etag: str | None


@dataclass
class PollReport:
    started_at: str
    duration_seconds: float
    tables_polled: int = 0
    changes_emitted: int = 0
    throttled: int = 0
    errors: int = 0
    disabled: int = 0
    per_table: list[dict] = field(default_factory=list)


class Poller:
    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        session_factory: async_sessionmaker,
        sp: SPClient,
        audit: AuditWriter,
        runtime: Any = None,
    ) -> None:
        self.settings = settings
        self.redis = redis
        self.factory = session_factory
        self.sp = sp
        self.audit = audit
        # Optional RuntimeSettings (P8-10): when present, the poll interval is a
        # hot-reloadable runtime setting read fresh each cycle.
        self._runtime = runtime
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._no_change_counter = 0

    # ────────── lifecycle ──────────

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

    async def _loop(self) -> None:
        # Initial small delay so dependencies have time to come up.
        await asyncio.sleep(2.0)
        while not self._stop.is_set():
            await self._cycle()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=await self._interval())
            except TimeoutError:
                continue

    async def _cycle(self) -> None:
        """One scheduled cycle: skipped entirely when ``features.sync_enabled``
        is off (the loop still sleeps its interval and re-checks next cycle)."""
        if not await self._sync_enabled():
            log.info("poll_cycle_skipped_disabled")
            return
        try:
            await self.run_once()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("poller_cycle_unhandled", error=str(e))

    async def _sync_enabled(self) -> bool:
        """``features.sync_enabled`` kill switch for the CRON loop only, failing
        OPEN (true) on any error. ``run_once`` itself never checks it — manual
        poll-now / reingest bypass the pause by design."""
        if self._runtime is None:
            return True
        try:
            return bool(await self._runtime.get("features.sync_enabled"))
        except Exception:
            return True

    async def _interval(self) -> float:
        """Poll interval: runtime setting when wired (hot), env baseline otherwise."""
        if self._runtime is not None:
            try:
                return float(await self._runtime.get("sync.poll_interval_seconds"))
            except Exception as e:
                log.warning(
                    "runtime_setting_lookup_failed",
                    key="sync.poll_interval_seconds", error=str(e),
                )
        return float(self.settings.POLL_INTERVAL_SECONDS)

    # ────────── one cycle ──────────

    async def run_once(self, internal_name: str | None = None) -> PollReport:
        """Poll every live table (or just ``internal_name``) once.

        Deliberately NOT gated on ``features.sync_enabled`` — that switch only
        pauses the scheduled loop (``_cycle``). Manual triggers (the portal's
        poll-now / reingest via ``/internal/sync/*``) call this directly and
        therefore bypass the pause by design.
        """
        with telemetry.root_span("sync.poll", se__table=internal_name) as span:
            report = await self._run_once_traced(internal_name)
            span.set_attribute("se.sync.tables_polled", report.tables_polled)
            span.set_attribute("se.sync.changes", report.changes_emitted)
            span.set_attribute("se.sync.throttled", report.throttled)
            span.set_attribute("se.sync.errors", report.errors)
            return report

    async def _run_once_traced(self, internal_name: str | None) -> PollReport:
        start = time.perf_counter()
        report = PollReport(started_at=datetime.now(timezone.utc).isoformat(), duration_seconds=0)
        metrics.last_poll_ts.set(time.time())

        rows = await self._load_live(internal_name)
        metrics.active_tables.set(len(rows))

        # One metadata call per WORKBOOK per cycle, shared by the tables in it
        # (several tables often live in one file): each table still compares
        # its own last_seen_etag and gets its own sync event.
        per_file: dict[str, Any] = {}
        for row in rows:
            entry_result = await self._poll_one(row, per_file)
            report.tables_polled += 1
            report.per_table.append(entry_result)
            if entry_result["result"] == "change":
                report.changes_emitted += 1
            elif entry_result["result"] == "throttled":
                report.throttled += 1
            elif entry_result["result"] == "error":
                report.errors += 1
            elif entry_result["result"] == "disabled":
                report.disabled += 1

        report.duration_seconds = time.perf_counter() - start
        metrics.poll_duration_seconds.observe(report.duration_seconds)
        log.info(
            "poll_cycle_done",
            tables=report.tables_polled,
            changes=report.changes_emitted,
            throttled=report.throttled,
            errors=report.errors,
            disabled=report.disabled,
            duration_ms=int(report.duration_seconds * 1000),
        )
        return report

    async def _load_live(self, internal_name: str | None) -> list[RegistryRow]:
        async with self.factory() as db:
            if internal_name:
                stmt = text(
                    "SELECT internal_name, sharepoint_file_id, last_seen_etag "
                    "FROM app.table_registry "
                    "WHERE status='live' AND internal_name=:n"
                )
                res = await db.execute(stmt, {"n": internal_name})
            else:
                stmt = text(
                    "SELECT internal_name, sharepoint_file_id, last_seen_etag "
                    "FROM app.table_registry WHERE status='live'"
                )
                res = await db.execute(stmt)
            return [
                RegistryRow(r.internal_name, r.sharepoint_file_id, r.last_seen_etag)
                for r in res.all()
            ]

    async def _metadata(self, file_id: str, request_id: str, per_file: dict[str, Any]) -> Any:
        if file_id not in per_file:
            try:
                per_file[file_id] = await self.sp.get_metadata(file_id, request_id=request_id)
            except (Throttled, NotFound, Upstream) as e:
                per_file[file_id] = e  # the other tables in this file get the same answer
        got = per_file[file_id]
        if isinstance(got, Exception):
            raise got
        return got

    async def _poll_one(self, row: RegistryRow, per_file: dict[str, Any] | None = None) -> dict:
        request_id = str(ULID())
        resource = f"table:{row.internal_name}"
        try:
            meta = await self._metadata(
                row.sharepoint_file_id, request_id, per_file if per_file is not None else {}
            )
        except Throttled as e:
            metrics.polls_total.labels(result="throttled").inc()
            await self.audit.write(
                request_id=request_id, action="sync_poll_error",
                result="throttled", resource=resource,
                payload={"retry_after_seconds": e.retry_after_seconds},
                error=str(e),
            )
            return {"table": row.internal_name, "result": "throttled"}
        except NotFound:
            metrics.polls_total.labels(result="error").inc()
            await self._disable_table(row.internal_name)
            await self.audit.write(
                request_id=request_id, action="sync_poll_error",
                result="error", resource=resource,
                payload={"reason": "file_not_found", "auto_disabled": True},
                error="404 from sharepoint-gateway; marked disabled",
            )
            log.warning("table_disabled_file_404", table=row.internal_name)
            return {"table": row.internal_name, "result": "disabled"}
        except Upstream as e:
            metrics.polls_total.labels(result="error").inc()
            await self.audit.write(
                request_id=request_id, action="sync_poll_error",
                result="error", resource=resource, error=str(e),
            )
            return {"table": row.internal_name, "result": "error"}

        if meta.etag and meta.etag == row.last_seen_etag:
            metrics.polls_total.labels(result="ok").inc()
            self._no_change_counter += 1
            if self._no_change_counter % self.settings.NO_CHANGE_AUDIT_SAMPLE_EVERY == 0:
                await self.audit.write(
                    request_id=request_id, action="sync_no_change",
                    result="ok", resource=resource,
                    payload={"etag": meta.etag},
                )
            return {"table": row.internal_name, "result": "no_change"}

        # Change detected → XADD.
        await self.redis.xadd(
            self.settings.SYNC_STREAM,
            telemetry.with_trace_context({
                "request_id": request_id,
                "file_id": row.sharepoint_file_id,
                "internal_name": row.internal_name,
                "etag": meta.etag or "",
                "last_modified": meta.last_modified or "",
                "detected_at": datetime.now(timezone.utc).isoformat(),
            }),
            maxlen=self.settings.REDIS_STREAM_SYNC_MAXLEN,
            approximate=True,
        )
        metrics.polls_total.labels(result="ok").inc()
        metrics.changes_detected_total.labels(table=row.internal_name).inc()
        await self.audit.write(
            request_id=request_id, action="sync_change_detected",
            result="ok", resource=resource,
            payload={
                "etag_before": row.last_seen_etag,
                "etag_after": meta.etag,
                "last_modified": meta.last_modified,
            },
        )
        log.info(
            "change_detected", table=row.internal_name,
            etag_before=row.last_seen_etag, etag_after=meta.etag,
        )
        return {"table": row.internal_name, "result": "change"}

    async def _disable_table(self, internal_name: str) -> None:
        async with self.factory() as db:
            await db.execute(
                text(
                    "UPDATE app.table_registry SET status='disabled' "
                    "WHERE internal_name=:n"
                ),
                {"n": internal_name},
            )
            await db.commit()
