"""Brute-force throttle for POST /api/login — Redis-backed, per client IP.

Before hardening, the login endpoint accepted unlimited wrong-password attempts
(no 429, no lockout), so once /portal/ is exposed on 443 the single admin
credential faced unthrottled online brute-force / credential stuffing. This
adds a fixed-window failure counter keyed on the caller's IP:

    key   = admin:login:fail:<ip>
    INCR key                       # atomic; first failure sets the window
    EXPIRE key <window> (once)     # key self-evicts when the window elapses
    locked iff count >= max_attempts

On a successful login the counter is cleared. Successful logins are never
throttled; only *failures* accrue. The client IP is taken from the
X-Forwarded-For header the edge proxy sets (first hop), falling back to the
socket peer for direct/in-cluster calls.

**Fail-open.** If Redis is unavailable the check allows the attempt (and logs),
mirroring the MCP limiter: a cache blip must not lock admins out of their own
portal, and the strong password remains the primary control.
"""

from __future__ import annotations

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

log = structlog.get_logger(__name__)


def _key(ip: str) -> str:
    return f"admin:login:fail:{ip}"


def client_ip(request, *, trust_xff: bool = False) -> str:  # type: ignore[no-untyped-def]
    """Caller IP used to key the throttle.

    Default (``trust_xff=False``): the direct socket peer only. Behind the edge
    that is the proxy's address — a single stable bucket that a client CANNOT
    move by forging ``X-Forwarded-For`` (so the limit can't be evaded by header
    spoofing). Enable ``trust_xff`` only when fronted by a trusted proxy that
    sets a reliable XFF and you want per-real-client-IP granularity."""
    if trust_xff:
        xff = request.headers.get("x-forwarded-for")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
    client = getattr(request, "client", None)
    return client.host if client and client.host else "unknown"


async def is_locked(
    redis: Redis | None, ip: str, *, max_attempts: int
) -> tuple[bool, int]:
    """Return ``(locked, retry_after_seconds)``. Fails OPEN (not locked) when
    Redis is unavailable or the limit is disabled (``max_attempts <= 0``)."""
    if max_attempts <= 0 or redis is None:
        return False, 0
    try:
        raw = await redis.get(_key(ip))
        if raw is None or int(raw) < max_attempts:
            return False, 0
        ttl = await redis.ttl(_key(ip))
        return True, max(int(ttl), 1)
    except (RedisError, OSError, ValueError) as exc:
        log.warning("login_ratelimit_redis_unavailable", error=str(exc))
        return False, 0


async def record_failure(
    redis: Redis | None, ip: str, *, window_seconds: int
) -> int:
    """Increment the failure counter for ``ip``; set the window TTL on the first
    failure. Returns the running count (0 if Redis is unavailable)."""
    if redis is None:
        return 0
    try:
        key = _key(ip)
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, window_seconds)
        return int(count)
    except (RedisError, OSError) as exc:
        log.warning("login_ratelimit_redis_unavailable", error=str(exc))
        return 0


async def clear(redis: Redis | None, ip: str) -> None:
    """Reset the counter after a successful login."""
    if redis is None:
        return
    try:
        await redis.delete(_key(ip))
    except (RedisError, OSError):
        pass


__all__ = ["clear", "client_ip", "is_locked", "record_failure"]
