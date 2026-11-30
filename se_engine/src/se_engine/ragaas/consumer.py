"""``queue:ragaas`` consumer — the worker's tenth role (P8-7 R2.3).

Consumes reference events and drives the :class:`Publisher` decision table.
Reliability model (02-data-model conventions):

- consumer group ``ragaas_publisher`` (mkstream) on ``queue:ragaas``;
- batch reads (``count=50 block=5000``);
- a handler exception dead-letters the entry to ``dlq:queue:ragaas``
  (capped ~10 000, replayable from the portal's Queues screen) and ACKs —
  one bad event never wedges the stream, and nothing is silently lost;
- the rate cap (``ragaas.publish_rate_per_minute``) spaces PUBLISH outcomes;
  deletes/skips are never throttled (right-to-forget beats politeness);
- the ingest kill switch is enforced INSIDE the publisher (invariant 5:
  deletes keep flowing; skipped publishes mark their table re-sync-required)
  — so unlike the signals consumer, this loop never pauses reads.

The RAGaaS client is built lazily on first use: a worker deployed without
``RAGAAS_*`` credentials idles this role with a warning instead of crashing.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Any

import structlog
from redis.exceptions import TimeoutError as RedisTimeoutError

from se_engine import telemetry

from . import loaders, metrics
from .client import RagaasClient, get_client
from .enqueue import DLQ_MAXLEN, DLQ_STREAM, GROUP, STREAM
from .publisher import Publisher, PublishEvent

log = structlog.get_logger(__name__)

READ_COUNT = 50
BLOCK_MS = 5000
LEDGER_POLL_SECONDS = 300.0  # A8: doc-count/stuck-doc gauges from the ledger


class RagaasConsumer:
    """Worker role: consume ``queue:ragaas`` → publish/delete documents."""

    def __init__(
        self,
        session_factory: Any,
        redis: Any,
        audit: Any,
        runtime: Any = None,
        *,
        consumer_name: str = "worker",
        client: RagaasClient | None = None,
    ) -> None:
        self.factory = session_factory
        self.redis = redis
        self.audit = audit
        self.runtime = runtime
        self.consumer_name = consumer_name
        self._client = client
        self._publisher: Publisher | None = None
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._last_publish_ts = 0.0
        self._last_ledger_poll = 0.0

    # ── lifecycle (same shape as the other worker roles) ──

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

    # ── collaborators (lazy, fail-idle) ──

    async def _get_publisher(self) -> Publisher | None:
        if self._publisher is not None:
            return self._publisher
        try:
            client = self._client or await get_client()
        except Exception as e:
            log.warning("ragaas_client_unavailable", error=str(e)[:200])
            return None

        factory = self.factory

        async def load_spec(table: str) -> Any:
            return await loaders.load_spec(factory, table)

        async def load_row(table: str, pk: str) -> Any:
            spec = await loaders.load_spec(factory, table)
            if spec is None:
                return None
            return await loaders.load_row(factory, spec, pk)

        async def gate() -> bool:
            if self.runtime is None:
                return False  # switch defaults OFF; no settings store = closed
            return bool(await self.runtime.get("features.ragaas_ingest_enabled"))

        async def resync(table: str) -> None:
            await loaders.mark_resync(factory, table)

        self._publisher = Publisher(
            client,
            load_spec,
            load_row,
            audit=self._audit_write,
            publish_gate=gate,
            mark_resync=resync,
        )
        return self._publisher

    async def _audit_write(self, **kw: Any) -> None:
        try:
            await self.audit.write(service="worker", **kw)
        except TypeError:
            await self.audit.write(**kw)

    # ── loop ──

    async def _ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(
                name=STREAM, groupname=GROUP, id="0", mkstream=True
            )
        except Exception as e:
            if "BUSYGROUP" not in str(e):
                raise

    async def _loop(self) -> None:
        try:
            await self._ensure_group()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("ragaas_group_create_failed", error=str(e))
        while not self._stop.is_set():
            try:
                await self._maybe_poll_ledger()
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except RedisTimeoutError:
                log.debug("ragaas_xreadgroup_idle")
            except Exception as e:
                log.warning("ragaas_poll_failed", error=str(e))
                if "NOGROUP" in str(e):
                    try:
                        await self._ensure_group()
                    except Exception:
                        pass
                await asyncio.sleep(1.0)

    async def poll_once(self) -> int:
        """One xreadgroup + handle + ACK pass. Returns entries processed."""
        resp = await self.redis.xreadgroup(
            groupname=GROUP,
            consumername=f"{self.consumer_name}-0",
            streams={STREAM: ">"},
            count=READ_COUNT,
            block=BLOCK_MS,
        )
        handled = 0
        for _stream, entries in resp or []:
            handled += await self._handle_batch(entries)
        return handled

    async def _handle_batch(self, entries: list[Any]) -> int:
        publisher = await self._get_publisher()
        ids: list[str] = []
        for entry_id, raw_fields in entries:
            eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
            ids.append(eid)
            fields = {
                (k.decode() if isinstance(k, bytes) else k):
                (v.decode() if isinstance(v, bytes) else v)
                for k, v in raw_fields.items()
            }
            if publisher is None:
                # No client (missing credentials): dead-letter, don't drop.
                await self._dead_letter(fields, "ragaas client unavailable")
                continue
            try:
                event = PublishEvent.model_validate(
                    {
                        "request_id": fields.get("request_id", "ragaas"),
                        "ts": fields.get("ts", ""),
                        "table": fields["table"],
                        "pk": fields["pk"],
                        "op": fields.get("op", "upsert"),
                    }
                )
            except Exception as e:
                log.warning("ragaas_event_malformed", fields=fields, error=str(e)[:160])
                continue  # malformed events are logged and dropped (nothing to retry)
            try:
                with telemetry.consume_span(
                    f"process {STREAM}",
                    fields,
                    stream=STREAM,
                    entry_id=eid,
                    link_only=True,
                    se__table=event.table,
                    se__op=event.op,
                ) as span:
                    outcome = await publisher.handle(event)
                    span.set_attribute("se.ragaas.outcome", str(outcome))
                if outcome == "published":
                    await self._pace_publishes()
                log.info(
                    "ragaas_event_handled",
                    table=event.table, pk=event.pk, outcome=outcome,
                )
            except Exception as e:
                log.exception(
                    "ragaas_event_failed", table=event.table, pk=event.pk,
                    error=str(e)[:200],
                )
                await self._dead_letter(fields, str(e)[:400])
        if ids:
            try:
                await self.redis.xack(STREAM, GROUP, *ids)
            except Exception as e:
                log.warning("ragaas_ack_failed", error=str(e))
        return len(ids)

    async def _dead_letter(self, fields: dict[str, str], error: str) -> None:
        try:
            await self.redis.xadd(
                DLQ_STREAM,
                {**fields, "error": error,
                 "dlq_ts": datetime.now(timezone.utc).isoformat()},
                maxlen=DLQ_MAXLEN,
                approximate=True,
            )
        except Exception as e:
            log.error(
                "ragaas_dlq_failed", error=str(e)[:160],
                original=json.dumps(fields)[:200],
            )

    async def _maybe_poll_ledger(self) -> None:
        """A8: every LEDGER_POLL_SECONDS, mirror the tenant ledger into the
        ragaas_ledger_docs{status} gauges — doc counts + stuck-doc detection
        for the Grafana panel, with zero self-maintained counters."""
        now = time.monotonic()
        if now - self._last_ledger_poll < LEDGER_POLL_SECONDS:
            return
        self._last_ledger_poll = now
        try:
            client = self._client or await get_client()
            docs = await client.ingest_status()
        except Exception as e:
            metrics.ledger_poll_total.labels(result="error").inc()
            log.debug("ragaas_ledger_poll_failed", error=str(e)[:160])
            return
        counts: dict[str, int] = {}
        for d in docs:
            counts[d.status or "unknown"] = counts.get(d.status or "unknown", 0) + 1
        # Zero statuses seen before but absent now, so gauges never go stale.
        seen = getattr(self, "_ledger_statuses_seen", set())
        for status in seen - set(counts):
            metrics.ledger_docs.labels(status=status).set(0)
        for status, n in counts.items():
            metrics.ledger_docs.labels(status=status).set(n)
        self._ledger_statuses_seen = seen | set(counts)
        metrics.ledger_poll_total.labels(result="ok").inc()

    async def _pace_publishes(self) -> None:
        """Space PUBLISH outcomes to ``ragaas.publish_rate_per_minute`` (A6).
        Deletes and skips are never throttled."""
        rate = 60
        if self.runtime is not None:
            try:
                rate = int(await self.runtime.get("ragaas.publish_rate_per_minute"))
            except Exception:
                pass
        min_gap = 60.0 / max(rate, 1)
        now = time.monotonic()
        wait = self._last_publish_ts + min_gap - now
        self._last_publish_ts = max(now, self._last_publish_ts + min_gap)
        if wait > 0:
            await asyncio.sleep(wait)
