"""Regression tests for the 2026-07-17 duplicate-replies incident.

Root cause: the recv dedup was one shared Redis SET whose TTL was refreshed
only when a NEW message id arrived. After any quiet hour the ENTIRE dedup
history expired at once, and the 3s poller — which re-reads each room's last
5 messages every cycle — re-enqueued every message still inside a lookback
window, hourly, with fresh request_ids.

Two independent fixes are pinned here:
1. `Streams.seen_message` uses one key per message id, TTL refreshed on
   every touch — ids can no longer expire collectively.
2. `WebexRecv._poll_room` keeps a per-room created-time frontier and skips
   strictly-older messages without consulting Redis, so even a wiped dedup
   store cannot cause a replay within a process lifetime.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import fakeredis.aioredis
import pytest

from se_engine.adapter.config import Settings
from se_engine.adapter.streams import Streams
from se_engine.adapter.webex_recv import WebexRecv

BOT_ID = "BOT"


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        WEBEX_BOT_TOKEN="t",
        WEBEX_BOT_ID=BOT_ID,
        SEEN_TTL_SECONDS=3600,
    )


@pytest.fixture
def redis():
    return fakeredis.aioredis.FakeRedis()


@pytest.fixture
def streams(redis):
    return Streams(_settings(), redis)


# ────────── seen_message: per-id keys, touch-refreshed ──────────


async def test_seen_message_new_then_seen(streams) -> None:
    assert await streams.seen_message("msg-A") is False
    assert await streams.seen_message("msg-A") is True
    assert await streams.seen_message("msg-B") is False


async def test_seen_ids_have_independent_keys(streams, redis) -> None:
    """The incident's mechanism was collective expiry of one shared SET.
    Each id must live in its own key so expiry of one cannot forget others."""
    await streams.seen_message("msg-A")
    await streams.seen_message("msg-B")
    assert await redis.exists("seen:webex:msg-A")
    assert await redis.exists("seen:webex:msg-B")
    # simulate one id's key being lost — the other must survive
    await redis.delete("seen:webex:msg-A")
    assert await streams.seen_message("msg-B") is True


async def test_seen_ttl_refreshed_on_every_touch(streams, redis) -> None:
    """The old code refreshed the TTL only for NEW ids; re-poll touches let
    it run out. Every seen_message call must reset the id's TTL to full."""
    await streams.seen_message("msg-A")
    await redis.expire("seen:webex:msg-A", 5)  # nearly expired
    assert await streams.seen_message("msg-A") is True  # a re-poll touch
    assert await redis.ttl("seen:webex:msg-A") > 3000  # back to ~full


# ────────── _poll_room: created-time frontier ──────────


class _FakeResponse:
    def __init__(self, items: list[dict[str, Any]], status_code: int = 200) -> None:
        self._items = items
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import httpx

            raise httpx.HTTPStatusError(
                f"{self.status_code}", request=None, response=self  # type: ignore[arg-type]
            )

    def json(self) -> dict[str, Any]:
        return {"items": self._items}


class _FakeHttp:
    """Routes by path: `items` backs /messages; optional per-path overrides
    back /rooms and /memberships for the fallback tests."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.routes: dict[str, _FakeResponse] = {}

    async def get(self, url: str, params: dict[str, Any] | None = None):
        if url in self.routes:
            return self.routes[url]
        return _FakeResponse(list(self.items))


def _msg(msg_id: str, created: datetime, *, person: str = "USER") -> dict[str, Any]:
    return {
        "id": msg_id,
        "personId": person,
        "personEmail": f"{person.lower()}@x.test",
        "roomId": "room-1",
        "roomType": "direct",
        "created": created.isoformat().replace("+00:00", "Z"),
        "text": f"text of {msg_id}",
    }


@pytest.fixture
def recv(streams):
    from se_engine.audit import NullAuditWriter

    r = WebexRecv(_settings(), streams, NullAuditWriter())
    # process everything regardless of boot time
    r._started_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    r._http = _FakeHttp()  # type: ignore[assignment]
    return r


async def _incoming_count(redis) -> int:
    return await redis.xlen("queue:incoming")


async def test_poll_room_enqueues_new_messages_once(recv, redis) -> None:
    t0 = datetime.now(timezone.utc)
    recv._http.items = [_msg("m2", t0), _msg("m1", t0 - timedelta(seconds=30))]
    await recv._poll_room({"id": "room-1"})
    assert await _incoming_count(redis) == 2
    # steady-state re-poll of the same window enqueues nothing
    await recv._poll_room({"id": "room-1"})
    assert await _incoming_count(redis) == 2


async def test_dedup_wipe_cannot_replay_within_process(recv, redis) -> None:
    """THE incident regression: wipe the entire dedup store (what the shared
    SET's TTL expiry did every quiet hour) — the room frontier must still
    prevent any re-enqueue of already-walked messages."""
    t0 = datetime.now(timezone.utc)
    recv._http.items = [_msg("m2", t0), _msg("m1", t0 - timedelta(seconds=30))]
    await recv._poll_room({"id": "room-1"})
    assert await _incoming_count(redis) == 2

    await redis.flushall()  # the hourly wipe, total this time
    await recv._poll_room({"id": "room-1"})
    assert await _incoming_count(redis) == 0  # flushed; nothing re-added


async def test_frontier_does_not_drop_same_instant_messages(recv, redis) -> None:
    """Two messages sharing a created timestamp: the frontier must let the
    second one through to the seen-key check, not silently skip it."""
    t0 = datetime.now(timezone.utc)
    recv._http.items = [_msg("m1", t0)]
    await recv._poll_room({"id": "room-1"})
    assert await _incoming_count(redis) == 1
    # a second message lands with the SAME created in the next cycle
    recv._http.items = [_msg("m2", t0), _msg("m1", t0)]
    await recv._poll_room({"id": "room-1"})
    assert await _incoming_count(redis) == 2


async def test_newer_messages_still_flow_after_frontier_advances(recv, redis) -> None:
    t0 = datetime.now(timezone.utc)
    recv._http.items = [_msg("m1", t0)]
    await recv._poll_room({"id": "room-1"})
    recv._http.items = [_msg("m2", t0 + timedelta(seconds=5)), _msg("m1", t0)]
    await recv._poll_room({"id": "room-1"})
    assert await _incoming_count(redis) == 2


async def test_bot_own_messages_advance_frontier_but_never_enqueue(recv, redis) -> None:
    t0 = datetime.now(timezone.utc)
    recv._http.items = [_msg("bot-reply", t0, person=BOT_ID), _msg("m1", t0 - timedelta(seconds=30))]
    await recv._poll_room({"id": "room-1"})
    assert await _incoming_count(redis) == 1
    assert recv._room_high_water["room-1"][0] == t0


# ────────── /rooms 404 → /memberships fallback (2026-07-17 outage) ──────────


async def test_rooms_404_falls_back_to_memberships(recv, redis) -> None:
    """webexapis.com 404ed GET /rooms while /memberships stayed healthy —
    room discovery must fall back so inbound doesn't go deaf."""
    recv._http.routes["/rooms"] = _FakeResponse([], status_code=404)
    recv._http.routes["/memberships"] = _FakeResponse(
        [
            {"roomId": "room-1", "roomType": "direct"},
            {"roomId": "space-9", "roomType": "group"},  # filtered out
        ]
    )
    rooms = await recv._list_direct_rooms()
    assert rooms == [{"id": "room-1", "type": "direct"}]
    assert recv._rooms_fallback_active is True

    # end-to-end: a poll cycle on the fallback still enqueues messages
    recv._http.items = [_msg("m1", datetime.now(timezone.utc))]
    await recv._poll_once()
    assert await _incoming_count(redis) == 1


async def test_rooms_recovery_exits_fallback(recv) -> None:
    recv._http.routes["/rooms"] = _FakeResponse([], status_code=404)
    recv._http.routes["/memberships"] = _FakeResponse([])
    await recv._list_direct_rooms()
    assert recv._rooms_fallback_active is True
    recv._http.routes["/rooms"] = _FakeResponse([{"id": "room-1"}])
    rooms = await recv._list_direct_rooms()
    assert rooms == [{"id": "room-1"}]
    assert recv._rooms_fallback_active is False


async def test_rooms_non_404_errors_still_raise(recv) -> None:
    import httpx

    recv._http.routes["/rooms"] = _FakeResponse([], status_code=503)
    with pytest.raises(httpx.HTTPStatusError):
        await recv._list_direct_rooms()
