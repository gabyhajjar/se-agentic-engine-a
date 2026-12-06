"""Supervisor wiring: it must register EXACTLY the nine worker background roles,
start/stop them all (mixed sync/async ``start()``), and — via ``build_supervisor``
— map those slots to the real ``se_engine`` role components.
"""

from __future__ import annotations

import fakeredis.aioredis

from se_engine.config import Settings
from se_engine.worker.orchestrator_consumer import OrchestratorConsumer
from se_engine.worker.supervisor import WORKER_TASK_NAMES, Supervisor, build_supervisor
from se_engine.worker.sweep import DashboardSweeper


class _AsyncStub:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


class _SyncStartStub:
    """Mirrors Poller / DelayedQueue / DashboardSweeper: sync start, async stop."""

    def __init__(self) -> None:
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True


def _make_stubs() -> dict[str, object]:
    return {
        "orchestrator_consumer": _AsyncStub(),
        "sync_detector": _SyncStartStub(),
        "sync_ingester": _AsyncStub(),
        "sync_writeback": _AsyncStub(),
        "writeback_delayed_queue": _SyncStartStub(),
        "dashboard_sweep": _SyncStartStub(),
        "rules_engine": _SyncStartStub(),
        "signals_consumer": _SyncStartStub(),
        "interactions_scanner": _SyncStartStub(),
        "ragaas_publisher": _SyncStartStub(),
    }


def test_task_names_are_exactly_the_ten_roles() -> None:
    sup = Supervisor(**_make_stubs())  # type: ignore[arg-type]
    assert sup.task_names() == list(WORKER_TASK_NAMES)
    assert len(sup.task_names()) == 10


async def test_start_and_stop_propagate_to_every_component() -> None:
    stubs = _make_stubs()
    sup = Supervisor(**stubs)  # type: ignore[arg-type]

    await sup.start()
    assert all(getattr(s, "started") for s in stubs.values())

    await sup.stop()
    assert all(getattr(s, "stopped") for s in stubs.values())


async def test_build_supervisor_wires_the_real_role_components(
    monkeypatch, worker_settings: Settings, dummy_factory, null_audit
) -> None:
    # Sub-configs (detector/ingester/writeback) read POSTGRES_DSN from env.
    monkeypatch.setenv("POSTGRES_DSN", worker_settings.POSTGRES_DSN)
    redis = fakeredis.aioredis.FakeRedis()
    try:
        sup = build_supervisor(worker_settings, redis, dummy_factory, null_audit)

        assert sup.task_names() == list(WORKER_TASK_NAMES)
        # Surfaced for the internal HTTP layer + lifespan wiring.
        assert sup.authz is not None
        assert sup.table_registry is not None

        managed = dict(sup._managed)
        assert isinstance(managed["orchestrator_consumer"], OrchestratorConsumer)
        assert isinstance(managed["dashboard_sweep"], DashboardSweeper)
        # Owns the CIRCUIT client + schema-writer for shutdown (R4 teardown).
        assert len(sup._owned_resources) == 2
    finally:
        await redis.aclose()
