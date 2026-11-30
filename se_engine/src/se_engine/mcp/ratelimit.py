"""Per-token rate limiting for the MCP gateway — enforced IN-APP, backed by Redis.

Why here and not at the edge: ``06-mcp-gateway.md`` specifies a per-token rate
limit "at edge-proxy", but the shipped edge runs stock ``caddy:2-alpine``, whose
image has no ``rate_limit`` plugin (that Caddyfile block is left commented). Rather
than ship a custom Caddy build, the gateway enforces the throttle itself so the
control is portable and unit-testable. The edge note points back here (and leaves a
pointer for a *future* custom-Caddy edge limit as defense in depth).

Algorithm — fixed per-minute window counter (``INCR`` + ``EXPIRE NX``):

    key   = mcp:rl:<token_hash>:<epoch_minute>
    count = INCR key                     # atomic; first hit in the window returns 1
            EXPIRE key <ttl> NX          # set a TTL exactly once → the key self-evicts
    allowed iff count <= limit_per_minute

Keyed on the **token hash**, never the raw bearer (the hash is the same
``sha256(pepper || raw)`` used to resolve the token, so it is a stable per-token id
that never exposes the secret in Redis). Fixed windows are O(1) memory per active
token per minute and need no clock coordination; the only imprecision is a possible
~2x burst straddling a minute boundary, which is acceptable for a 10–20 user,
~10-concurrent on-prem deployment.

**Fail-open.** If Redis is unavailable — the client is ``None`` (degraded start) or
any ``RedisError``/connection error is raised — the call is ALLOWED and the event is
logged. Rationale: this surface is read-only and already bounded by the ``app_mcp``
SELECT-only DB ceiling, the per-call row cap, and audit-every-call; a soft throttle
must not take reads offline when the cache blips. Availability wins over the
throttle; the structural controls remain in force regardless.
"""

from __future__ import annotations

import time

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

log = structlog.get_logger(__name__)

# One-minute fixed window. The key embeds the epoch-minute so windows roll over on
# their own; the TTL is a small margin over the window so a key created late in a
# minute still covers it and then self-evicts (nothing reads a stale bucket).
WINDOW_SECONDS = 60
_KEY_TTL_SECONDS = WINDOW_SECONDS + 10


def window_key(token_hash: str, *, now: float | None = None, prefix: str = "mcp:rl") -> str:
    """The Redis key for ``token_hash`` in the current minute window: keyed on the
    HASH (never the raw token) so the secret never lands in Redis. ``prefix``
    names the surface's budget — ``mcp:rl`` (default) for the MCP gateway,
    ``api:rl`` for the /v1 gateway — so each front door draws its own bucket."""
    epoch = now if now is not None else time.time()
    minute = int(epoch // WINDOW_SECONDS)
    return f"{prefix}:{token_hash}:{minute}"


async def check_rate_limit(
    redis: Redis | None,
    token_hash: str,
    limit_per_minute: int,
    *,
    now: float | None = None,
    prefix: str = "mcp:rl",
) -> bool:
    """Return ``True`` if this call is WITHIN the token's per-minute budget and may
    proceed, ``False`` if the token is OVER its limit and must be rejected (HTTP 429)
    without dispatching.

    Fails OPEN (returns ``True``) when ``redis is None`` or Redis raises, so a cache
    outage never blocks the read-only surface. A ``limit_per_minute <= 0`` disables
    the throttle entirely (also returns ``True``).
    """
    if limit_per_minute <= 0:  # non-positive limit disables throttling
        return True
    if redis is None:  # no cache wired (degraded start) → fail open
        return True

    key = window_key(token_hash, now=now, prefix=prefix)
    try:
        count = await redis.incr(key)
        # NX so the TTL is set exactly once per window even across retries/races;
        # the key then self-evicts ~one window after it was first touched.
        await redis.expire(key, _KEY_TTL_SECONDS, nx=True)
    except (RedisError, OSError) as exc:  # connection refused/reset, timeout, ...
        log.warning("mcp_rate_limit_redis_unavailable", error=str(exc))
        return True  # FAIL OPEN — never block reads on a Redis blip
    return int(count) <= limit_per_minute


__all__ = ["WINDOW_SECONDS", "check_rate_limit", "window_key"]
