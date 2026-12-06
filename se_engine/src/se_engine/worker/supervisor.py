"""The ``worker`` supervisor: one process, all background roles.

``se_engine.worker`` is the single long-running app process the redesign collapses
``ai-engine`` + the three ``sync-*`` services + the dashboard sweeper into (see
``architecture-redesign/01-overview.md`` F1–F4 and
``03-topology-and-compose.md`` § worker). This module wires the pre-existing
``se_engine`` building blocks — the agentic ``Orchestrator``, the sync
``Poller`` / ingester ``Consumer`` / writeback ``Consumer`` + ``DelayedQueue``,
and the ``DashboardSweeper`` — into ONE ``Supervisor`` whose ``start()`` launches
every background task and whose ``stop()`` tears them all down in reverse order.

R4: the in-process Graph limiter + single Okta refresh loop (owned by the
``se_engine.sharepoint`` / ``se_engine.circuit`` module-level singletons) are
correct **only** at one process. This supervisor is that one process; it must NOT
be replicated until that limiter/token state is relocated to Redis
(``ratelimit:graph:*`` ZSET + ``token:circuit:access``). See the R4 GATE in
``03-topology-and-compose.md``. On shutdown the supervisor resets those singletons
so the single token-refresh loop is stopped cleanly.
"""

from __future__ import annotations

import inspect
import os
from typing import Any

import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from se_engine import sharepoint as _sharepoint
from se_engine.audit import AuditWriter
from se_engine.authz import Authz, AuthzClient
from se_engine.config import Settings
from se_engine.dictionary import build_runtime_validator
from se_engine.orchestrator import CircuitClient, Orchestrator, SessionStore
from se_engine.rules import RulesEngine
from se_engine.secure_query.registry import TableRegistry

# Sync roles (import-only building blocks folded into the worker in P2).
from se_engine.sync.detector.config import Settings as DetectorSettings
from se_engine.sync.detector.poller import Poller
from se_engine.sync.detector.sp_client import SPClient as DetectorSPClient
from se_engine.sync.ingester.config import Settings as IngesterSettings
from se_engine.sync.ingester.consumer import Consumer as IngesterConsumer
from se_engine.sync.ingester.pipeline import Pipeline as IngesterPipeline
from se_engine.sync.ingester.sp_client import SPClient as IngesterSPClient
from se_engine.sync.interactions import InteractionsScanner
from se_engine.sync.schema_writer import SchemaWriter
from se_engine.sync.signals import SignalsConsumer
from se_engine.ragaas.consumer import RagaasConsumer
from se_engine.sync.writeback.config import Settings as WritebackSettings
from se_engine.sync.writeback.consumer import Consumer as WritebackConsumer
from se_engine.sync.writeback.delayed import DelayedQueue
from se_engine.sync.writeback.processor import Processor
from se_engine.sync.writeback.sp_client import SPClient as WritebackSPClient

from .orchestrator_consumer import OrchestratorConsumer
from .sweep import DashboardSweeper

log = structlog.get_logger(__name__)


# Canonical, ordered list of the background roles this single process supervises.
# The build-verifier / tests assert the worker registers EXACTLY these.
WORKER_TASK_NAMES: tuple[str, ...] = (
    "orchestrator_consumer",   # F1: queue:incoming -> orchestrator -> queue:outgoing
    "sync_detector",           # F2: SharePoint poll cron -> queue:sync
    "sync_ingester",           # F2: queue:sync -> data.* upsert
    "sync_writeback",          # F3: queue:writeback -> SharePoint
    "writeback_delayed_queue", # F3: deferred (throttled) writeback re-injection
    "dashboard_sweep",         # R2: hourly DELETE of expired app.dashboards
    "rules_engine",            # P8-4: SLA scans -> nudges/escalations to Webex
    "signals_consumer",        # Lane L: queue:signals -> playbook #2/#10 reactions
    "interactions_scanner",    # Lane N: six playbook matcher legs (#5/#7/#9/#12/#13/#8+#11)
    "ragaas_publisher",        # P8-7: queue:ragaas -> RAGaaS collection publish/delete
)


class Supervisor:
    """Owns the worker's background tasks and the in-process singletons' cleanup.

    Built with the six concrete role components (keyword args match
    ``WORKER_TASK_NAMES``). ``start()`` starts each in declared order (awaiting the
    async starters, calling the sync ones); ``stop()`` stops them in reverse then
    closes the resources the supervisor owns (CIRCUIT client, schema-writer engine,
    and the shared Graph facade — R4).
    """

    def __init__(
        self,
        *,
        orchestrator_consumer: Any,
        sync_detector: Any,
        sync_ingester: Any,
        sync_writeback: Any,
        writeback_delayed_queue: Any,
        dashboard_sweep: Any,
        rules_engine: Any = None,
        signals_consumer: Any = None,
        interactions_scanner: Any = None,
        ragaas_publisher: Any = None,
        owned_resources: list[Any] | None = None,
        authz: Authz | None = None,
        table_registry: TableRegistry | None = None,
        schema_writer: Any = None,
    ) -> None:
        self._managed: list[tuple[str, Any]] = [
            ("orchestrator_consumer", orchestrator_consumer),
            ("sync_detector", sync_detector),
            ("sync_ingester", sync_ingester),
            ("sync_writeback", sync_writeback),
            ("writeback_delayed_queue", writeback_delayed_queue),
            ("dashboard_sweep", dashboard_sweep),
        ]
        if rules_engine is not None:
            self._managed.append(("rules_engine", rules_engine))
        if signals_consumer is not None:
            self._managed.append(("signals_consumer", signals_consumer))
        if interactions_scanner is not None:
            self._managed.append(("interactions_scanner", interactions_scanner))
        if ragaas_publisher is not None:
            self._managed.append(("ragaas_publisher", ragaas_publisher))
        # Surfaced so /internal/rules/scan-now reuses the running instance.
        self.rules_engine = rules_engine
        self.signals_consumer = signals_consumer
        # Surfaced so /internal/interactions/scan-now reuses the running instance.
        self.interactions_scanner = interactions_scanner
        # Surfaced so /internal/ragaas/* (backfill/status/verify) reuses the
        # running consumer's client + session plumbing.
        self.ragaas_publisher = ragaas_publisher
        # Surfaced so /internal/schema/add-column (W1 structure editor) reuses
        # the same app_owner DDL engine the ingester uses.
        self.schema_writer = schema_writer
        # Resources with an async ``aclose()`` the supervisor is responsible for
        # (CIRCUIT client + schema-writer engine). The shared Graph facade is reset
        # separately in ``stop()``.
        self._owned_resources: list[Any] = owned_resources or []
        # Surfaced for the internal HTTP layer / lifespan wiring.
        self.authz = authz
        self.table_registry = table_registry
        # The running sync detector Poller, surfaced so the worker's
        # /internal/sync/* endpoints (admin's poll-now / reingest buttons) can
        # reuse the in-process role instead of spinning up a second one.
        self.sync_detector = sync_detector

    def task_names(self) -> list[str]:
        return [name for name, _ in self._managed]

    async def start(self) -> None:
        for name, comp in self._managed:
            result = comp.start()
            if inspect.isawaitable(result):
                await result
            log.info("worker_task_started", task=name)
        log.info("worker_supervisor_started", tasks=self.task_names())

    async def stop(self) -> None:
        for name, comp in reversed(self._managed):
            try:
                result = comp.stop()
                if inspect.isawaitable(result):
                    await result
            except Exception as e:  # best-effort teardown
                log.warning("worker_task_stop_failed", task=name, error=str(e))
        for res in self._owned_resources:
            try:
                await res.aclose()
            except Exception as e:
                log.warning("worker_resource_close_failed", error=str(e))
        # R4: stop the single in-process Graph limiter + Okta refresh loop.
        try:
            await _sharepoint.reset_facade()
        except Exception as e:
            log.warning("graph_facade_reset_failed", error=str(e))
        log.info("worker_supervisor_stopped")


def build_supervisor(
    settings: Settings,
    redis: Redis,
    session_factory: async_sessionmaker,
    audit: AuditWriter,
    *,
    sweep_interval_seconds: int = 3600,
    consumer_name: str = "worker",
    runtime_settings: Any = None,
) -> Supervisor:
    """Wire every worker background role from the shared ``se_engine`` blocks.

    One Redis client and one ``app_rw`` ``session_factory`` are shared by every
    role (monolith consolidation). One ``audit`` writer is shared too — the
    emitting service is now simply ``worker`` (see the build summary). The three
    sync sub-configs are read from the same env (``extra="ignore"``), so the
    single ``.env`` drives all roles.
    """
    detector_settings = DetectorSettings()  # type: ignore[call-arg]
    ingester_settings = IngesterSettings()  # type: ignore[call-arg]
    writeback_settings = WritebackSettings()  # type: ignore[call-arg]

    # Collaborators (no I/O at construction).
    circuit = CircuitClient(settings)
    sessions = SessionStore(settings, redis, session_factory)
    authz = Authz(redis, session_factory)
    authz_client = AuthzClient(session_factory)
    table_registry = TableRegistry()

    detector_sp = DetectorSPClient(detector_settings)
    ingester_sp = IngesterSPClient(ingester_settings)
    writeback_sp = WritebackSPClient(writeback_settings)

    # R1: DDL for data.* runs under the worker's app_rw once it is granted
    # CREATE ON SCHEMA data (applied with the compose/grants change). Until then a
    # dedicated POSTGRES_DSN_APP_OWNER may still be supplied; prefer it if present,
    # else fall back to the worker's own DSN. Behavior-preserving either way.
    schema_dsn = ingester_settings.POSTGRES_DSN_APP_OWNER or settings.POSTGRES_DSN
    schema_writer = SchemaWriter(schema_dsn)

    # ── the six roles ──
    orchestrator = Orchestrator(
        settings, redis, session_factory, circuit, sessions, audit,
        authz=authz, table_registry=table_registry, runtime=runtime_settings,
    )
    orchestrator_consumer = OrchestratorConsumer(
        settings, redis, orchestrator, consumer_name=consumer_name,
        runtime=runtime_settings,
    )

    poller = Poller(
        detector_settings, redis, session_factory, detector_sp, audit,
        runtime=runtime_settings,
    )

    # Dictionary validator (P8-1, DB-backed since W1): structure rules from
    # app.table_registry.columns + app.dictionary_keys (60s TTL, fail-open to
    # the YAML pack), taxonomy values from app.taxonomy_values (TTL-cached).
    dictionary_validator = build_runtime_validator(session_factory)

    pipeline = IngesterPipeline(
        ingester_settings, session_factory, ingester_sp, audit, schema_writer,
        dictionary=dictionary_validator,
        ragaas_redis=redis,  # P8-7 R2.3: post-commit reference events
        redis=redis,  # pending-writeback marks: rows the ingest must leave alone
    )
    ingester_consumer = IngesterConsumer(
        ingester_settings, redis, pipeline, consumer_name=consumer_name
    )

    processor = Processor(session_factory, writeback_sp, authz_client, audit)
    delayed = DelayedQueue(writeback_settings, redis)
    writeback_consumer = WritebackConsumer(
        writeback_settings, redis, processor, delayed, audit,
        consumer_name=consumer_name, runtime=runtime_settings,
    )

    sweeper = DashboardSweeper(
        session_factory, interval_seconds=sweep_interval_seconds, audit=audit,
        runtime=runtime_settings,
    )

    # P8-4: SLA scans -> Webex nudges. Runtime settings drive interval, kill
    # switch, and the target space; without them the engine runs on defaults
    # (and stays silent — no space id configured).
    rules_engine = RulesEngine(
        session_factory, redis, audit, runtime_settings,
        table_registry=table_registry,
        outgoing_maxlen=int(os.getenv("REDIS_STREAM_OUTGOING_MAXLEN", "100000")),
    )

    # Lane L: queue:signals consumer — win-story tee-up DMs (playbook #2) and
    # cold-deal triage posts (playbook #10) off the importer's change signals.
    signals_consumer = SignalsConsumer(
        session_factory, redis, audit, runtime_settings,
        consumer_name=consumer_name,
        outgoing_maxlen=int(os.getenv("REDIS_STREAM_OUTGOING_MAXLEN", "100000")),
    )

    # Lane N: the six periodic playbook matcher legs (#5/#7/#9/#12/#13/#8+#11).
    # Runtime settings drive interval, master + per-leg kill switches, and the
    # target space; without them the scanner runs on defaults.
    interactions_scanner = InteractionsScanner(
        session_factory, redis, audit, runtime_settings,
        outgoing_maxlen=int(os.getenv("REDIS_STREAM_OUTGOING_MAXLEN", "100000")),
    )

    # P8-7: queue:ragaas consumer — publishes opted-in rows to CIRCUIT RAGaaS
    # collections (kill switch inside the publisher; deletes always propagate).
    ragaas_publisher = RagaasConsumer(
        session_factory, redis, audit, runtime_settings,
        consumer_name=consumer_name,
    )

    return Supervisor(
        orchestrator_consumer=orchestrator_consumer,
        sync_detector=poller,
        sync_ingester=ingester_consumer,
        sync_writeback=writeback_consumer,
        writeback_delayed_queue=delayed,
        dashboard_sweep=sweeper,
        rules_engine=rules_engine,
        signals_consumer=signals_consumer,
        interactions_scanner=interactions_scanner,
        ragaas_publisher=ragaas_publisher,
        owned_resources=[circuit, schema_writer],
        authz=authz,
        table_registry=table_registry,
        schema_writer=schema_writer,
    )
