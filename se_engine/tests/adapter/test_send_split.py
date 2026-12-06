"""Outbound length safety net: Webex 400s markdown over ~7439 chars, which
used to DLQ the reply and leave the bot silent. Oversized replies must be
split at paragraph boundaries into sequential chunks, each <= 7000."""

from __future__ import annotations

from typing import Any

import fakeredis.aioredis
import pytest

from se_engine.adapter.config import Settings
from se_engine.adapter.streams import Streams
from se_engine.adapter.webex_send import MAX_MARKDOWN_CHARS, WebexSend, split_markdown


# ────────── split_markdown ──────────


def test_short_message_is_a_single_unchanged_chunk() -> None:
    assert split_markdown("hello **world**") == ["hello **world**"]


def test_exactly_at_limit_is_not_split() -> None:
    text = "a" * MAX_MARKDOWN_CHARS
    assert split_markdown(text) == [text]


def test_splits_at_paragraph_boundaries() -> None:
    paragraphs = [f"paragraph {i} " + "x" * 900 for i in range(12)]  # ~11k total
    text = "\n\n".join(paragraphs)
    chunks = split_markdown(text)
    assert len(chunks) > 1
    assert all(len(c) <= MAX_MARKDOWN_CHARS for c in chunks)
    # every paragraph survives intact, in exactly one chunk, in order
    reassembled = "\n\n".join(chunks)
    assert [p for p in reassembled.split("\n\n") if p] == paragraphs
    for p in paragraphs:
        assert sum(c.count(p) for c in chunks) == 1


def test_falls_back_to_newline_boundaries() -> None:
    lines = [f"line {i} " + "y" * 200 for i in range(50)]  # ~10k, no blank lines
    text = "\n".join(lines)
    chunks = split_markdown(text)
    assert len(chunks) > 1
    assert all(len(c) <= MAX_MARKDOWN_CHARS for c in chunks)
    reassembled_lines = [ln for c in chunks for ln in c.split("\n")]
    assert reassembled_lines == lines  # no line was cut mid-way


def test_hard_split_when_no_boundaries_exist() -> None:
    text = "z" * 15_000
    chunks = split_markdown(text)
    assert [len(c) for c in chunks] == [7000, 7000, 1000]
    assert "".join(chunks) == text  # order + content preserved


def _now_id() -> str:
    """A stream entry id as Redis makes them: the current time in milliseconds."""
    import time

    return f"{int(time.time() * 1000)}-0"


# ────────── _handle_entry sends chunks in order ──────────


def _settings() -> Settings:
    return Settings(_env_file=None, WEBEX_BOT_TOKEN="t", WEBEX_BOT_ID="BOT")


class _RecordingAudit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def write(self, **kw: Any) -> None:
        self.rows.append(kw)

    async def aclose(self) -> None:
        pass


@pytest.fixture
def redis():
    return fakeredis.aioredis.FakeRedis()


@pytest.fixture
def sender(redis):
    settings = _settings()
    send = WebexSend(settings, Streams(settings, redis), _RecordingAudit(), "test")
    sent: list[tuple[str, str, str]] = []

    async def _fake_send(to_email: str, markdown: str, to_room: str = "") -> None:
        sent.append((to_email, markdown, to_room))

    send._send_with_retries = _fake_send  # type: ignore[method-assign]
    send._sent = sent  # type: ignore[attr-defined]
    return send


async def test_long_reply_sent_as_ordered_chunks_one_audit_row(sender) -> None:
    paragraphs = [f"p{i} " + "x" * 900 for i in range(12)]
    markdown = "\n\n".join(paragraphs)
    await sender._handle_entry(
        _now_id(),
        {b"request_id": b"r1", b"to_person_email": b"u@x.test", b"markdown": markdown.encode()},
    )
    sent = sender._sent
    assert len(sent) == len(split_markdown(markdown)) > 1
    assert all(len(m) <= MAX_MARKDOWN_CHARS for _, m, _ in sent)
    assert all(dest == "u@x.test" for dest, _, _ in sent)
    assert "\n\n".join(m for _, m, _ in sent) == markdown  # order preserved
    [row] = sender.audit.rows  # one audit row per ENTRY, not per chunk
    assert row["payload"] == {"text_length": len(markdown), "chunks": len(sent)}


async def test_short_reply_still_single_send(sender) -> None:
    await sender._handle_entry(
        _now_id(),
        {b"request_id": b"r1", b"to_person_email": b"u@x.test", b"markdown": b"short reply"},
    )
    assert sender._sent == [("u@x.test", "short reply", "")]
    assert sender.audit.rows[0]["payload"]["chunks"] == 1


async def test_room_destination_preserved_across_chunks(sender) -> None:
    markdown = "z" * 15_000
    await sender._handle_entry(
        _now_id(),
        {b"request_id": b"r1", b"to_room_id": b"ROOM9", b"markdown": markdown.encode()},
    )
    assert [room for _, _, room in sender._sent] == ["ROOM9"] * 3


async def test_internal_service_account_is_not_sent_to_webex(sender, redis) -> None:
    """svc-*@se-engine.internal can't be a Webex user: skip, audit, ACK."""
    settings = _settings()
    await Streams(settings, redis).ensure_outgoing_group()
    await sender._handle_entry(
        _now_id(),
        {b"request_id": b"r1", b"to_person_email": b"svc-tracing-traffic@se-engine.internal",
         b"markdown": b"reply"},
    )
    assert sender._sent == []
    [row] = sender.audit.rows
    assert row["action"] == "webex_message_skipped"
    assert row["payload"]["reason"] == "internal recipient"
    assert await redis.xlen(settings.DLQ_OUTGOING) == 0


async def test_a_message_queued_long_ago_is_dropped_not_sent(sender) -> None:
    """The bot was off for a while: its backlog must not reach people as a burst."""
    import time

    old = f"{int((time.time() - 2 * 3600) * 1000)}-0"
    await sender._handle_entry(
        old, {b"request_id": b"r9", b"to_person_email": b"u@x.test", b"markdown": b"stale nudge"}
    )
    assert sender._sent == []


async def test_a_dropped_stale_message_is_kept_in_the_dlq(sender) -> None:
    import time

    old = f"{int((time.time() - 2 * 3600) * 1000)}-0"
    await sender._handle_entry(old, {b"request_id": b"r8", b"to_person_email": b"u@x.test", b"markdown": b"old"})
    dlq = await sender.streams.redis.xrange(sender.settings.DLQ_OUTGOING)
    assert len(dlq) == 1 and b"stale" in dlq[0][1][b"error"]
