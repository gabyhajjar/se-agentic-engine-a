"""Tests for GraphLimiter (moved from sharepoint-gateway)."""

from __future__ import annotations

import asyncio
import time

import pytest

from se_engine.sharepoint.limiter import GraphLimiter


@pytest.mark.asyncio
async def test_semaphore_caps_concurrency() -> None:
    lim = GraphLimiter(pool_size=2, per_minute=600)
    in_flight = 0
    peak = 0
    lock = asyncio.Lock()

    async def worker() -> None:
        nonlocal in_flight, peak
        async with lim:
            async with lock:
                in_flight += 1
                peak = max(peak, in_flight)
            await asyncio.sleep(0.05)
            async with lock:
                in_flight -= 1

    await asyncio.gather(*[worker() for _ in range(10)])
    assert peak <= 2


@pytest.mark.asyncio
async def test_bucket_smooths_bursts_once_drained() -> None:
    # Bucket capacity equals per_minute (600 here, refilling at 10/sec). When
    # full it absorbs the burst; once drained, acquires are paced by the refill
    # rate. Drain manually, then time three acquires.
    lim = GraphLimiter(pool_size=10, per_minute=600)
    lim._bucket._tokens = 0.0  # type: ignore[attr-defined]
    start = time.monotonic()
    for _ in range(3):
        async with lim:
            pass
    elapsed = time.monotonic() - start
    assert elapsed >= 0.15  # ≈0.1s per token at 10/sec, three tokens


@pytest.mark.asyncio
async def test_on_throttled_blocks_until_release() -> None:
    lim = GraphLimiter(pool_size=4, per_minute=6000)
    lim.on_throttled(0.4)
    assert lim.pause_active
    start = time.monotonic()
    async with lim:
        pass
    elapsed = time.monotonic() - start
    assert elapsed >= 0.4
    assert not lim.pause_active


@pytest.mark.asyncio
async def test_concurrent_waiters_all_wake_after_pause() -> None:
    lim = GraphLimiter(pool_size=10, per_minute=6000)
    lim.on_throttled(0.3)
    completions: list[float] = []

    async def worker() -> None:
        async with lim:
            completions.append(time.monotonic())

    start = time.monotonic()
    await asyncio.gather(*[worker() for _ in range(5)])
    # All five should land within a small window AFTER the pause expires.
    for c in completions:
        assert c - start >= 0.3
        assert c - start < 1.5
