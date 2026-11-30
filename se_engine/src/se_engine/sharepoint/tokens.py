"""Graph app-only OAuth2 (client credentials). Moved verbatim from
sharepoint-gateway (P1).

R4 GATE: like the limiter, the in-process refresh loop is started exactly once
per process by ``facade.get_facade``. The token is shared via Redis
(``token:graph:access``). To replicate the worker, retire the in-process refresh
loop and rely solely on the Redis key.
"""

from __future__ import annotations

import asyncio
import time

import httpx
import structlog
from redis.asyncio import Redis

from . import metrics
from .config import Settings
from .errors import AuthError

REDIS_KEY = "token:graph:access"
log = structlog.get_logger(__name__)


class TokenManager:
    def __init__(self, settings: Settings, redis: Redis) -> None:
        self.settings = settings
        self.redis = redis
        self._lock = asyncio.Lock()
        self._last_refresh_ts: float | None = None
        self._refresh_task: asyncio.Task[None] | None = None

    @property
    def token_age_seconds(self) -> int | None:
        if self._last_refresh_ts is None:
            return None
        return int(time.monotonic() - self._last_refresh_ts)

    async def get(self, force: bool = False) -> str:
        if not force:
            cached = await self.redis.get(REDIS_KEY)
            if cached is not None:
                return cached.decode() if isinstance(cached, bytes) else cached
        async with self._lock:
            if not force:
                cached = await self.redis.get(REDIS_KEY)
                if cached is not None:
                    return cached.decode() if isinstance(cached, bytes) else cached
            return await self._refresh_locked()

    async def refresh(self) -> str:
        async with self._lock:
            return await self._refresh_locked()

    async def _refresh_locked(self) -> str:
        data = {
            "grant_type": "client_credentials",
            "client_id": self.settings.GRAPH_CLIENT_ID,
            "client_secret": self.settings.GRAPH_CLIENT_SECRET,
            "scope": self.settings.GRAPH_SCOPE,
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(self.settings.token_url, data=data)
        except httpx.HTTPError as e:
            metrics.token_refresh_total.labels(result="error").inc()
            log.error("graph_token_http_error", error=str(e))
            raise AuthError(f"graph token request failed: {e}") from e

        if resp.status_code != 200:
            metrics.token_refresh_total.labels(result="error").inc()
            log.error(
                "graph_token_non_200", status=resp.status_code, body=resp.text[:512]
            )
            raise AuthError(f"graph token endpoint returned {resp.status_code}")

        try:
            payload = resp.json()
            token = payload["access_token"]
        except Exception as e:
            metrics.token_refresh_total.labels(result="error").inc()
            log.error("graph_token_parse_error", error=str(e))
            raise AuthError("graph token response missing access_token") from e

        await self.redis.set(
            REDIS_KEY, token, ex=self.settings.TOKEN_CACHE_TTL_SECONDS
        )
        self._last_refresh_ts = time.monotonic()
        metrics.token_refresh_total.labels(result="ok").inc()
        metrics.token_age_seconds.set(0)
        log.info("graph_token_refreshed")
        return token

    async def background_refresh_loop(self) -> None:
        interval = self.settings.TOKEN_REFRESH_INTERVAL_SECONDS
        try:
            while True:
                await asyncio.sleep(interval)
                try:
                    await self.refresh()
                except Exception as e:
                    log.warning("background_refresh_failed", error=str(e))
        except asyncio.CancelledError:
            raise

    def start_background(self) -> None:
        if self._refresh_task is None:
            self._refresh_task = asyncio.create_task(self.background_refresh_loop())

    async def stop_background(self) -> None:
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass
            self._refresh_task = None
