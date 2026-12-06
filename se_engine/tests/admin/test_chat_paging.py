"""Chat-history paging algorithm — uses FakeRedis + synthetic streams.

Verifies the read-only chat viewer moved intact into se_engine.admin:
- single-page happy path
- scroll-back (before_id) returns strictly older + no overlap
- has_more=False at end of history
- missing outgoing pair → bot_markdown=null
"""

from __future__ import annotations

from types import SimpleNamespace

import fakeredis.aioredis
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from se_engine.admin.audit import NullAuditWriter
from se_engine.admin.routes.chat import router as chat_router


@pytest_asyncio.fixture
async def app_with_streams():
    redis = fakeredis.aioredis.FakeRedis()

    for i in range(25):
        ts = f"2026-05-21T10:{i:02d}:00Z"
        rid = f"01TEST_REQ_{i:03d}"
        await redis.xadd(
            "queue:incoming",
            {
                "request_id": rid,
                "webex_message_id": f"msg-{i}",
                "webex_thread_id": "thread-A",
                "person_id": "p-1",
                "person_email": "alice@cisco.com",
                "text": f"user message #{i}",
                "ts": ts,
            },
        )
        if i < 24:
            await redis.xadd(
                "queue:outgoing",
                {
                    "request_id": rid,
                    "to_person_email": "alice@cisco.com",
                    "markdown": f"bot reply #{i}",
                    "ts": ts,
                },
            )
        if i % 3 == 0:
            await redis.xadd(
                "queue:incoming",
                {
                    "request_id": f"01TEST_REQ_B_{i:03d}",
                    "webex_message_id": f"msg-B-{i}",
                    "webex_thread_id": "thread-B",
                    "person_id": "p-2",
                    "person_email": "bob@cisco.com",
                    "text": f"bob says {i}",
                    "ts": ts,
                },
            )

    app = FastAPI()
    app.include_router(chat_router)
    app.state.redis = redis
    app.state.audit = NullAuditWriter()
    app.state.settings = SimpleNamespace(
        ADMIN_PORTAL_THREAD_CACHE_TTL_S=60,
        ADMIN_PORTAL_REQUEST_ID_OUTGOING_LOOKAHEAD_S=30,
    )

    @app.middleware("http")
    async def fake_actor(request, call_next):
        request.state.actor_email = "admin"
        request.state.request_id = "01TEST_RID"
        return await call_next(request)

    try:
        yield app, redis
    finally:
        await redis.aclose()


@pytest.mark.asyncio
async def test_list_threads_returns_both_threads(app_with_streams):
    app, _ = app_with_streams
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        resp = await c.get("/api/chat/threads")
    assert resp.status_code == 200
    threads = resp.json()["threads"]
    ids = {t["webex_thread_id"] for t in threads}
    assert ids == {"thread-A", "thread-B"}
    a = next(t for t in threads if t["webex_thread_id"] == "thread-A")
    assert a["person_email"] == "alice@cisco.com"
    assert a["turn_count"] == 25


@pytest.mark.asyncio
async def test_first_page_returns_newest_5(app_with_streams):
    app, _ = app_with_streams
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        resp = await c.get("/api/chat/threads/thread-A/messages?count=5")
    body = resp.json()
    assert resp.status_code == 200
    assert len(body["turns"]) == 5
    assert body["turns"][-1]["request_id"] == "01TEST_REQ_024"
    assert body["turns"][-1]["bot_markdown"] is None
    assert body["turns"][0]["request_id"] == "01TEST_REQ_020"
    assert body["has_more"] is True
    assert body["oldest_id"]


@pytest.mark.asyncio
async def test_paged_scrollback_no_overlap_strictly_older(app_with_streams):
    app, _ = app_with_streams
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        p1 = (await c.get("/api/chat/threads/thread-A/messages?count=5")).json()
        p2 = (await c.get(f"/api/chat/threads/thread-A/messages?count=5&before_id={p1['oldest_id']}")).json()
    p1_ids = {t["incoming_id"] for t in p1["turns"]}
    p2_ids = {t["incoming_id"] for t in p2["turns"]}
    assert p1_ids.isdisjoint(p2_ids)
    assert all(t["incoming_id"] < p1["oldest_id"] for t in p2["turns"])
    assert p2["has_more"] is True


@pytest.mark.asyncio
async def test_end_of_history_sets_has_more_false(app_with_streams):
    app, _ = app_with_streams
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        before = None
        last = None
        for _ in range(10):
            url = "/api/chat/threads/thread-A/messages?count=10"
            if before:
                url += f"&before_id={before}"
            r = (await c.get(url)).json()
            last = r
            if not r["has_more"]:
                break
            before = r["oldest_id"]
    assert last is not None
    assert last["has_more"] is False
    assert last["turns"][0]["request_id"] == "01TEST_REQ_000"


@pytest.mark.asyncio
async def test_unknown_thread_returns_404(app_with_streams):
    app, _ = app_with_streams
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        resp = await c.get("/api/chat/threads/does-not-exist/messages?count=5")
    assert resp.status_code == 404
