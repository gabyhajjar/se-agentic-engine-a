"""Redis result cache for dashboard block queries.

Key = (table, query-hash, params, max(last_synced_at of referenced tables)).

`sync-ingester` bumps `app.table_registry.last_synced_at` on every ingest, so
folding that timestamp into the key gives **automatic, correct invalidation**: a
new ingest changes the key and old entries simply become unreachable — no manual
bust. A short TTL (~ the sync poll interval) is only a backstop.

`secure_query` stays single-table, so each block query references exactly one
registry table; the synced token is that table's `last_synced_at`. The
param-derived filters are folded into the query-hash (they are appended to the
effective query before hashing), so different `?p_<name>=` values key differently.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import structlog

log = structlog.get_logger(__name__)

NAMESPACE = "dash:rcache"


def query_cache_key(
    table: str,
    effective_query: dict[str, Any],
    synced_token: str,
    namespace: str = NAMESPACE,
) -> str:
    """Build the cache key. `effective_query` is the block query (base + appended
    param filters) as a JSON-able dict; it is canonicalized then hashed."""
    canonical = json.dumps(effective_query, sort_keys=True, default=str)
    h = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"{namespace}:{table}:{h}:{synced_token}"


class ResultCache:
    """Thin async wrapper over redis storing JSON-encoded row lists."""

    def __init__(self, redis: Any, ttl_seconds: int, namespace: str = NAMESPACE) -> None:
        self._redis = redis
        self._ttl = ttl_seconds
        self._namespace = namespace

    def make_key(self, table: str, effective_query: dict[str, Any], synced_token: str) -> str:
        return query_cache_key(table, effective_query, synced_token, self._namespace)

    async def get(self, key: str) -> list[dict[str, Any]] | None:
        try:
            raw = await self._redis.get(key)
        except Exception as e:  # noqa: BLE001 — cache must never break a render
            log.warning("result_cache_get_failed", error=str(e))
            return None
        if raw is None:
            return None
        try:
            data = json.loads(raw)
            return data if isinstance(data, list) else None
        except (ValueError, TypeError):
            return None

    async def set(self, key: str, rows: list[dict[str, Any]]) -> None:
        try:
            await self._redis.set(
                key, json.dumps(rows, default=str), ex=self._ttl
            )
        except Exception as e:  # noqa: BLE001 — cache must never break a render
            log.warning("result_cache_set_failed", error=str(e))
