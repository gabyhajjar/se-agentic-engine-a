"""se_engine.ragaas — the ONLY client that talks to CIRCUIT RAGaaS (P8-7).

The second component of the leadership brief's "Circuit AI": per-tenant
retrieval collections. This module is the sole caller of the RAGaaS ingest,
status, and search endpoints, mirroring the sole-caller discipline of
``se_engine.circuit`` (CIRCUIT LLM) and ``se_engine.sharepoint`` (MS Graph).

Transport is plain REST over httpx — the documented text-mode ingest works
against ``RAGAAS_INGEST_URL`` directly (verified live, R0b/R0c); the PubSub/GCS
path and its Google-token leg (``ragaas-admin`` TOKENGEN) are reserved for the
v2 file-ingest tier and deliberately NOT wired here.

Trust note (build-plan invariant 6): this module is the enforcement point for
retrieval access — the ``search_knowledge`` action resolves the actor's roles
via ``se_engine.authz`` and passes them as the accesslevel filter. The raw
``RagaasClient.search`` is transport; enforcement wiring lands with the action
(plan R3).

Public API:
- ``RagaasClient`` — ingest / delete / ingest_status / search.
- ``get_client`` / ``reset_client`` — process-wide singleton lifecycle.
- ``TokenManager`` — per-leg (ingest|search) Okta SSO token lifecycle.
- ``CollectionSpec`` / ``render_document`` — flags row + data row → document.
- ``Publisher`` — reference-event consumer core (queue wiring lands in R2).
- Schemas (``IngestDocument`` …) and error types.
"""

from __future__ import annotations

from se_engine.ragaas.client import RagaasClient, get_client, reset_client
from se_engine.ragaas.config import Settings
from se_engine.ragaas.consumer import RagaasConsumer
from se_engine.ragaas.enqueue import GROUP, STREAM, enqueue_row_event
from se_engine.ragaas.errors import (
    AuthError,
    IngestRejected,
    RagaasError,
    RateLimited,
    Upstream,
)
from se_engine.ragaas.publisher import Publisher, PublishEvent
from se_engine.ragaas.renderer import CollectionSpec, render_document
from se_engine.ragaas.schemas import (
    DocStatus,
    IngestDocument,
    IngestMetadata,
    SearchRequest,
    SearchResponse,
)
from se_engine.ragaas.tokens import TokenManager

__all__ = [
    "RagaasClient",
    "get_client",
    "reset_client",
    "Settings",
    "RagaasConsumer",
    "STREAM",
    "GROUP",
    "enqueue_row_event",
    "TokenManager",
    "CollectionSpec",
    "render_document",
    "Publisher",
    "PublishEvent",
    "IngestDocument",
    "IngestMetadata",
    "DocStatus",
    "SearchRequest",
    "SearchResponse",
    "RagaasError",
    "AuthError",
    "IngestRejected",
    "RateLimited",
    "Upstream",
]
