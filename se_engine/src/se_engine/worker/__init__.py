"""se_engine.worker — the single supervisor process (``python -m se_engine.worker``).

This is the ``worker`` container's process role: ONE uvicorn/FastAPI app whose
lifespan starts every long-running background task the redesign folds into the
worker (see ``architecture-redesign/01-overview.md`` F1–F4 and
``03-topology-and-compose.md`` § worker):

- the agentic orchestrator consumer (``queue:incoming`` → orchestrator →
  ``queue:outgoing``),
- the sync detector cron, sync ingester consumer, and sync writeback consumer
  (+ its delayed-retry queue),
- the hourly dashboard-TTL sweep (R2),

plus the internal HTTP surface (``/healthz``, ``/metrics``, the Graph-backed
``/internal/sharepoint/*`` registration endpoints, and prompt-reload /
authz-flush). The agentic core and sync/dashboard logic are imported unchanged
from their ``se_engine`` subpackages; this package only wires and supervises them.

R4: the in-process Graph/CIRCUIT limiter + single Okta refresh loop are module
singletons and are correct only at ONE process — do not replicate this worker
until that state moves to Redis (see ``supervisor.Supervisor``).
"""

from __future__ import annotations

from .app import app, create_app
from .orchestrator_consumer import OrchestratorConsumer
from .routes import router
from .supervisor import WORKER_TASK_NAMES, Supervisor, build_supervisor
from .sweep import SWEEP_SQL, DashboardSweeper

__all__ = [
    "app",
    "create_app",
    "router",
    "Supervisor",
    "build_supervisor",
    "WORKER_TASK_NAMES",
    "OrchestratorConsumer",
    "DashboardSweeper",
    "SWEEP_SQL",
]
