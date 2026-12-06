"""Consume queue:writeback with WRITEBACK_CONCURRENCY workers.

Kill switch: ``features.writeback_enabled`` (runtime setting, checked before
every read). Off = the workers PAUSE — no ``xreadgroup``, no ACK — so writeback
events simply wait in the stream until the switch flips back on. Fail-open: no
runtime client, or any settings-store error, means ON.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import structlog
from redis.asyncio import Redis
from redis.exceptions import TimeoutError as RedisTimeoutError

from se_engine import telemetry
from se_engine.audit import AuditWriter
from se_engine.sync.pending import mark_written
from .config import Settings
from .delayed import DelayedQueue
from .errors import InputError, Throttled, Upstream
from .processor import Processor

log = structlog.get_logger(__name__)

# How long a paused worker waits before re-checking the kill switch.
PAUSE_RECHECK_SECONDS = 3.0


def _decode(raw_fields: dict[Any, Any]) -> dict[str, str]:
    return {
        (k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
        for k, v in raw_fields.items()
    }


class Consumer:
    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        processor: Processor,
        delayed: DelayedQueue,
        audit: AuditWriter,
        consumer_name: str,
        runtime: Any = None,
    ) -> None:
        self.settings = settings
        self.redis = redis
        self.processor = processor
        self.delayed = delayed
        self.audit = audit
        self.consumer_name = consumer_name
        # Optional RuntimeSettings (kill switch features.writeback_enabled).
        self.runtime = runtime
        self._tasks: list[asyncio.Task[None]] = []
        self._stop = asyncio.Event()

    async def _enabled(self) -> bool:
        """``features.writeback_enabled``, failing OPEN (true) on any error."""
        if self.runtime is None:
            return True
        try:
            return bool(await self.runtime.get("features.writeback_enabled"))
        except Exception:
            return True

    async def start(self) -> None:
        await self._ensure_group()
        for i in range(self.settings.WRITEBACK_CONCURRENCY):
            self._tasks.append(asyncio.create_task(self._worker(f"{self.consumer_name}-{i}")))
        log.info("writeback_consumer_started", workers=self.settings.WRITEBACK_CONCURRENCY)

    async def stop(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._tasks.clear()

    async def _ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(
                name=self.settings.WRITEBACK_STREAM,
                groupname=self.settings.WRITEBACK_GROUP,
                id="0",
                mkstream=True,
            )
        except Exception as e:
            if "BUSYGROUP" not in str(e):
                raise

    async def _claim_stale(self, name: str) -> list[tuple[str, dict[str, str]]]:
        """Entries read but never ACKed for WRITEBACK_CLAIM_IDLE_MS: left pending
        by an Upstream error (Redis never redelivers on its own) or held by a
        consumer that no longer exists (a replaced pod). Taken over atomically,
        so two workers never get the same entry."""
        resp = await self.redis.xautoclaim(
            self.settings.WRITEBACK_STREAM,
            self.settings.WRITEBACK_GROUP,
            name,
            min_idle_time=self.settings.WRITEBACK_CLAIM_IDLE_MS,
            start_id="0-0",
            count=10,
        )
        out: list[tuple[str, dict[str, str]]] = []
        for entry_id, raw_fields in (resp[1] if resp and len(resp) > 1 else []):
            eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
            if not raw_fields:  # trimmed from the stream meanwhile: nothing to retry
                await self.redis.xack(
                    self.settings.WRITEBACK_STREAM, self.settings.WRITEBACK_GROUP, eid
                )
                continue
            out.append((eid, _decode(raw_fields)))
        return out

    async def _retry_stale(self, name: str) -> int:
        """Take over stale entries and run them again, as retries."""
        claimed = await self._claim_stale(name)
        for eid, fields in claimed:
            log.info("writeback_reclaimed", entry_id=eid, table=fields.get("table"))
            await self._handle_entry(eid, fields, retry=True)
        return len(claimed)

    async def _worker(self, name: str) -> None:
        next_claim = 0.0
        while not self._stop.is_set():
            if not await self._enabled():
                # Paused: no read, no claim, no ACK — events wait in the stream.
                log.debug("writeback_consume_paused")
                try:
                    await asyncio.wait_for(
                        self._stop.wait(), timeout=PAUSE_RECHECK_SECONDS
                    )
                except TimeoutError:
                    pass
                continue
            if time.monotonic() >= next_claim:
                next_claim = time.monotonic() + self.settings.WRITEBACK_CLAIM_INTERVAL_SECONDS
                try:
                    await self._retry_stale(name)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.warning("xautoclaim_failed", error=str(e))
            try:
                resp = await self.redis.xreadgroup(
                    groupname=self.settings.WRITEBACK_GROUP,
                    consumername=name,
                    streams={self.settings.WRITEBACK_STREAM: ">"},
                    count=1,
                    block=5000,
                )
            except asyncio.CancelledError:
                raise
            except RedisTimeoutError:
                # Idle BLOCK read: no entries within the block window. Normal for a
                # quiet stream — redis-py surfaces the blocking read's own timeout as
                # an error; just re-issue it. A real outage raises ConnectionError,
                # which still hits the warn+backoff branch below.
                log.debug("xreadgroup_idle")
                continue
            except Exception as e:
                log.warning("xreadgroup_failed", error=str(e))
                await asyncio.sleep(1.0)
                continue

            for _stream, entries in resp or []:
                for entry_id, raw_fields in entries:
                    eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
                    await self._handle_entry(eid, _decode(raw_fields))

    async def _handle_entry(self, entry_id: str, fields: dict[str, str], retry: bool = False) -> None:
        # Its own trace, LINKED to the chat turn that queued it: a writeback can
        # wait minutes behind a Graph throttle, which must not stretch the chat
        # trace (explainer §4.2, "a link rather than a parent").
        with telemetry.consume_span(
            f"process {self.settings.WRITEBACK_STREAM}",
            fields,
            stream=self.settings.WRITEBACK_STREAM,
            entry_id=entry_id,
            link_only=True,
            se__table=fields.get("table") or None,
            se__op=fields.get("op") or None,
            enduser__id=fields.get("actor_email") or None,
        ):
            await self._handle_entry_traced(entry_id, fields, retry)

    async def _handle_entry_traced(
        self, entry_id: str, fields: dict[str, str], retry: bool = False
    ) -> None:
        # Per row, not per request: a bulk insert queues one event per row under
        # one request_id, and their retries must not share a counter.
        attempt_key = (
            f"writeback:attempts:{fields.get('request_id', entry_id)}"
            f":{fields.get('table', '')}:{fields.get('pk', entry_id)}"
        )
        try:
            event = self.processor.parse_event(fields)
        except InputError as e:
            log.warning("malformed_event", entry_id=entry_id, error=str(e))
            await self.redis.xadd(
                self.settings.DLQ_WRITEBACK,
                {**fields, "error": str(e)[:200], "attempts": "1"},
                maxlen=self.settings.REDIS_STREAM_DLQ_MAXLEN,
                approximate=True,
            )
            await self.redis.xack(self.settings.WRITEBACK_STREAM, self.settings.WRITEBACK_GROUP, entry_id)
            return

        try:
            await self.processor.process_event(event, retry=retry)
            # Done (written, or skipped/denied/not found, where the workbook's
            # copy stands): the row needs no more protection from the ingester
            # beyond the grace period. A DLQ'd row keeps its mark until replayed
            # or until the mark's age cap; see se_engine/sync/pending.py.
            if fields.get("pk") is not None and event.table:
                try:
                    await mark_written(self.redis, event.table, fields["pk"], fields.get("mark"))
                except Exception as e:  # noqa: BLE001 — the age cap clears it later
                    log.warning("pending_mark_written_failed", table=event.table, error=str(e))
            await self.redis.delete(attempt_key)
            await self.redis.xack(
                self.settings.WRITEBACK_STREAM, self.settings.WRITEBACK_GROUP, entry_id
            )
        except Throttled as e:
            # Defer; do not retry inline.
            delay = max(e.retry_after_seconds, self.settings.MIN_DEFER_SECONDS)
            run_at = time.time() + delay
            await self.delayed.push(fields, run_at)
            await self.audit.write(
                request_id=event.request_id, action="writeback_deferred",
                result="throttled", resource=f"table:{event.table}",
                actor_email=event.actor_email,
                payload={"op": event.op, "retry_after_seconds": e.retry_after_seconds},
            )
            await self.redis.xack(
                self.settings.WRITEBACK_STREAM, self.settings.WRITEBACK_GROUP, entry_id
            )
            log.info(
                "writeback_deferred",
                request_id=event.request_id, delay_seconds=int(delay),
            )
        except Upstream as e:
            attempts = await self.redis.incr(attempt_key)
            await self.redis.expire(attempt_key, 3600)
            if attempts >= self.settings.WRITEBACK_MAX_ATTEMPTS:
                await self.audit.write(
                    request_id=event.request_id, action="writeback_dlq",
                    result="error", resource=f"table:{event.table}",
                    actor_email=event.actor_email,
                    payload={"op": event.op, "attempts": attempts},
                    error=str(e),
                )
                await self.redis.xadd(
                    self.settings.DLQ_WRITEBACK,
                    {**fields, "error": str(e)[:200], "attempts": str(attempts)},
                    maxlen=self.settings.REDIS_STREAM_DLQ_MAXLEN,
                    approximate=True,
                )
                await self.redis.xack(
                    self.settings.WRITEBACK_STREAM, self.settings.WRITEBACK_GROUP, entry_id
                )
                await self.redis.delete(attempt_key)
                log.warning(
                    "writeback_dlq_after_upstream",
                    request_id=event.request_id, attempts=attempts,
                )
            else:
                # Do NOT ACK: the entry stays pending and _claim_stale retries it
                # once it has been idle for WRITEBACK_CLAIM_IDLE_MS.
                log.warning(
                    "writeback_upstream_will_retry",
                    request_id=event.request_id, attempts=attempts, error=str(e),
                )
        except Exception as e:
            # Already audited by processor; ACK to avoid poison-loop.
            log.exception("writeback_unhandled", entry_id=entry_id, error=str(e))
            await self.redis.xadd(
                self.settings.DLQ_WRITEBACK,
                {**fields, "error": str(e)[:200], "attempts": "1"},
                maxlen=self.settings.REDIS_STREAM_DLQ_MAXLEN,
                approximate=True,
            )
            await self.redis.xack(
                self.settings.WRITEBACK_STREAM, self.settings.WRITEBACK_GROUP, entry_id
            )
            await self.redis.delete(attempt_key)
