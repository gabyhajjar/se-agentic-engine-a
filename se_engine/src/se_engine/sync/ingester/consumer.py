"""Consume queue:sync with INGESTER_CONCURRENCY workers.

Retry policy:
- Per-event attempt counter in Redis: ``ingester:attempts:<entry_id>``.
- ACK on every terminal result (ok / no_change / skipped / error / aborted).
- On Throttled: increment attempt counter; if < MAX_ATTEMPTS, do NOT ACK (Redis
  redelivers after the consumer-group pending timeout). Otherwise XADD to DLQ
  and ACK.
"""

from __future__ import annotations

import asyncio

import structlog
from redis.asyncio import Redis
from redis.exceptions import TimeoutError as RedisTimeoutError

from se_engine import telemetry
from .config import Settings
from .errors import Throttled
from .pipeline import Pipeline
from .schemas import SyncEvent

log = structlog.get_logger(__name__)


class Consumer:
    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        pipeline: Pipeline,
        consumer_name: str,
    ) -> None:
        self.settings = settings
        self.redis = redis
        self.pipeline = pipeline
        self.consumer_name = consumer_name
        self._tasks: list[asyncio.Task[None]] = []
        self._stop = asyncio.Event()

    async def start(self) -> None:
        await self._ensure_group()
        for i in range(self.settings.INGESTER_CONCURRENCY):
            self._tasks.append(asyncio.create_task(self._worker(f"{self.consumer_name}-{i}")))
        log.info("ingester_started", workers=self.settings.INGESTER_CONCURRENCY)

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
                name=self.settings.SYNC_STREAM,
                groupname=self.settings.SYNC_GROUP,
                id="0",
                mkstream=True,
            )
        except Exception as e:
            if "BUSYGROUP" not in str(e):
                raise

    async def _worker(self, name: str) -> None:
        while not self._stop.is_set():
            try:
                resp = await self.redis.xreadgroup(
                    groupname=self.settings.SYNC_GROUP,
                    consumername=name,
                    streams={self.settings.SYNC_STREAM: ">"},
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
                    fields = {
                        (k.decode() if isinstance(k, bytes) else k):
                        (v.decode() if isinstance(v, bytes) else v)
                        for k, v in raw_fields.items()
                    }
                    with telemetry.consume_span(
                        f"process {self.settings.SYNC_STREAM}",
                        fields,
                        stream=self.settings.SYNC_STREAM,
                        entry_id=eid,
                        link_only=True,
                        se__table=fields.get("internal_name") or None,
                    ):
                        await self._handle(eid, fields)

    async def _handle(self, entry_id: str, fields: dict[str, str]) -> None:
        try:
            event = SyncEvent(
                request_id=fields.get("request_id", ""),
                file_id=fields.get("file_id", ""),
                internal_name=fields.get("internal_name", ""),
                etag=fields.get("etag", ""),
                last_modified=fields.get("last_modified", ""),
                detected_at=fields.get("detected_at", ""),
            )
        except Exception as e:
            log.warning("malformed_event_dropped", entry_id=entry_id, error=str(e))
            await self.redis.xadd(
                self.settings.DLQ_SYNC,
                {**fields, "error": str(e), "attempts": "1"},
                maxlen=self.settings.REDIS_STREAM_DLQ_MAXLEN,
                approximate=True,
            )
            await self.redis.xack(self.settings.SYNC_STREAM, self.settings.SYNC_GROUP, entry_id)
            return

        attempt_key = f"ingester:attempts:{entry_id}"
        try:
            await self.pipeline.process_event(event)
            await self.redis.delete(attempt_key)
            await self.redis.xack(self.settings.SYNC_STREAM, self.settings.SYNC_GROUP, entry_id)
        except Throttled as e:
            attempts = await self.redis.incr(attempt_key)
            await self.redis.expire(attempt_key, 3600)
            if attempts >= self.settings.MAX_ATTEMPTS:
                log.warning("dlq_after_throttle", entry_id=entry_id, attempts=attempts)
                await self.redis.xadd(
                    self.settings.DLQ_SYNC,
                    {**fields, "error": f"throttled x{attempts}", "attempts": str(attempts)},
                    maxlen=self.settings.REDIS_STREAM_DLQ_MAXLEN,
                    approximate=True,
                )
                await self.redis.xack(self.settings.SYNC_STREAM, self.settings.SYNC_GROUP, entry_id)
                await self.redis.delete(attempt_key)
            else:
                log.info("throttled_will_retry", entry_id=entry_id, attempts=attempts, retry_after=e.retry_after_seconds)
                # Do NOT ACK — let the group's pending timeout redeliver.
                await asyncio.sleep(min(e.retry_after_seconds, 30))
        except Exception as e:
            # Any other failure already audited by pipeline; treat as terminal.
            log.exception("event_unhandled", entry_id=entry_id, error=str(e))
            await self.redis.xadd(
                self.settings.DLQ_SYNC,
                {**fields, "error": str(e)[:200], "attempts": "1"},
                maxlen=self.settings.REDIS_STREAM_DLQ_MAXLEN,
                approximate=True,
            )
            await self.redis.xack(self.settings.SYNC_STREAM, self.settings.SYNC_GROUP, entry_id)
            await self.redis.delete(attempt_key)
