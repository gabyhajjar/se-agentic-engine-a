"""Consume ``queue:incoming`` with a consumer group, dispatch to the orchestrator.

Moved verbatim from ``ai_engine.consumer`` (P2.B2): the queue:incoming consume
loop is the ``worker``'s agentic front door (F1), so it lives here in
``se_engine.worker`` next to the supervisor that runs it — not in the ai-engine
shim, which no longer owns any consumer. Logic is unchanged: one consumer group
(``ai-engine``), ``CONSUMER_CONCURRENCY`` reader tasks, ACK after each entry, and
DLQ on an unhandled orchestrator raise (the orchestrator already audits its own
failures before re-raising).

Kill switch: ``features.chat_enabled`` (runtime setting, checked before every
read). Off = the workers PAUSE — no ``xreadgroup``, no ACK — so incoming
messages simply wait in the stream and are consumed when the switch flips back
on. Fail-open: no runtime client, or any settings-store error, means ON.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog
from redis.asyncio import Redis
from redis.exceptions import TimeoutError as RedisTimeoutError

from se_engine import telemetry
from se_engine.config import Settings
from se_engine.orchestrator import Orchestrator

log = structlog.get_logger(__name__)

# How long a paused worker waits before re-checking the kill switch.
PAUSE_RECHECK_SECONDS = 3.0


class OrchestratorConsumer:
    def __init__(
        self,
        settings: Settings,
        redis: Redis,
        orchestrator: Orchestrator,
        consumer_name: str,
        runtime: Any = None,
    ) -> None:
        self.settings = settings
        self.redis = redis
        self.orchestrator = orchestrator
        self.consumer_name = consumer_name
        # Optional RuntimeSettings (kill switch features.chat_enabled).
        self.runtime = runtime
        self._tasks: list[asyncio.Task[None]] = []
        self._stop = asyncio.Event()
        self._slot = asyncio.Semaphore(settings.CONSUMER_CONCURRENCY)

    async def _enabled(self) -> bool:
        """``features.chat_enabled``, failing OPEN (true) on any error — a broken
        settings store must never silence the bot."""
        if self.runtime is None:
            return True
        try:
            return bool(await self.runtime.get("features.chat_enabled"))
        except Exception:
            return True

    async def start(self) -> None:
        await self._ensure_group()
        for i in range(self.settings.CONSUMER_CONCURRENCY):
            self._tasks.append(
                asyncio.create_task(self._worker(f"{self.consumer_name}-{i}"))
            )
        log.info("orchestrator_consumer_started", workers=self.settings.CONSUMER_CONCURRENCY)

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
                name=self.settings.INCOMING_STREAM,
                groupname=self.settings.INCOMING_GROUP,
                id="0",
                mkstream=True,
            )
        except Exception as e:
            if "BUSYGROUP" not in str(e):
                raise

    async def _worker(self, name: str) -> None:
        while not self._stop.is_set():
            if not await self._enabled():
                # Paused: no read, no ACK — messages wait in the stream.
                log.debug("chat_consume_paused")
                try:
                    await asyncio.wait_for(
                        self._stop.wait(), timeout=PAUSE_RECHECK_SECONDS
                    )
                except TimeoutError:
                    pass
                continue
            try:
                resp = await self.redis.xreadgroup(
                    groupname=self.settings.INCOMING_GROUP,
                    consumername=name,
                    streams={self.settings.INCOMING_STREAM: ">"},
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
                    try:
                        # The adapter wrote a `traceparent` into the entry; it
                        # becomes this span's PARENT, so Webex message ->
                        # agent -> reply is ONE trace (explainer §4.2).
                        with telemetry.consume_span(
                            f"process {self.settings.INCOMING_STREAM}",
                            fields,
                            stream=self.settings.INCOMING_STREAM,
                            entry_id=eid,
                        ):
                            await self.orchestrator.handle(fields)
                    except Exception as e:
                        # Orchestrator already audits; if it raises, DLQ.
                        log.exception("orchestrator_unhandled", error=str(e))
                        try:
                            await self.redis.xadd(
                                self.settings.DLQ_INCOMING,
                                {**fields, "error": str(e)},
                                maxlen=self.settings.REDIS_STREAM_DLQ_MAXLEN,
                                approximate=True,
                            )
                        except Exception:
                            pass
                    finally:
                        await self.redis.xack(
                            self.settings.INCOMING_STREAM,
                            self.settings.INCOMING_GROUP,
                            eid,
                        )
