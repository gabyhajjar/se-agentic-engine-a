"""In-process RAGaaS client (P8-7 R1.1).

The only module that calls the RAGaaS ingest / status / search endpoints.
Retry rules mirror ``se_engine.circuit.client``: one forced token refresh on
401/403, ``RateLimited`` on 429 (the vendor documents "Allowed Rate"
semantics — callers back off exponentially), one retry on 5xx.

The ingest gateway's quirk (R0b, live-verified): it answers HTTP 200 with an
application error envelope for payload problems — ``_check_envelope`` turns
``errorCode != "0"`` into ``IngestRejected``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import structlog
from redis.asyncio import Redis

from . import metrics
from .config import Settings
from .errors import AuthError, IngestRejected, RateLimited, Upstream
from .schemas import DocStatus, IngestDocument, SearchRequest, SearchResponse
from .tokens import TokenManager

log = structlog.get_logger(__name__)


class RagaasClient:
    def __init__(
        self,
        settings: Settings,
        ingest_tokens: TokenManager,
        search_tokens: TokenManager,
    ) -> None:
        self.settings = settings
        self.ingest_tokens = ingest_tokens
        self.search_tokens = search_tokens
        self._http = httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS)

    async def aclose(self) -> None:
        await self._http.aclose()

    # ── ingest ────────────────────────────────────────────────────────────

    async def ingest(self, doc: IngestDocument) -> None:
        """Publish (or delete) one document. Raises on any failure."""
        start = time.perf_counter()
        try:
            resp = await self._post(
                self.settings.RAGAAS_INGEST_URL,
                doc.payload(self.settings.RAGAAS_INGEST_API_KEY),
                tokens=self.ingest_tokens,
                client_id_header=True,
            )
            self._check_envelope(resp)
        except Exception:
            metrics.ingest_total.labels(action=doc.action, result="error").inc()
            raise
        finally:
            metrics.ingest_latency_seconds.observe(time.perf_counter() - start)
        metrics.ingest_total.labels(action=doc.action, result="ok").inc()
        log.info("ragaas_ingest_ok", action=doc.action, docid=doc.id)

    async def delete(self, doc_id: str, user_id: str) -> None:
        """Unpublish one document by its stable id."""
        await self.ingest(IngestDocument(action="delete", user_id=user_id, id=doc_id))

    async def ingest_status(self) -> list[DocStatus]:
        """The tenant's full ingestion ledger (every docid + pipeline state)."""
        resp = await self._post(
            self.settings.status_url,
            {"api_key": self.settings.RAGAAS_INGEST_API_KEY},
            tokens=self.ingest_tokens,
            client_id_header=True,
        )
        data = self._json(resp)
        if isinstance(data, dict):  # error envelope instead of a list
            self._check_envelope(resp)
            return []
        return [DocStatus.model_validate(d) for d in data]

    # ── search ────────────────────────────────────────────────────────────

    async def search(self, req: SearchRequest) -> SearchResponse:
        body: dict[str, Any] = {
            "api_key": self.settings.RAGAAS_SEARCH_API_KEY,
            "user_id": req.user_id,
            "query": req.query,
        }
        if req.filter_object is not None:
            body["filter_object"] = req.filter_object
        if req.chat_session_id is not None:
            body["chat_session_id"] = req.chat_session_id
        if req.chat_conversation_id is not None:
            body["chat_conversation_id"] = req.chat_conversation_id
        if req.chat_request_id is not None:
            body["chat_request_id"] = req.chat_request_id
        if req.trace_id is not None:
            body["trace_id"] = req.trace_id
        if req.max_solutions is not None:
            body["maxSolutionsCount"] = req.max_solutions
        if req.custom_system_prompt is not None:
            body["custom_system_prompt"] = req.custom_system_prompt
        if req.prompt_instructions is not None:
            body["prompt_instructions"] = req.prompt_instructions

        start = time.perf_counter()
        try:
            resp = await self._post(
                self.settings.RAGAAS_CHAT_URL, body, tokens=self.search_tokens
            )
            data = self._json(resp)
        except Exception:
            metrics.search_total.labels(result="error").inc()
            raise
        finally:
            metrics.search_latency_seconds.observe(time.perf_counter() - start)

        if not isinstance(data, dict):
            metrics.search_total.labels(result="error").inc()
            raise Upstream(resp.status_code, f"unexpected search response: {data!r}")
        metrics.search_total.labels(result="ok").inc()
        return SearchResponse(
            answer=data.get("output_text") or "",
            references=data.get("reference_urls") or [],
            chat_session_id=data.get("chat_session_id"),
            chat_conversation_id=data.get("chat_conversation_id"),
            chat_request_id=data.get("chat_request_id"),
            status=data.get("status") or "",
        )

    # ── transport ─────────────────────────────────────────────────────────

    async def _post(
        self,
        url: str,
        body: dict[str, Any],
        tokens: TokenManager,
        client_id_header: bool = False,
    ) -> httpx.Response:
        token = await tokens.get()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        if client_id_header:
            headers["client-id"] = self.settings.client_id_header

        resp = await self._raw_post(url, headers, body)

        if resp.status_code in (401, 403):
            log.warning("ragaas_auth_refresh_retry", status=resp.status_code)
            headers["Authorization"] = f"Bearer {await tokens.get(force=True)}"
            resp = await self._raw_post(url, headers, body)
            if resp.status_code in (401, 403):
                raise AuthError(f"ragaas auth failed after refresh: {resp.status_code}")

        if resp.status_code == 429:
            ra = resp.headers.get("Retry-After")
            raise RateLimited(int(ra) if ra and ra.isdigit() else None)

        if 500 <= resp.status_code < 600:
            log.warning("ragaas_5xx_retry", status=resp.status_code)
            await asyncio.sleep(0.5)
            resp = await self._raw_post(url, headers, body)
            if 500 <= resp.status_code < 600:
                raise Upstream(resp.status_code, resp.text)

        if resp.status_code >= 400:
            raise Upstream(resp.status_code, resp.text)

        return resp

    async def _raw_post(
        self, url: str, headers: dict[str, str], body: dict[str, Any]
    ) -> httpx.Response:
        try:
            return await self._http.post(url, headers=headers, json=body)
        except httpx.HTTPError as e:
            raise Upstream(0, f"transport: {e}") from e

    @staticmethod
    def _json(resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except ValueError as e:
            raise Upstream(resp.status_code, f"non-json response: {e}") from e

    def _check_envelope(self, resp: httpx.Response) -> None:
        data = self._json(resp)
        if not isinstance(data, dict):
            return
        code = str(data.get("errorCode", "0"))
        if code not in ("0", ""):
            raise IngestRejected(code, str(data.get("errorMessage", "")))


# ── module-level singleton (same R4 discipline as se_engine.circuit) ────────

_client: RagaasClient | None = None
_client_lock = asyncio.Lock()


async def get_client() -> RagaasClient:
    """Return the process-wide singleton RagaasClient, building it on first use."""
    global _client
    if _client is None:
        async with _client_lock:
            if _client is None:
                settings = Settings()  # type: ignore[call-arg]  # values from env
                redis = Redis.from_url(settings.REDIS_URL)
                client = RagaasClient(
                    settings,
                    TokenManager(settings, redis, "ingest"),
                    TokenManager(settings, redis, "search"),
                )
                client.ingest_tokens.start_background()
                client.search_tokens.start_background()
                _client = client
    return _client


async def reset_client() -> None:
    """Tear down the singleton (process shutdown / test isolation)."""
    global _client
    if _client is not None:
        await _client.ingest_tokens.stop_background()
        await _client.search_tokens.stop_background()
        await _client.aclose()
        _client = None
