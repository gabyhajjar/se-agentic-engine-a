"""se_engine.circuit — the ONLY client that talks to Cisco CIRCUIT.

Folded in P1 from the former ``circuit-gateway`` HTTP service (the HTTP hop is
removed; callers invoke ``complete`` / ``complete_internal`` in-process).

Public API:
- ``complete(req)`` / ``complete_internal(req)`` — module-level entry points
  backed by a process-wide singleton client (R4: one Okta refresh loop).
- ``CircuitClient`` — the client class (constructed directly by tests).
- ``CompleteRequest`` / ``CompleteResponse`` and friends — the call contract.
- ``get_client`` / ``reset_client`` — singleton lifecycle.
- error types (``RateLimited``, ``ModelNotAllowed``, ``AuthError``, ``Upstream``).
"""

from __future__ import annotations

from se_engine.circuit.client import (
    CircuitClient,
    complete,
    complete_internal,
    get_client,
    reset_client,
)
from se_engine.circuit.config import Settings
from se_engine.circuit.errors import (
    AuthError,
    CircuitGatewayError,
    ModelNotAllowed,
    RateLimited,
    Upstream,
)
from se_engine.circuit.schemas import (
    CompleteRequest,
    CompleteResponse,
    Message,
    Tool,
    ToolFunction,
    Usage,
)
from se_engine.circuit.tokens import REDIS_KEY, TokenManager

__all__ = [
    "CircuitClient",
    "complete",
    "complete_internal",
    "get_client",
    "reset_client",
    "Settings",
    "TokenManager",
    "REDIS_KEY",
    "CompleteRequest",
    "CompleteResponse",
    "Message",
    "Tool",
    "ToolFunction",
    "Usage",
    "CircuitGatewayError",
    "AuthError",
    "ModelNotAllowed",
    "RateLimited",
    "Upstream",
]
