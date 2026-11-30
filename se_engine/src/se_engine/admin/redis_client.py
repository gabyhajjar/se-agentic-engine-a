"""Async Redis client factory.

Used by the chat-history viewer (XREVRANGE), the queues screen (XLEN,
XPENDING), and session inspection (SCAN session:webex:*). The portal never
XADDs to queue:incoming or queue:outgoing — that invariant is enforced by
code review, not by Redis ACLs (we use the same Redis instance as every
other service).
"""

from __future__ import annotations

from redis.asyncio import Redis


def make_redis(url: str) -> Redis:
    return Redis.from_url(url)
