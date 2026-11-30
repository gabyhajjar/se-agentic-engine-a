"""Redis stream helpers. Stream schemas match services/bot-adapter/interface.md."""

from __future__ import annotations

from typing import Any

import structlog
from redis.asyncio import Redis

from .config import Settings

log = structlog.get_logger(__name__)


class Streams:
    def __init__(self, settings: Settings, redis: Redis) -> None:
        self.settings = settings
        self.redis = redis

    # ────────── inbound (we produce queue:incoming) ──────────

    async def seen_message(self, webex_message_id: str) -> bool:
        """Return True if this Webex message id was already seen (idempotency).

        One Redis key PER message id (SET NX EX), TTL refreshed on every
        touch. The original design — a single shared SET whose TTL was
        refreshed only when a NEW id arrived — expired the ENTIRE dedup
        history after any quiet hour, so the poller re-enqueued every message
        still inside its per-room lookback window, once an hour (the
        2026-07-17 duplicate-replies incident). Per-id keys cannot expire
        collectively, and the touch-refresh keeps an id alive for as long as
        the 3s poll still sees it, plus SEEN_TTL_SECONDS after it leaves the
        window."""
        key = f"{self.settings.SEEN_KEY_PREFIX}{webex_message_id}"
        added = await self.redis.set(
            key, "1", nx=True, ex=self.settings.SEEN_TTL_SECONDS
        )
        if added:
            return False
        # Already seen: refresh, so the key can never expire while the
        # message is still inside a poll window (exactly the expiry that
        # caused the hourly replays).
        await self.redis.expire(key, self.settings.SEEN_TTL_SECONDS)
        return True

    async def xadd_incoming(self, entry: dict[str, str]) -> str:
        return await self.redis.xadd(  # type: ignore[no-any-return]
            self.settings.INCOMING_STREAM,
            entry,
            maxlen=self.settings.REDIS_STREAM_INCOMING_MAXLEN,
            approximate=True,
        )

    # ────────── outbound (we consume queue:outgoing) ──────────

    async def ensure_outgoing_group(self) -> None:
        try:
            await self.redis.xgroup_create(
                name=self.settings.OUTGOING_STREAM,
                groupname=self.settings.OUTGOING_GROUP,
                id="0",
                mkstream=True,
            )
        except Exception as e:
            # BUSYGROUP means the group already exists, which is fine.
            if "BUSYGROUP" not in str(e):
                raise

    async def read_outgoing(
        self, consumer: str, count: int = 10, block_ms: int = 5000
    ) -> list[tuple[str, dict[bytes, bytes]]]:
        """Read pending outgoing replies. Returns flat list of (entry_id, fields)."""
        resp = await self.redis.xreadgroup(
            groupname=self.settings.OUTGOING_GROUP,
            consumername=consumer,
            streams={self.settings.OUTGOING_STREAM: ">"},
            count=count,
            block=block_ms,
        )
        out: list[tuple[str, dict[bytes, bytes]]] = []
        for _stream, entries in resp or []:
            for entry_id, fields in entries:
                out.append((entry_id.decode() if isinstance(entry_id, bytes) else entry_id, fields))
        return out

    async def ack_outgoing(self, entry_id: str) -> None:
        await self.redis.xack(
            self.settings.OUTGOING_STREAM, self.settings.OUTGOING_GROUP, entry_id
        )

    async def dlq_outgoing(self, fields: dict[str, Any], error: str) -> None:
        payload = {k: (v if isinstance(v, (str, bytes)) else str(v)) for k, v in fields.items()}
        payload["error"] = error
        await self.redis.xadd(
            self.settings.DLQ_OUTGOING,
            payload,
            maxlen=self.settings.REDIS_STREAM_DLQ_MAXLEN,
            approximate=True,
        )
