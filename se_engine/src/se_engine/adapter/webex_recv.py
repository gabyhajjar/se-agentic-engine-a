"""Webex inbound: polled REST listing of direct rooms.

This is the v1 MVP recv strategy. The architecture target is a websocket (Mercury)
or, once edge-proxy is in place (step 9), Webex webhooks POSTing to us. Polling
gives ~3s inbound latency — acceptable for v1, easier to operate.

Migration plan: replace `WebexRecv` with a webhook-driven implementation when
edge-proxy lands. The downstream interface (`Streams.xadd_incoming`) does not
change.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any

import httpx
import structlog
from ulid import ULID

from se_engine import telemetry
from se_engine.audit import AuditWriter
from se_engine.telemetry import genai

from . import metrics
from .config import Settings
from .streams import Streams

log = structlog.get_logger(__name__)

POLL_INTERVAL_SECONDS = 3.0
INITIAL_LOOKBACK_MESSAGES = 5
ROOMS_PAGE = 100


def _parse_created(created: str | None) -> datetime | None:
    """Webex `created` ISO string → aware datetime (None if absent/garbled)."""
    if not created:
        return None
    try:
        return datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return None


class WebexRecv:
    def __init__(
        self, settings: Settings, streams: Streams, audit: AuditWriter
    ) -> None:
        self.settings = settings
        self.streams = streams
        self.audit = audit
        self._http = httpx.AsyncClient(
            base_url=settings.WEBEX_API_BASE,
            headers={"Authorization": f"Bearer {settings.WEBEX_BOT_TOKEN}"},
            timeout=15.0,
        )
        self._connected: bool = False
        self._task: asyncio.Task[None] | None = None
        # Per-room frontier: (`created` of the newest message this process has
        # already walked, the message ids AT that timestamp). Anything strictly
        # older — or at the frontier instant with an already-walked id — is
        # skipped without touching Redis: defense in depth so a lost/expired
        # seen-key can never cause a replay (the 2026-07-17 incident). A NEW
        # id sharing the frontier timestamp still flows through, so
        # same-instant messages are never dropped.
        self._room_high_water: dict[str, tuple[datetime, set[str]]] = {}
        # Snapshot the start time so we never reach back into ancient history.
        self._started_at: datetime = datetime.now(timezone.utc)
        # True while room discovery is running on the /memberships fallback
        # (see _list_direct_rooms) — used to log state transitions once.
        self._rooms_fallback_active: bool = False

    @property
    def connected(self) -> bool:
        return self._connected

    async def aclose(self) -> None:
        await self._http.aclose()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        metrics.ws_connected.set(0)

    async def _run(self) -> None:
        """Outer reconnect loop. Each iteration runs one polling cycle."""
        backoff = self.settings.RECONNECT_MIN_SECONDS
        while True:
            try:
                await self._poll_once()
                # Successful cycle resets backoff and reports healthy.
                if not self._connected:
                    metrics.ws_connected.set(1)
                    log.info("webex_recv_connected")
                self._connected = True
                backoff = self.settings.RECONNECT_MIN_SECONDS
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._connected = False
                metrics.ws_connected.set(0)
                metrics.ws_reconnects_total.inc()
                log.warning("webex_recv_failed", error=str(e), backoff=backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, self.settings.RECONNECT_MAX_SECONDS)

    async def _poll_once(self) -> None:
        rooms = await self._list_direct_rooms()
        for room in rooms:
            try:
                await self._poll_room(room)
            except Exception as e:
                log.warning("webex_room_poll_failed", room_id=room.get("id"), error=str(e))

    async def _list_direct_rooms(self) -> list[dict[str, Any]]:
        try:
            resp = await self._http.get(
                "/rooms", params={"type": "direct", "max": ROOMS_PAGE}
            )
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404:
                raise
            # 2026-07-17 14:30Z: webexapis.com began 404ing GET /v1/rooms for
            # this bot (ROUTERGW error) while /memberships, /messages, and
            # /people stayed healthy. The membership list is an equivalent
            # source of the bot's direct rooms — fall back so inbound
            # survives a /rooms regression instead of going deaf.
            return await self._rooms_via_memberships()
        if self._rooms_fallback_active:
            self._rooms_fallback_active = False
            log.info("webex_rooms_endpoint_recovered")
        return list(resp.json().get("items", []))

    async def _rooms_via_memberships(self) -> list[dict[str, Any]]:
        resp = await self._http.get("/memberships", params={"max": ROOMS_PAGE})
        resp.raise_for_status()
        items = resp.json().get("items", [])
        rooms = [
            {"id": m["roomId"], "type": "direct"}
            for m in items
            if m.get("roomType") == "direct" and m.get("roomId")
        ]
        if not self._rooms_fallback_active:
            self._rooms_fallback_active = True
            log.warning(
                "webex_rooms_fallback_memberships",
                rooms=len(rooms),
                reason="GET /rooms returned 404; deriving direct rooms from memberships",
            )
        return rooms

    async def _poll_room(self, room: dict[str, Any]) -> None:
        room_id = room["id"]
        params: dict[str, Any] = {"roomId": room_id, "max": INITIAL_LOOKBACK_MESSAGES}
        resp = await self._http.get("/messages", params=params)
        resp.raise_for_status()
        # Webex returns newest first.
        messages = resp.json().get("items", [])
        if not messages:
            return

        frontier = self._room_high_water.get(room_id)
        hw_time = frontier[0] if frontier else None
        hw_ids = frontier[1] if frontier else set()
        newest: datetime | None = None
        newest_ids: set[str] = set()

        # Walk oldest-first so chat order is preserved into queue:incoming.
        for msg in reversed(messages):
            msg_id = msg.get("id")
            created = _parse_created(msg.get("created"))
            if created is not None:
                if newest is None or created > newest:
                    newest = created
                    newest_ids = {msg_id} if msg_id else set()
                elif created == newest and msg_id:
                    newest_ids.add(msg_id)
                if hw_time is not None:
                    if created < hw_time:
                        # Already walked in an earlier cycle — skip without a
                        # Redis roundtrip, and immune to seen-key loss.
                        continue
                    if created == hw_time and msg_id in hw_ids:
                        continue
            await self._maybe_process(msg)

        if newest is not None:
            if hw_time is not None and newest == hw_time:
                self._room_high_water[room_id] = (newest, hw_ids | newest_ids)
            elif hw_time is None or newest > hw_time:
                self._room_high_water[room_id] = (newest, newest_ids)

    async def _maybe_process(self, msg: dict[str, Any]) -> None:
        msg_id = msg.get("id")
        person_id = msg.get("personId")
        room_type = msg.get("roomType")
        created = msg.get("created")
        if not msg_id:
            return
        # Ignore the bot's own messages.
        if person_id == self.settings.WEBEX_BOT_ID:
            return
        # v1: DM only.
        if room_type != "direct":
            return
        # Ignore anything that existed before the adapter started — prevents
        # replaying ancient history on a fresh boot.
        if created:
            ts = _parse_created(created)
            if ts is not None and ts < self._started_at:
                return

        start = time.perf_counter()
        # Idempotency: Redis SADD; if already seen, skip. In polling mode the
        # recv loop re-reads each room's recent messages every cycle, so
        # already-seen ids are the COMMON case — metric + debug log only; an
        # audit row per re-poll would flood audit.events (~35k rows/day).
        if await self.streams.seen_message(msg_id):
            metrics.recv_total.labels(result="duplicate").inc()
            log.debug("webex_message_duplicate", webex_message_id=msg_id)
            return

        request_id = str(ULID())
        text_body = msg.get("text") or ""
        entry = {
            "request_id": request_id,
            "webex_message_id": msg_id,
            "webex_thread_id": msg.get("roomId", ""),
            "person_id": person_id or "",
            "person_email": msg.get("personEmail", ""),
            "text": text_body,
            "ts": created or datetime.now(timezone.utc).isoformat(),
        }
        # The chat trace starts HERE (explainer §4.1: "the first app in the
        # journey receives no context, so it creates a new trace ID").
        # Polling Webex has no incoming request to hang a span on, so this is
        # a hand-written root span; the XADD below carries its context to the
        # worker inside the stream entry.
        with telemetry.root_span(
            "webex receive",
            kind=telemetry.SpanKind.CONSUMER,
            se__request_id=request_id,
            messaging__system="webex",
            messaging__message__id=msg_id,
            gen_ai__conversation__id=msg.get("roomId") or None,
            enduser__id=msg.get("personEmail") or None,
            se__message__length=len(text_body),
        ) as span:
            if genai.capture_content():
                span.set_attribute("se.message.text", text_body[: genai.content_max_chars()])
            await self._enqueue(entry, msg, msg_id, request_id, text_body, span, start)

    async def _enqueue(
        self,
        entry: dict[str, str],
        msg: dict[str, Any],
        msg_id: str,
        request_id: str,
        text_body: str,
        span: telemetry.Span,
        start: float,
    ) -> None:
        try:
            with telemetry.produce_span(
                self.settings.INCOMING_STREAM, entry, se__request_id=request_id
            ):
                await self.streams.xadd_incoming(entry)
            metrics.recv_total.labels(result="ok").inc()
            await self.audit.write(
                request_id=request_id,
                action="webex_message_received",
                result="ok",
                resource=msg.get("roomId"),
                actor_email=msg.get("personEmail"),
                payload={
                    "webex_message_id": msg_id,
                    "text_length": len(text_body),
                },
            )
            log.info(
                "webex_message_enqueued",
                request_id=request_id,
                person_email=msg.get("personEmail"),
            )
        except Exception as e:
            metrics.recv_total.labels(result="error").inc()
            await self.audit.write(
                request_id=request_id,
                action="webex_message_received",
                result="error",
                resource=msg.get("roomId"),
                payload={"webex_message_id": msg_id},
                error=str(e),
            )
            telemetry.mark_error(span, e)
            log.error("webex_xadd_failed", error=str(e))
        finally:
            metrics.recv_latency_seconds.observe(time.perf_counter() - start)
