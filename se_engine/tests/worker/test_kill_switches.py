"""Per-workflow kill switches (features.*): a switched-off role PAUSES (consumers
stop reading their stream — no xreadgroup, no ACK — so entries wait; the poller
and sweeper skip their cycle) and every reader FAILS OPEN — a missing runtime
client or a broken settings store means ON.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from se_engine.sync.detector.poller import Poller
from se_engine.sync.writeback.config import Settings as WritebackSettings
from se_engine.sync.writeback.consumer import Consumer as WritebackConsumer
from se_engine.worker.orchestrator_consumer import OrchestratorConsumer
from se_engine.worker.sweep import DashboardSweeper

from .conftest import DUMMY_DSN, make_worker_settings


class FakeRuntime:
    """RuntimeSettings stand-in: canned flags, everything else enabled;
    ``boom=True`` simulates a broken settings store (every get raises)."""

    def __init__(self, flags: dict[str, bool] | None = None, boom: bool = False) -> None:
        self.flags = flags or {}
        self.boom = boom

    async def get(self, key: str) -> bool:
        if self.boom:
            raise RuntimeError("settings store down")
        return self.flags.get(key, True)


class RecordingRedis:
    """Records xreadgroup calls; optionally flips a stop event on first read so
    an enabled consumer loop exits after exactly one read."""

    def __init__(self, stop_after_read: asyncio.Event | None = None) -> None:
        self.xreadgroup_calls: list[dict[str, Any]] = []
        self._stop_after_read = stop_after_read

    async def xreadgroup(self, **kwargs: Any) -> list[Any]:
        self.xreadgroup_calls.append(kwargs)
        if self._stop_after_read is not None:
            self._stop_after_read.set()
        return []

    async def xgroup_create(self, **kwargs: Any) -> None:
        return None


async def _run_worker_briefly(consumer: Any, worker: Any) -> None:
    """Run one consumer worker loop, give it a beat, then stop it."""
    task = asyncio.create_task(worker)
    await asyncio.sleep(0.05)
    consumer._stop.set()
    await asyncio.wait_for(task, timeout=2.0)


# ── features.chat_enabled — OrchestratorConsumer ─────────────────────────────


async def test_paused_chat_consumer_never_reads_the_stream() -> None:
    redis = RecordingRedis()
    consumer = OrchestratorConsumer(
        make_worker_settings(), redis, orchestrator=None,  # type: ignore[arg-type]
        consumer_name="t",
        runtime=FakeRuntime({"features.chat_enabled": False}),
    )
    await _run_worker_briefly(consumer, consumer._worker("t-0"))
    # Pause semantics: no read, no ACK — messages wait in the stream.
    assert redis.xreadgroup_calls == []


@pytest.mark.parametrize("runtime", [None, FakeRuntime(boom=True)])
async def test_chat_consumer_fails_open(runtime: Any) -> None:
    consumer = OrchestratorConsumer(
        make_worker_settings(), None, orchestrator=None,  # type: ignore[arg-type]
        consumer_name="t", runtime=runtime,
    )
    redis = RecordingRedis(stop_after_read=consumer._stop)
    consumer.redis = redis  # type: ignore[assignment]
    await asyncio.wait_for(consumer._worker("t-0"), timeout=2.0)
    assert len(redis.xreadgroup_calls) == 1


# ── features.writeback_enabled — writeback Consumer ──────────────────────────


def _writeback_consumer(redis: Any, runtime: Any) -> WritebackConsumer:
    return WritebackConsumer(
        WritebackSettings(POSTGRES_DSN=DUMMY_DSN),
        redis,
        processor=None,  # type: ignore[arg-type]
        delayed=None,  # type: ignore[arg-type]
        audit=None,  # type: ignore[arg-type]
        consumer_name="t",
        runtime=runtime,
    )


async def test_paused_writeback_consumer_never_reads_the_stream() -> None:
    redis = RecordingRedis()
    consumer = _writeback_consumer(
        redis, FakeRuntime({"features.writeback_enabled": False})
    )
    await _run_worker_briefly(consumer, consumer._worker("t-0"))
    assert redis.xreadgroup_calls == []


@pytest.mark.parametrize("runtime", [None, FakeRuntime(boom=True)])
async def test_writeback_consumer_fails_open(runtime: Any) -> None:
    consumer = _writeback_consumer(None, runtime)
    redis = RecordingRedis(stop_after_read=consumer._stop)
    consumer.redis = redis  # type: ignore[assignment]
    await asyncio.wait_for(consumer._worker("t-0"), timeout=2.0)
    assert len(redis.xreadgroup_calls) == 1


# ── features.sync_enabled — detector Poller (scheduled cycle only) ───────────


def _poller(runtime: Any) -> Poller:
    return Poller(
        SimpleNamespace(),  # type: ignore[arg-type]  # settings unused by _cycle
        redis=None,  # type: ignore[arg-type]
        session_factory=None,  # type: ignore[arg-type]
        sp=None,  # type: ignore[arg-type]
        audit=None,  # type: ignore[arg-type]
        runtime=runtime,
    )


async def test_poller_cycle_skips_run_once_when_sync_disabled() -> None:
    poller = _poller(FakeRuntime({"features.sync_enabled": False}))
    calls: list[Any] = []

    async def fake_run_once(internal_name: Any = None) -> None:
        calls.append(internal_name)

    poller.run_once = fake_run_once  # type: ignore[method-assign]
    await poller._cycle()
    assert calls == []


@pytest.mark.parametrize("runtime", [None, FakeRuntime(boom=True)])
async def test_poller_cycle_fails_open(runtime: Any) -> None:
    poller = _poller(runtime)
    calls: list[Any] = []

    async def fake_run_once(internal_name: Any = None) -> None:
        calls.append(internal_name)

    poller.run_once = fake_run_once  # type: ignore[method-assign]
    await poller._cycle()
    assert calls == [None]


async def test_poller_run_once_is_not_gated() -> None:
    """Manual poll-now / reingest call run_once directly and bypass the pause
    by design — run_once never consults features.sync_enabled."""
    poller = _poller(FakeRuntime({"features.sync_enabled": False}))
    loads: list[Any] = []

    async def fake_load_live(internal_name: Any) -> list[Any]:
        loads.append(internal_name)
        return []

    poller._load_live = fake_load_live  # type: ignore[method-assign]
    report = await poller.run_once("projects")
    assert loads == ["projects"]
    assert report.tables_polled == 0


# ── features.dashboard_sweep_enabled — DashboardSweeper ──────────────────────


def _sweeper(runtime: Any) -> tuple[DashboardSweeper, list[int]]:
    sweeper = DashboardSweeper(session_factory=None, runtime=runtime)  # type: ignore[arg-type]
    calls: list[int] = []

    async def fake_sweep_once() -> int:
        calls.append(1)
        sweeper._stop.set()  # enabled path: exit after the first sweep
        return 0

    sweeper.sweep_once = fake_sweep_once  # type: ignore[method-assign]
    return sweeper, calls


async def test_sweeper_skips_sweep_when_disabled() -> None:
    sweeper, calls = _sweeper(FakeRuntime({"features.dashboard_sweep_enabled": False}))
    task = asyncio.create_task(sweeper._loop())
    await asyncio.sleep(0.05)
    sweeper._stop.set()
    await asyncio.wait_for(task, timeout=2.0)
    assert calls == []


@pytest.mark.parametrize("runtime", [None, FakeRuntime(boom=True)])
async def test_sweeper_fails_open(runtime: Any) -> None:
    sweeper, calls = _sweeper(runtime)
    await asyncio.wait_for(sweeper._loop(), timeout=2.0)
    assert calls == [1]
