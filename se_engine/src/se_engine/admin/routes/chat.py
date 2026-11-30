"""Webex-style chat-history viewer (read-only over Redis streams).

Two endpoints:
  GET /api/chat/threads
       → distinct (webex_thread_id, person_email) tuples in queue:incoming.
  GET /api/chat/threads/{thread_id}/messages?count=20[&before_id=<id>]
       → paged turns, oldest-first within the page, joining queue:outgoing
         by request_id.

Implementation per architecture/07-admin-portal.md § Chat-history viewer.
v1 walks queue:incoming with bounded XRANGE / XREVRANGE; we accept slow
pages for low-density threads as a known limitation. The in-process
cache for the thread list is TTL-bounded.

Hard rule (from 01-overview.md):  the portal NEVER XADD/XDEL/XTRIM/XACK
on queue:incoming or queue:outgoing. Only XREVRANGE/XRANGE/XLEN.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import metrics
from ..route_helpers import write_audit

router = APIRouter(prefix="/api/chat")


# Module-level caches. Recreated when the process restarts.
_thread_cache: dict[str, Any] = {"threads": [], "expires_at": 0.0}
_thread_cache_lock = asyncio.Lock()

# request_id → outgoing_id LRU. Populated by an opportunistic
# XREVRANGE queue:outgoing scan on first chat-history call.
_outgoing_lru: "OrderedDict[str, str]" = OrderedDict()
_outgoing_lru_lock = asyncio.Lock()
_OUTGOING_LRU_MAX = 10_000
_outgoing_last_scan_at: float = 0.0


def reset_caches() -> None:
    """Clear module-level caches. Used by tests so each app/test gets a
    clean slate. In production this is never called — caches naturally
    rebuild on the next request after process restart.
    """
    global _outgoing_last_scan_at
    _thread_cache["threads"] = []
    _thread_cache["expires_at"] = 0.0
    _outgoing_lru.clear()
    _outgoing_last_scan_at = 0.0


# ────────── GET /api/chat/threads ──────────


@router.get("/threads")
async def list_threads(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    redis = request.app.state.redis

    now = time.time()
    async with _thread_cache_lock:
        if _thread_cache["threads"] and _thread_cache["expires_at"] > now:
            return JSONResponse({"threads": _thread_cache["threads"]})

        threads = await _scan_threads(redis)
        _thread_cache["threads"] = threads
        _thread_cache["expires_at"] = now + settings.ADMIN_PORTAL_THREAD_CACHE_TTL_S
    return JSONResponse({"threads": threads})


async def _scan_threads(redis) -> list[dict[str, Any]]:  # type: ignore[no-untyped-def]
    """Walk queue:incoming once, group by webex_thread_id, keep latest entry
    per group. Caps at 5000 entries — beyond that we'd want the explicit
    chat:threads SET that the architecture doc defers to v2."""
    raw = await redis.xrange("queue:incoming", "-", "+", count=5000)
    by_thread: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for entry_id, fields in raw:
        fld = _decode_fields(fields)
        thread_id = fld.get("webex_thread_id", "")
        if not thread_id:
            continue
        eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
        counts[thread_id] = counts.get(thread_id, 0) + 1
        # The xrange returns oldest-first, so the last assignment wins
        # ⇒ "latest entry per thread."
        by_thread[thread_id] = {
            "webex_thread_id": thread_id,
            "person_email": fld.get("person_email", ""),
            "last_text": _truncate(fld.get("text", ""), 120),
            "last_ts": fld.get("ts", ""),
            "last_entry_id": eid,
        }
    threads = [
        {**v, "turn_count": counts.get(v["webex_thread_id"], 0)}
        for v in by_thread.values()
    ]
    threads.sort(key=lambda t: t["last_entry_id"], reverse=True)
    for t in threads:
        t.pop("last_entry_id", None)
    return threads


# ────────── GET /api/chat/threads/{id}/messages ──────────


@router.get("/threads/{webex_thread_id}/messages")
async def thread_messages(
    webex_thread_id: str, request: Request
) -> JSONResponse:
    settings = request.app.state.settings
    redis = request.app.state.redis

    qp = request.query_params
    try:
        count = int(qp.get("count", "20"))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "count must be an integer"},
        )
    count = max(1, min(count, 100))
    before_id = qp.get("before_id")

    # Make sure the outgoing-LRU is warm. Cheap on subsequent calls.
    await _ensure_outgoing_lru(redis)

    turns, oldest_id, has_more, person_email = await _page_thread(
        redis,
        webex_thread_id=webex_thread_id,
        count=count,
        before_id=before_id,
        outgoing_lookahead_s=settings.ADMIN_PORTAL_REQUEST_ID_OUTGOING_LOOKAHEAD_S,
    )

    metrics.chat_page_size.labels(thread=webex_thread_id).observe(len(turns))
    await write_audit(
        request, action="chat_view", result="ok",
        resource=f"thread:{webex_thread_id}",
        payload={"count": count, "before_id": before_id,
                 "returned": len(turns), "has_more": has_more},
    )

    if not turns and before_id is None:
        # Empty thread → 404 so the SPA renders the not-found state.
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": webex_thread_id},
        )

    return JSONResponse({
        "thread_id": webex_thread_id,
        "person_email": person_email,
        "turns": turns,
        "oldest_id": oldest_id,
        "has_more": has_more,
    })


# ────────── paging algorithm ──────────


async def _page_thread(
    redis,  # type: ignore[no-untyped-def]
    *,
    webex_thread_id: str,
    count: int,
    before_id: str | None,
    outgoing_lookahead_s: int,
) -> tuple[list[dict[str, Any]], str | None, bool, str]:
    """Return at most `count` turns matching `webex_thread_id`.

    Iterates queue:incoming with XREVRANGE in batches of count*2, filtering
    by webex_thread_id. Stops when count turns collected OR stream
    exhausted. Joins paired queue:outgoing via the LRU + on-demand probe.
    """
    incoming_turns: list[dict[str, Any]] = []
    cursor: str = before_id or "+"
    person_email = ""
    has_more = False
    safety_iter = 0
    SAFETY_MAX_ITERS = 50

    while len(incoming_turns) < count and safety_iter < SAFETY_MAX_ITERS:
        safety_iter += 1
        # XREVRANGE end-start. We pass an inclusive `min='-'` and exclusive
        # `max=cursor`. To advance strictly *before* the previous cursor on
        # re-entry, we use `(<cursor>` (XREVRANGE exclusive syntax).
        if cursor in ("+",):
            max_arg: str = "+"
        else:
            max_arg = f"({cursor}"
        raw = await redis.xrevrange("queue:incoming", max_arg, "-", count=count * 2)
        if not raw:
            break
        last_in_batch_id: str | None = None
        any_match = False
        for entry_id, fields in raw:
            eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
            last_in_batch_id = eid
            fld = _decode_fields(fields)
            if fld.get("webex_thread_id") != webex_thread_id:
                continue
            any_match = True
            if not person_email and fld.get("person_email"):
                person_email = fld["person_email"]
            request_id = fld.get("request_id", "")
            outgoing_id, bot_markdown = await _lookup_outgoing(
                redis, request_id, fld.get("ts", ""), outgoing_lookahead_s
            )
            incoming_turns.append({
                "request_id": request_id,
                "ts": fld.get("ts", ""),
                "user_text": fld.get("text", ""),
                "bot_markdown": bot_markdown,
                "incoming_id": eid,
                "outgoing_id": outgoing_id,
            })
            if len(incoming_turns) >= count:
                break
        if last_in_batch_id is None:
            break
        cursor = last_in_batch_id
        if not any_match and len(raw) < count * 2:
            # Stream exhausted with no matches → stop.
            break
        if len(raw) < count * 2:
            # Reached the start of the stream during this batch.
            break

    # incoming_turns is newest-first because of XREVRANGE; flip to
    # oldest-first within the page so the SPA appends-at-top during paging.
    incoming_turns.reverse()

    if incoming_turns:
        oldest_id = incoming_turns[0]["incoming_id"]
    else:
        oldest_id = None

    # has_more: were there still XREVRANGE results before our oldest_id?
    if oldest_id is not None:
        probe = await redis.xrevrange(
            "queue:incoming", f"({oldest_id}", "-", count=1
        )
        has_more = bool(probe)

    return incoming_turns, oldest_id, has_more, person_email


async def _ensure_outgoing_lru(redis) -> None:  # type: ignore[no-untyped-def]
    """Warm the request_id → outgoing_id LRU once per ~30s."""
    global _outgoing_last_scan_at
    now = time.time()
    if now - _outgoing_last_scan_at < 30:
        return
    async with _outgoing_lru_lock:
        if now - _outgoing_last_scan_at < 30:
            return
        # Cap at 1000 to keep startup cheap; on-demand lookups fill gaps.
        raw = await redis.xrevrange("queue:outgoing", "+", "-", count=1000)
        for entry_id, fields in raw:
            eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
            fld = _decode_fields(fields)
            rid = fld.get("request_id")
            if rid:
                _outgoing_lru[rid] = eid
        # Evict to cap.
        while len(_outgoing_lru) > _OUTGOING_LRU_MAX:
            _outgoing_lru.popitem(last=False)
        _outgoing_last_scan_at = now


async def _lookup_outgoing(
    redis, request_id: str, incoming_ts: str, lookahead_s: int  # type: ignore[no-untyped-def]
) -> tuple[str | None, str | None]:
    """Find the outgoing entry id + markdown for a given request_id.

    LRU hit → fetch the single entry by id. Miss → scan a small window of
    queue:outgoing around the incoming ts. None if no reply yet (in-flight
    or rate-limited)."""
    if not request_id:
        return None, None

    eid = _outgoing_lru.get(request_id)
    if eid is not None:
        markdown = await _markdown_at(redis, eid)
        if markdown is not None:
            return eid, markdown
        # Cache hit but the entry has been trimmed away — fall through.

    # On-demand scan: XRANGE queue:outgoing with a small count, looking
    # for our request_id. We don't have a precise time window without
    # converting ts→stream-id, so we just scan from "-" up to a count cap.
    raw = await redis.xrange("queue:outgoing", "-", "+", count=2000)
    for entry_id, fields in raw:
        eid_b = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
        fld = _decode_fields(fields)
        if fld.get("request_id") == request_id:
            async with _outgoing_lru_lock:
                _outgoing_lru[request_id] = eid_b
                while len(_outgoing_lru) > _OUTGOING_LRU_MAX:
                    _outgoing_lru.popitem(last=False)
            return eid_b, fld.get("markdown", "")
    return None, None


async def _markdown_at(redis, entry_id: str) -> str | None:  # type: ignore[no-untyped-def]
    raw = await redis.xrange("queue:outgoing", min=entry_id, max=entry_id, count=1)
    if not raw:
        return None
    _eid, fields = raw[0]
    fld = _decode_fields(fields)
    return fld.get("markdown", "")


# ────────── helpers ──────────


def _decode_fields(fields) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return {
        (k.decode() if isinstance(k, bytes) else k):
        (v.decode() if isinstance(v, bytes) else v)
        for k, v in fields.items()
    }


def _truncate(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"
