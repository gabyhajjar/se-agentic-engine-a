"""ZSET-backed delay queue. Entries are JSON-serialized event dicts."""

from __future__ import annotations

import asyncio
import json
import time

import structlog
from redis.asyncio import Redis

from . import metrics
from .config import Settings

log = structlog.get_logger(__name__)


class DelayedQueue:
    def __init__(self, settings: Settings, redis: Redis) -> None:
        self.settings = settings
        self.redis = redis
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def push(self, fields: dict[str, str], run_at_epoch: float) -> None:
        await self.redis.zadd(
            self.settings.DELAYED_QUEUE,
            {json.dumps(fields, sort_keys=True): run_at_epoch},
        )

    async def sweep_once(self) -> int:
        now = time.time()
        # Fetch up to 100 due entries.
        due = await self.redis.zrangebyscore(
            self.settings.DELAYED_QUEUE, 0, now, start=0, num=100
        )
        moved = 0
        for raw in due:
            raw_str = raw.decode() if isinstance(raw, bytes) else raw
            try:
                fields = json.loads(raw_str)
            except json.JSONDecodeError:
                log.warning("delayed_entry_malformed_dropped", raw=raw_str[:200])
                await self.redis.zrem(self.settings.DELAYED_QUEUE, raw)
                continue
            await self.redis.xadd(
                self.settings.WRITEBACK_STREAM,
                fields,
                maxlen=self.settings.REDIS_STREAM_WRITEBACK_MAXLEN,
                approximate=True,
            )
            await self.redis.zrem(self.settings.DELAYED_QUEUE, raw)
            moved += 1

        depth = await self.redis.zcard(self.settings.DELAYED_QUEUE)
        metrics.delayed_queue_depth.set(depth)
        if moved:
            log.info("delayed_sweep_moved", count=moved, remaining=depth)
        return moved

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
        interval = self.settings.DELAYED_SWEEP_INTERVAL_SECONDS
        while not self._stop.is_set():
            try:
                await self.sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("delayed_sweep_failed", error=str(e))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except TimeoutError:
                continue
