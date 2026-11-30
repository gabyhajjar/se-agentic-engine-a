"""Graph HTTP client. Limiter-wrapped, single retry rules. Moved verbatim from
sharepoint-gateway (P1).

This is the ONLY module that connects to ``*.graph.microsoft.com`` / SharePoint.
It uses ``httpx`` directly (not the ``msgraph`` SDK)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import structlog

from . import metrics
from .config import Settings
from .errors import AuthError, NotFound, Throttled, Upstream
from .limiter import GraphLimiter
from .tokens import TokenManager

log = structlog.get_logger(__name__)


def _parse_retry_after(headers: httpx.Headers) -> int:
    ra = headers.get("Retry-After")
    if ra and ra.isdigit():
        return int(ra)
    return 60  # conservative default per interface.md


class GraphClient:
    def __init__(
        self, settings: Settings, token_mgr: TokenManager, limiter: GraphLimiter
    ) -> None:
        self.settings = settings
        self.token_mgr = token_mgr
        self.limiter = limiter
        # follow_redirects=True is required for /drive/items/{id}/content,
        # which Graph returns as 302 with a temporary download URL.
        self._http = httpx.AsyncClient(timeout=60.0, follow_redirects=True)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        op: str,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        content: bytes | None = None,
        request_id: str | None = None,
        headers_extra: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Issue a Graph request (JSON or binary body), returning the final 2xx
        response.

        Caller passes ``op`` (a stable label) for metrics. Raises Throttled,
        NotFound, AuthError, or Upstream — never returns a non-2xx response.
        """
        url = self._url(path)
        start = time.perf_counter()
        try:
            async with self.limiter:
                resp = await self._issue(method, url, params=params, json=json,
                                         content=content, request_id=request_id,
                                         headers_extra=headers_extra)
        except Throttled:
            metrics.calls_total.labels(op=op, result="throttled").inc()
            raise
        except (AuthError, Upstream, NotFound):
            metrics.calls_total.labels(op=op, result="error").inc()
            raise
        finally:
            metrics.call_latency_seconds.labels(op=op).observe(
                time.perf_counter() - start
            )
        metrics.calls_total.labels(op=op, result="ok").inc()
        return resp

    async def stream(
        self,
        path: str,
        *,
        op: str,
        request_id: str | None = None,
    ) -> AsyncIterator[bytes]:
        """Streaming GET — for /content downloads. Caller iterates the result."""
        url = self._url(path)
        start = time.perf_counter()
        async with self.limiter:
            token = await self.token_mgr.get()
            headers = {"Authorization": f"Bearer {token}"}
            if request_id is not None:
                headers["X-Request-ID"] = request_id
            try:
                async with self._http.stream("GET", url, headers=headers) as resp:
                    if resp.status_code in (429, 503):
                        ra = _parse_retry_after(resp.headers)
                        self.limiter.on_throttled(ra)
                        metrics.calls_total.labels(op=op, result="throttled").inc()
                        raise Throttled(ra)
                    if resp.status_code == 401:
                        # refresh + retry: but we're already inside the limiter
                        # context, so the retry shares this slot. Acceptable.
                        token = await self.token_mgr.get(force=True)
                        headers["Authorization"] = f"Bearer {token}"
                        async with self._http.stream("GET", url, headers=headers) as r2:
                            await _raise_if_error(r2, op)
                            async for chunk in r2.aiter_bytes():
                                yield chunk
                            metrics.calls_total.labels(op=op, result="ok").inc()
                            return
                    await _raise_if_error(resp, op)
                    async for chunk in resp.aiter_bytes():
                        yield chunk
                metrics.calls_total.labels(op=op, result="ok").inc()
            finally:
                metrics.call_latency_seconds.labels(op=op).observe(
                    time.perf_counter() - start
                )

    def _url(self, path: str) -> str:
        if path.startswith("http"):
            return path
        if path.startswith("/"):
            return f"{self.settings.GRAPH_BASE_URL}{path}"
        return f"{self.settings.GRAPH_BASE_URL}/{path}"

    async def _issue(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None,
        json: dict[str, Any] | None,
        request_id: str | None,
        headers_extra: dict[str, str] | None,
        content: bytes | None = None,
    ) -> httpx.Response:
        token = await self.token_mgr.get()
        headers = {"Authorization": f"Bearer {token}"}
        if request_id is not None:
            headers["X-Request-ID"] = request_id
        if headers_extra:
            headers.update(headers_extra)

        resp = await self._do(method, url, headers, params, json, content)

        if resp.status_code == 401:
            log.warning("graph_401_refresh_retry")
            token = await self.token_mgr.get(force=True)
            headers["Authorization"] = f"Bearer {token}"
            resp = await self._do(method, url, headers, params, json, content)
            if resp.status_code in (401, 403):
                raise AuthError(f"graph auth failed after refresh: {resp.status_code}")

        if resp.status_code in (429, 503):
            ra = _parse_retry_after(resp.headers)
            self.limiter.on_throttled(ra)
            raise Throttled(ra)

        if resp.status_code == 404:
            raise NotFound(resp.text[:200])

        if 500 <= resp.status_code < 600:
            log.warning("graph_5xx_retry", status=resp.status_code)
            await asyncio.sleep(0.5)
            resp = await self._do(method, url, headers, params, json, content)
            if 500 <= resp.status_code < 600:
                raise Upstream(resp.status_code, resp.text)

        if resp.status_code >= 400:
            raise Upstream(resp.status_code, resp.text)

        return resp

    async def _do(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        params: dict[str, Any] | None,
        json: dict[str, Any] | None,
        content: bytes | None = None,
    ) -> httpx.Response:
        try:
            return await self._http.request(
                method, url, headers=headers, params=params, json=json,
                content=content,
            )
        except httpx.HTTPError as e:
            raise Upstream(0, f"transport: {e}") from e


async def _raise_if_error(resp: httpx.Response, op: str) -> None:
    if resp.status_code == 404:
        raise NotFound(await _safe_body(resp))
    if resp.status_code >= 400:
        raise Upstream(resp.status_code, await _safe_body(resp))


async def _safe_body(resp: httpx.Response) -> str:
    try:
        return (await resp.aread()).decode(errors="replace")[:512]
    except Exception:
        return ""
