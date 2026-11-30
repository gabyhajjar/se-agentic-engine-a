"""Okta OAuth2 token lifecycle for CIRCUIT. Moved verbatim from circuit-gateway (P1).

R4 GATE (architecture-redesign/03 §4): the access token is shared via Redis
(``token:circuit:access``) AND a single in-process refresh loop proactively
refreshes it (~55 min). ``client.get_client()`` constructs exactly ONE
``TokenManager`` per process and starts ONE ``background_refresh_loop``. When P2
folds every CIRCUIT caller into the single ``worker`` process, that guarantees
one refresh loop. To replicate the worker, the in-process refresh loop must be
retired so the Redis ``token:circuit:access`` key is the sole source of truth.
"""

from __future__ import annotations

import asyncio
import base64
import time

import httpx
import structlog
from redis.asyncio import Redis

from . import metrics
from .config import Settings
from .errors import AuthError

REDIS_KEY = "token:circuit:access"

log = structlog.get_logger(__name__)


class TokenManager:
    def __init__(self, settings: Settings, redis: Redis) -> None:
        self.settings = settings
        self.redis = redis
        self._lock = asyncio.Lock()
        self._last_refresh_ts: float | None = None
        self._refresh_task: asyncio.Task[None] | None = None

    @property
    def last_refresh_ts(self) -> float | None:
        return self._last_refresh_ts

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
                # Re-check after acquiring the lock to absorb a stampede.
                cached = await self.redis.get(REDIS_KEY)
                if cached is not None:
                    return cached.decode() if isinstance(cached, bytes) else cached
            return await self._refresh_locked()

    async def refresh(self) -> str:
        async with self._lock:
            return await self._refresh_locked()

    async def _refresh_locked(self) -> str:
        basic = base64.b64encode(
            f"{self.settings.OKTA_CLIENT_ID}:{self.settings.OKTA_CLIENT_SECRET}".encode()
        ).decode()
        headers = {
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        }
        body = {"grant_type": "client_credentials"}
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    self.settings.OKTA_TOKEN_URL, headers=headers, data=body
                )
        except httpx.HTTPError as e:
            metrics.token_refresh_total.labels(result="error").inc()
            log.error("token_refresh_http_error", error=str(e))
            raise AuthError(f"okta request failed: {e}") from e

        if resp.status_code != 200:
            metrics.token_refresh_total.labels(result="error").inc()
            log.error(
                "token_refresh_non_200",
                status=resp.status_code,
                body=resp.text[:512],
            )
            raise AuthError(f"okta returned {resp.status_code}")

        try:
            data = resp.json()
            token = data["access_token"]
        except Exception as e:
            metrics.token_refresh_total.labels(result="error").inc()
            log.error("token_refresh_parse_error", error=str(e))
            raise AuthError("okta response missing access_token") from e

        await self.redis.set(
            REDIS_KEY, token, ex=self.settings.TOKEN_CACHE_TTL_SECONDS
        )
        self._last_refresh_ts = time.monotonic()
        metrics.token_refresh_total.labels(result="ok").inc()
        metrics.token_age_seconds.set(0)
        log.info("token_refreshed")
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
            log.info("background_refresh_cancelled")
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
