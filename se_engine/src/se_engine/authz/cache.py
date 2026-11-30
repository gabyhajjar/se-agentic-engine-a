"""Redis-backed cache for computed permission sets."""

from __future__ import annotations

import json
from typing import Any

import structlog
from redis.asyncio import Redis

log = structlog.get_logger(__name__)

KEY_PREFIX = "authz:user:"


class AuthzCache:
    def __init__(self, redis: Redis, ttl_seconds: int = 300) -> None:
        self.redis = redis
        self.ttl_seconds = ttl_seconds

    def _key(self, email: str) -> str:
        return f"{KEY_PREFIX}{email}"

    async def get(self, email: str) -> list[dict[str, Any]] | None:
        raw = await self.redis.get(self._key(email))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    async def set(self, email: str, perms: list[dict[str, Any]]) -> None:
        await self.redis.set(
            self._key(email), json.dumps(perms), ex=self.ttl_seconds
        )

    async def invalidate(self, email: str | None) -> None:
        if email:
            await self.redis.delete(self._key(email))
            return
        # Flush all authz keys.
        async for key in self.redis.scan_iter(match=f"{KEY_PREFIX}*"):
            await self.redis.delete(key)
