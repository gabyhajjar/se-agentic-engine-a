"""Worker-pool semaphore + token bucket + global Retry-After pause flag.

Moved verbatim from sharepoint-gateway (P1).

R4 GATE (architecture-redesign/03 §4): this limiter is GLOBAL, in-process state —
ONE shared pool semaphore + ONE token bucket enforce a single Graph rate limit.
``facade.get_facade()`` constructs exactly ONE ``GraphLimiter`` per process. When
P2 folds every Graph caller (sync-detector/ingester/writeback) into the single
``worker`` process, that yields exactly one limiter. **TRANSIENT (P1→P2):** until
that fold, each of the three sync caller containers holds its own in-process
limiter, so the Graph rate limit is split across them instead of one global
bucket. To replicate the worker (or to make the limit truly global before P2),
relocate this state to the reserved Redis ``ratelimit:graph:<bucket>`` ZSET
(sliding window) so all callers share one window.
"""

from __future__ import annotations

import asyncio
import time
from types import TracebackType

import structlog

from se_engine import telemetry

from . import metrics

log = structlog.get_logger(__name__)


class _TokenBucket:
    """Simple async token bucket. Refills linearly at rate tokens/sec."""

    def __init__(self, capacity: int, refill_per_second: float) -> None:
        self.capacity = float(capacity)
        self.refill_per_second = refill_per_second
        self._tokens = float(capacity)
        self._last = time.monotonic()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last
        self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_per_second)
        self._last = now

    async def acquire(self) -> None:
        while True:
            async with self._lock:
                self._refill()
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    metrics.bucket_tokens_available.set(self._tokens)
                    return
                # need this much time to accumulate 1 token
                deficit = 1.0 - self._tokens
                wait = deficit / self.refill_per_second if self.refill_per_second > 0 else 1.0
            await asyncio.sleep(min(wait, 1.0))

    def deplete(self) -> None:
        self._tokens = 0.0
        self._last = time.monotonic()
        metrics.bucket_tokens_available.set(0)

    @property
    def tokens(self) -> float:
        return self._tokens


class GraphLimiter:
    """Use as ``async with limiter: ...``. Each enter consumes one bucket token
    after waiting on the semaphore and any active pause."""

    def __init__(self, pool_size: int, per_minute: int) -> None:
        self._sem = asyncio.Semaphore(pool_size)
        self._pool_size = pool_size
        self._waiting = 0
        self._bucket = _TokenBucket(
            capacity=per_minute, refill_per_second=per_minute / 60.0
        )
        self._pause_until: float | None = None
        self._pause_event = asyncio.Event()
        self._pause_event.set()  # not paused

    async def __aenter__(self) -> "GraphLimiter":
        wait_start = time.monotonic()
        paused = self._pause_until is not None
        self._waiting += 1
        metrics.pool_queued.set(self._waiting)
        try:
            await self._sem.acquire()
        finally:
            self._waiting -= 1
            metrics.pool_queued.set(self._waiting)
        metrics.pool_in_flight.set(self._pool_size - self._sem._value)  # type: ignore[attr-defined]

        await self._wait_pause()
        await self._bucket.acquire()
        waited = time.monotonic() - wait_start
        if waited >= 0.05:
            # Time spent queueing for a Graph slot (pool, global 429 pause, token
            # bucket) shows on the span that is waiting — otherwise it reads as
            # unexplained latency before the Graph HTTP span starts.
            telemetry.current_span().add_event(
                "graph.limiter.wait",
                {"se.wait_ms": int(waited * 1000), "se.graph.pause_active": paused},
            )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._sem.release()
        metrics.pool_in_flight.set(self._pool_size - self._sem._value)  # type: ignore[attr-defined]

    async def _wait_pause(self) -> None:
        while True:
            if self._pause_until is None:
                return
            remaining = self._pause_until - time.monotonic()
            if remaining <= 0:
                self._pause_until = None
                self._pause_event.set()
                metrics.pause_active.set(0)
                return
            try:
                await asyncio.wait_for(self._pause_event.wait(), timeout=remaining)
            except TimeoutError:
                continue

    def on_throttled(self, retry_after_seconds: float) -> None:
        """Set or extend the global pause."""
        new_until = time.monotonic() + retry_after_seconds
        if self._pause_until is None or new_until > self._pause_until:
            self._pause_until = new_until
            self._pause_event.clear()
            metrics.pause_active.set(1)
            metrics.throttled_total.inc()
            self._bucket.deplete()
            log.warning("graph_pause_set", retry_after=retry_after_seconds)
            telemetry.current_span().add_event(
                "graph.throttled", {"se.retry_after_s": float(retry_after_seconds)}
            )

    @property
    def pause_remaining_seconds(self) -> int:
        if self._pause_until is None:
            return 0
        rem = self._pause_until - time.monotonic()
        return max(0, int(rem))

    @property
    def pause_active(self) -> bool:
        if self._pause_until is None:
            return False
        return self._pause_until - time.monotonic() > 0

    @property
    def bucket_tokens(self) -> float:
        return self._bucket.tokens
