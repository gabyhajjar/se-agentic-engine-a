"""Webex outbound: consume queue:outgoing → POST /v1/messages.

Token-bucket limited to SEND_RATE_PER_SECOND. 429 → respect Retry-After and
requeue. Non-429 4xx → DLQ. 5xx/network → retry up to SEND_RETRY_MAX, then DLQ.
"""

from __future__ import annotations

import asyncio
import time

import httpx
import structlog
from redis.exceptions import TimeoutError as RedisTimeoutError

from se_engine.audit import AuditWriter

from . import metrics
from se_engine import telemetry
from .config import Settings
from .errors import WebexRateLimited, WebexSendError
from .streams import Streams

log = structlog.get_logger(__name__)


def _age_seconds(entry_id: str) -> float | None:
    """A stream entry id starts with the millisecond time it was added."""
    try:
        return time.time() - int(str(entry_id).split("-", 1)[0]) / 1000
    except ValueError:
        return None

# Webex rejects markdown over ~7439 chars with a 400, which would DLQ the
# reply and leave the bot silent. Stay comfortably under it and split.
MAX_MARKDOWN_CHARS = 7000


def split_markdown(markdown: str, limit: int = MAX_MARKDOWN_CHARS) -> list[str]:
    """Split oversized markdown into ordered chunks, each ``<= limit``.

    Prefers paragraph boundaries ("\\n\\n"), falls back to single newlines,
    then to a hard split. Short messages come back as a single chunk.
    """
    if len(markdown) <= limit:
        return [markdown]
    chunks: list[str] = []
    remaining = markdown
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = window.rfind("\n\n")
        if cut <= 0:
            cut = window.rfind("\n")
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return [c for c in chunks if c.strip()]


class _RateLimiter:
    """Simple token bucket. Capacity = rate (so 1-second burst is allowed)."""

    def __init__(self, rate_per_second: int) -> None:
        self.rate = float(rate_per_second)
        self._tokens = float(rate_per_second)
        self._last = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                self._tokens = min(self.rate, self._tokens + (now - self._last) * self.rate)
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait = (1.0 - self._tokens) / self.rate
            await asyncio.sleep(min(wait, 1.0))


class WebexSend:
    def __init__(
        self, settings: Settings, streams: Streams, audit: AuditWriter, consumer_name: str
    ) -> None:
        self.settings = settings
        self.streams = streams
        self.audit = audit
        self.consumer_name = consumer_name
        self._http = httpx.AsyncClient(
            base_url=settings.WEBEX_API_BASE,
            headers={"Authorization": f"Bearer {settings.WEBEX_BOT_TOKEN}"},
            timeout=30.0,
        )
        self._limiter = _RateLimiter(settings.SEND_RATE_PER_SECOND)
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    async def aclose(self) -> None:
        await self._http.aclose()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        await self.streams.ensure_outgoing_group()
        while not self._stop.is_set():
            try:
                entries = await self.streams.read_outgoing(self.consumer_name)
            except asyncio.CancelledError:
                raise
            except RedisTimeoutError:
                # Idle BLOCK read: no entries within the block window. Normal for a
                # quiet stream — redis-py surfaces the blocking read's own timeout as
                # an error; just re-issue it. A real outage raises ConnectionError,
                # which still hits the warn+backoff branch below.
                log.debug("xreadgroup_idle")
                continue
            except Exception as e:
                log.warning("xreadgroup_failed", error=str(e))
                await asyncio.sleep(1.0)
                continue
            for entry_id, fields in entries:
                await self._handle_entry(entry_id, fields)

    async def _handle_entry(self, entry_id: str, raw_fields: dict[bytes, bytes]) -> None:
        # The worker wrote a `traceparent` into the reply entry: this span is
        # the last leg of the chat trace (Webex in -> agent -> Webex out).
        with telemetry.consume_span(
            f"process {self.settings.OUTGOING_STREAM}",
            raw_fields,
            stream=self.settings.OUTGOING_STREAM,
            entry_id=entry_id,
        ) as span:
            await self._handle_entry_traced(entry_id, raw_fields, span)

    async def _handle_entry_traced(
        self, entry_id: str, raw_fields: dict[bytes, bytes], span: telemetry.Span
    ) -> None:
        fields = {
            (k.decode() if isinstance(k, bytes) else k):
            (v.decode() if isinstance(v, bytes) else v)
            for k, v in raw_fields.items()
        }
        request_id = fields.get("request_id", entry_id)
        age = _age_seconds(entry_id)
        max_age = getattr(self.settings, "OUTGOING_MAX_AGE_SECONDS", 1800)
        if age is not None and age > max_age:
            log.warning("outgoing_dropped_stale", entry_id=entry_id, request_id=request_id,
                        age_seconds=int(age), max_age_seconds=max_age)
            # Kept in the DLQ (portal: Queues) so an admin can still resend it.
            await self.streams.dlq_outgoing(fields, f"stale: queued {int(age)} s ago, limit {max_age} s")
            await self.streams.ack_outgoing(entry_id)
            metrics.send_total.labels(result="stale").inc()
            return
        to_email = fields.get("to_person_email", "")
        to_room = fields.get("to_room_id", "")
        markdown = fields.get("markdown", "")

        if (not to_email and not to_room) or not markdown:
            log.warning("outgoing_missing_fields", entry_id=entry_id)
            await self.streams.dlq_outgoing(
                fields, "missing to_person_email/to_room_id or markdown"
            )
            await self.streams.ack_outgoing(entry_id)
            metrics.send_total.labels(result="error").inc()
            return
        destination = to_email or f"room:{to_room}"

        # Service accounts (svc-*@se-engine.internal — /v1 principals and the
        # tracing demo's synthetic traffic) can never be Webex users: a send
        # would only 4xx and dead-letter. Record and acknowledge instead.
        if not to_room and to_email.lower().endswith(".internal"):
            span.set_attribute("se.webex.skipped", "internal recipient")
            metrics.send_total.labels(result="skipped").inc()
            await self.audit.write(
                request_id=request_id,
                action="webex_message_skipped",
                result="ok",
                resource=destination,
                actor_email=to_email,
                payload={"reason": "internal recipient", "text_length": len(markdown)},
            )
            await self.streams.ack_outgoing(entry_id)
            return

        # Oversized replies are split at paragraph boundaries and sent as
        # sequential messages. A mid-sequence failure requeues/DLQs ONLY the
        # UNSENT REMAINDER — already-delivered chunks must never be re-sent
        # (the user would see the top of the brief twice).
        chunks = split_markdown(markdown)
        sent = 0
        telemetry.set_attrs(
            span,
            se__request_id=request_id,
            se__webex__destination="room" if to_room else "direct",
            enduser__id=to_email or None,
            se__reply__length=len(markdown),
            se__reply__chunks=len(chunks),
        )
        try:
            for chunk in chunks:
                await self._send_with_retries(to_email, chunk, to_room=to_room)
                sent += 1
            metrics.send_total.labels(result="ok").inc()
            await self.audit.write(
                request_id=request_id,
                action="webex_message_sent",
                result="ok",
                resource=destination,
                actor_email=to_email or None,
                payload={"text_length": len(markdown), "chunks": len(chunks)},
            )
            await self.streams.ack_outgoing(entry_id)
        except WebexRateLimited as e:
            span.add_event(
                "webex.rate_limited",
                {"se.retry_after_s": e.retry_after_seconds, "se.chunks_sent": sent},
            )
            # ACK the entry and re-XADD what is still unsent after the
            # Retry-After window.
            remainder = "\n\n".join(chunks[sent:])
            metrics.send_total.labels(result="rate_limited").inc()
            await self.audit.write(
                request_id=request_id,
                action="webex_message_sent",
                result="rate_limited",
                resource=destination,
                payload={
                    "retry_after_seconds": e.retry_after_seconds,
                    "chunks_sent": sent,
                    "chunks_total": len(chunks),
                },
            )
            log.warning("webex_429_requeue", retry_after=e.retry_after_seconds,
                        chunks_sent=sent)
            await asyncio.sleep(min(e.retry_after_seconds, 60))
            await self.streams.redis.xadd(
                self.settings.OUTGOING_STREAM,
                {**{k: v for k, v in fields.items()}, "markdown": remainder},
                maxlen=self.settings.REDIS_STREAM_OUTGOING_MAXLEN,
                approximate=True,
            )
            await self.streams.ack_outgoing(entry_id)
        except WebexSendError as e:
            telemetry.mark_error(span, e)
            remainder = "\n\n".join(chunks[sent:])
            metrics.send_total.labels(result="error").inc()
            await self.audit.write(
                request_id=request_id,
                action="webex_message_sent",
                result="error",
                resource=destination,
                payload={
                    "status": e.status,
                    "chunks_sent": sent,
                    "chunks_total": len(chunks),
                },
                error=str(e),
            )
            await self.streams.dlq_outgoing(
                {**fields, "markdown": remainder}, str(e)
            )
            await self.streams.ack_outgoing(entry_id)

    async def _send_with_retries(
        self, to_email: str, markdown: str, to_room: str = ""
    ) -> None:
        # Group-space sends (P8-5): a room id targets a space; else a 1:1 DM.
        body = (
            {"roomId": to_room, "markdown": markdown}
            if to_room
            else {"toPersonEmail": to_email, "markdown": markdown}
        )
        attempts = 0
        backoff = 0.5
        while True:
            attempts += 1
            await self._limiter.acquire()
            try:
                resp = await self._http.post("/messages", json=body)
            except httpx.HTTPError as e:
                if attempts > self.settings.SEND_RETRY_MAX:
                    raise WebexSendError(0, f"transport: {e}") from e
                await asyncio.sleep(backoff)
                backoff *= 2
                continue

            if resp.status_code == 429:
                ra = resp.headers.get("Retry-After")
                retry_after = int(ra) if ra and ra.isdigit() else 30
                raise WebexRateLimited(retry_after)

            if 500 <= resp.status_code < 600:
                if attempts > self.settings.SEND_RETRY_MAX:
                    raise WebexSendError(resp.status_code, resp.text)
                await asyncio.sleep(backoff)
                backoff *= 2
                continue

            if resp.status_code >= 400:
                raise WebexSendError(resp.status_code, resp.text)

            return  # 2xx
