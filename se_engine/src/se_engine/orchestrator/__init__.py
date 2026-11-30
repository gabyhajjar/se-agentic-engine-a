"""se_engine.orchestrator — the per-message agentic pipeline (the ``worker`` core).

Moved from ``ai_engine`` (P2.B). This package is the router + per-sub-task tool
scoping + per-toolset MAX_TURNS + anti-loop + write stop-condition loop, plus the
collaborators the loop needs that are not already shared elsewhere:

- ``engine``        — the ``Orchestrator`` class + pipeline + ``_build_tools`` / ``_model_for``.
- ``circuit_client``— thin in-process adapter over ``se_engine.circuit`` (``complete`` /
  ``complete_internal``); the orchestrator calls CIRCUIT through it.
- ``sessions``      — Redis-hot + ``app.sessions``-durable session store.
- ``users``         — first-DM user upsert (``app.users``).
- ``metrics``       — Prometheus counters for message/circuit throughput.
- ``errors``        — CircuitGatewayError / CircuitRateLimited (adapter → orchestrator).

The real ``se_engine.worker`` process entrypoint (queue:incoming consumer wiring)
lands in the next step; today ``ai-engine`` remains a thin shim that imports this
package.
"""

from __future__ import annotations

from .errors import AiEngineError, CircuitGatewayError, CircuitRateLimited
from .circuit_client import CircuitClient, CircuitResponse
from .sessions import Session, SessionStore
from .users import User, upsert_user
from .engine import MAX_TURNS_BY_TOOLSET, TOOLSETS, Orchestrator

__all__ = [
    "Orchestrator",
    "TOOLSETS",
    "MAX_TURNS_BY_TOOLSET",
    "CircuitClient",
    "CircuitResponse",
    "Session",
    "SessionStore",
    "User",
    "upsert_user",
    "AiEngineError",
    "CircuitGatewayError",
    "CircuitRateLimited",
]
