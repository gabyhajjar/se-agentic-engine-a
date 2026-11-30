"""Okta SSO token lifecycle for RAGaaS (P8-7 R1.1/R1.3).

Two independent legs — ``ingest`` and ``search`` — each an Okta
client-credentials pair (verified live: both mint Bearer tokens with
``expires_in=3600``). Same Redis-cache + single-refresh-loop discipline as
``se_engine.circuit.tokens`` (R4 gate).

The third documented credential — the ragaas-admin "generate" token — is a
GOOGLE CLOUD OAuth token for GCS/PubSub only (R0b finding). It belongs to the
v2 file-ingest tier and is deliberately not managed here.
"""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Literal

import httpx
import structlog
from redis.asyncio import Redis

from . import metrics
from .config import Settings
from .errors import AuthError

Leg = Literal["ingest", "search"]

REDIS_KEYS: dict[Leg, str] = {
    "ingest": "token:ragaas:ingest-sso",
    "search": "token:ragaas:search-sso",
}

log = structlog.get_logger(__name__)


class TokenManager:
    """One SSO token leg (ingest or search). Construct one per leg."""

    def __init__(self, settings: Settings, redis: Redis, leg: Leg) -> None:
        self.settings = settings
        self.redis = redis
        self.leg: Leg = leg
        self.redis_key = REDIS_KEYS[leg]
        if leg == "ingest":
            self._client_id = settings.RAGAAS_INGEST_CLIENT_ID
            self._client_secret = settings.RAGAAS_INGEST_CLIENT_SECRET
        else:
            self._client_id = settings.RAGAAS_SEARCH_CLIENT_ID
            self._client_secret = settings.RAGAAS_SEARCH_CLIENT_SECRET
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
            cached = await self.redis.get(self.redis_key)
            if cached is not None:
                return cached.decode() if isinstance(cached, bytes) else cached
        async with self._lock:
            if not force:
                # Re-check after acquiring the lock to absorb a stampede.
                cached = await self.redis.get(self.redis_key)
                if cached is not None:
                    return cached.decode() if isinstance(cached, bytes) else cached
            return await self._refresh_locked()

    async def refresh(self) -> str:
        async with self._lock:
            return await self._refresh_locked()

    async def _refresh_locked(self) -> str:
        basic = base64.b64encode(
            f"{self._client_id}:{self._client_secret}".encode()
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
                    self.settings.RAGAAS_SSO_TOKEN_URL, headers=headers, data=body
                )
        except httpx.HTTPError as e:
            metrics.token_refresh_total.labels(leg=self.leg, result="error").inc()
            log.error("ragaas_token_refresh_http_error", leg=self.leg, error=str(e))
            raise AuthError(f"okta request failed ({self.leg}): {e}") from e

        if resp.status_code != 200:
            metrics.token_refresh_total.labels(leg=self.leg, result="error").inc()
            log.error(
                "ragaas_token_refresh_non_200",
                leg=self.leg,
                status=resp.status_code,
                body=resp.text[:512],
            )
            raise AuthError(f"okta returned {resp.status_code} ({self.leg})")

        try:
            token = resp.json()["access_token"]
        except Exception as e:
            metrics.token_refresh_total.labels(leg=self.leg, result="error").inc()
            log.error("ragaas_token_refresh_parse_error", leg=self.leg, error=str(e))
            raise AuthError(f"okta response missing access_token ({self.leg})") from e

        await self.redis.set(
            self.redis_key, token, ex=self.settings.TOKEN_CACHE_TTL_SECONDS
        )
        self._last_refresh_ts = time.monotonic()
        metrics.token_refresh_total.labels(leg=self.leg, result="ok").inc()
        metrics.token_age_seconds.labels(leg=self.leg).set(0)
        log.info("ragaas_token_refreshed", leg=self.leg)
        return token

    async def background_refresh_loop(self) -> None:
        interval = self.settings.TOKEN_REFRESH_INTERVAL_SECONDS
        try:
            while True:
                await asyncio.sleep(interval)
                try:
                    await self.refresh()
                except Exception as e:
                    log.warning(
                        "ragaas_background_refresh_failed", leg=self.leg, error=str(e)
                    )
        except asyncio.CancelledError:
            log.info("ragaas_background_refresh_cancelled", leg=self.leg)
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
