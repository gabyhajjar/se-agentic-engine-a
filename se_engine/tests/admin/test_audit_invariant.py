"""Audit invariant: every mutating route writes exactly one audit.events row.

Ported from the admin-portal integration suite to prove the app_admin
registry/identity/session/dashboard/DLQ CRUD surface moved into se_engine.admin
intact. The only substantive change vs the original: the prompt-reload /
authz-flush SPA routes now forward to the worker, so the downstream methods are
``worker_reload_prompts`` / ``worker_flush_authz`` (was ``ai_engine_*``).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio


def _now() -> Any:
    return datetime.now(timezone.utc)


async def _client(env: dict[str, Any]) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"],
    )


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


# ────────── tables ──────────


async def test_register_table_audits(env):
    env["session_factory"].enqueue(
        None,  # conflict check → no existing
        None,  # INSERT
        {
            "internal_name": "test_t",
            "sharepoint_file_id": "abc",
            "sharepoint_path": "/p",
            "sheet_name": "Sheet1",
            "pk_column": "id",
            "columns": [
                {"name": "id", "sql_type": "BIGINT", "nullable": False,
                 "source_header": "Id"}
            ],
            "last_seen_etag": None,
            "last_synced_at": None,
            "status": "pending",
            "created_at": _now(),
            "confirmed_at": None,
        },
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables",
            headers={"X-Request-ID": "01TEST_REG"},
            json={
                "internal_name": "test_t",
                "sharepoint_file_id": "abc",
                "sharepoint_path": "/p",
                "sheet_name": "Sheet1",
                "pk_column": "id",
                "columns": [
                    {"name": "id", "sql_type": "BIGINT", "nullable": False,
                     "source_header": "Id"}
                ],
            },
        )
    assert resp.status_code == 201, resp.text
    rows = _audit_for(env, "01TEST_REG")
    assert len(rows) == 1
    assert rows[0]["action"] == "register_table"
    assert rows[0]["resource"] == "table:test_t"
    assert rows[0]["result"] == "ok"
    assert rows[0]["actor_email"] == "admin"


async def test_confirm_table_audits(env):
    env["session_factory"].enqueue({"status": "pending"})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/projects/confirm",
            headers={"X-Request-ID": "01TEST_CONF"},
        )
    assert resp.status_code == 200, resp.text
    rows = _audit_for(env, "01TEST_CONF")
    assert len(rows) == 1
    assert rows[0]["action"] == "confirm_table"
    assert rows[0]["resource"] == "table:projects"


async def test_disable_table_audits(env):
    env["session_factory"].enqueue([{"internal_name": "projects"}])
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/projects/disable",
            headers={"X-Request-ID": "01TEST_DISABLE"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_DISABLE")
    assert len(rows) == 1
    assert rows[0]["action"] == "disable_table"


async def test_poll_now_audits_and_proxies(env):
    env["downstream"].expect("sync_detector_poll_now", {"queued": True})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/projects/poll-now",
            headers={"X-Request-ID": "01TEST_POLL"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_POLL")
    assert len(rows) == 1
    assert rows[0]["action"] == "poll_now"
    assert any(c[0] == "sync_detector_poll_now" for c in env["downstream"].calls)


async def test_reingest_audits_and_proxies(env):
    env["downstream"].expect("sync_ingester_reingest", {"queued": True})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/projects/reingest",
            headers={"X-Request-ID": "01TEST_REIN"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_REIN")
    assert len(rows) == 1
    assert rows[0]["action"] == "reingest"


# ────────── identity ──────────


async def test_patch_user_audits(env):
    env["session_factory"].enqueue({"id": 1})
    async with await _client(env) as c:
        resp = await c.patch(
            "/api/users/alice@x.com",
            headers={"X-Request-ID": "01TEST_PATCH"},
            json={"active": False},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_PATCH")
    assert len(rows) == 1
    assert rows[0]["action"] == "update_user"
    assert rows[0]["resource"] == "user:alice@x.com"


async def test_assign_role_audits(env):
    env["session_factory"].enqueue(1, 1, None)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/users/alice@x.com/roles/analyst",
            headers={"X-Request-ID": "01TEST_ASSIGN"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_ASSIGN")
    assert len(rows) == 1
    assert rows[0]["action"] == "assign_role"
    assert rows[0]["payload"] == {"role": "analyst"}


async def test_create_role_audits(env):
    env["session_factory"].enqueue(None)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/roles",
            headers={"X-Request-ID": "01TEST_CROLE"},
            json={"name": "analyst", "description": "x"},
        )
    assert resp.status_code == 201
    rows = _audit_for(env, "01TEST_CROLE")
    assert len(rows) == 1
    assert rows[0]["action"] == "create_role"
    assert rows[0]["resource"] == "role:analyst"


async def test_create_permission_audits(env):
    env["session_factory"].enqueue(1, {"id": 42})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/permissions",
            headers={"X-Request-ID": "01TEST_CPERM"},
            json={"role_name": "analyst", "action": "read",
                  "resource_pattern": "table:*"},
        )
    assert resp.status_code == 201
    rows = _audit_for(env, "01TEST_CPERM")
    assert len(rows) == 1
    assert rows[0]["action"] == "create_permission"


# ────────── sessions ──────────


async def test_clear_session_audits(env):
    redis = env["redis"]
    await redis.hset("session:webex:T1", mapping={"actor_email": "alice@x"})
    async with await _client(env) as c:
        resp = await c.delete(
            "/api/sessions/T1",
            headers={"X-Request-ID": "01TEST_CLEAR"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_CLEAR")
    assert len(rows) == 1
    assert rows[0]["action"] == "clear_session"


# ────────── prompts + authz (now forward to worker) ──────────


async def test_reload_prompts_audits(env):
    env["downstream"].expect("worker_reload_prompts", {"status": "noop"})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/prompts/reload",
            headers={"X-Request-ID": "01TEST_RELOAD"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_RELOAD")
    assert len(rows) == 1
    assert rows[0]["action"] == "reload_prompts"
    assert any(c[0] == "worker_reload_prompts" for c in env["downstream"].calls)


async def test_authz_flush_audits(env):
    env["downstream"].expect("worker_flush_authz", {"status": "ok"})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/authz/flush",
            headers={"X-Request-ID": "01TEST_FLUSH"},
            json={"email": "alice@x"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_FLUSH")
    assert len(rows) == 1
    assert rows[0]["action"] == "authz_flush"
    assert any(c[0] == "worker_flush_authz" for c in env["downstream"].calls)


# ────────── DLQ replay ──────────


async def test_dlq_replay_audits(env):
    redis = env["redis"]
    entry_id = await redis.xadd(
        "dlq:queue:writeback",
        {"request_id": "abc", "table": "x", "op": "insert",
         "row": "{}", "error": "boom", "attempts": "1"},
    )
    eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id

    async with await _client(env) as c:
        resp = await c.post(
            "/api/dlq/dlq:queue:writeback/replay",
            headers={"X-Request-ID": "01TEST_DLQ"},
            json={"entry_id": eid},
        )
    assert resp.status_code == 200, resp.text
    rows = _audit_for(env, "01TEST_DLQ")
    assert len(rows) == 1
    assert rows[0]["action"] == "replay_dlq"
    assert (await redis.xlen("queue:writeback")) == 1
    assert (await redis.xlen("dlq:queue:writeback")) == 0


# ────────── dashboards ──────────


async def test_force_delete_dashboard_audits(env):
    env["session_factory"].enqueue([{"title": "Q3 review"}])
    async with await _client(env) as c:
        resp = await c.delete(
            "/api/dashboards/00000000-0000-0000-0000-000000000000",
            headers={"X-Request-ID": "01TEST_DASHDEL"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_DASHDEL")
    assert len(rows) == 1
    assert rows[0]["action"] == "force_delete_dashboard"


# ────────── read invariant ──────────


async def test_get_tables_does_not_audit(env):
    env["session_factory"].enqueue([])
    async with await _client(env) as c:
        resp = await c.get("/api/tables", headers={"X-Request-ID": "01TEST_LIST"})
    assert resp.status_code == 200
    assert _audit_for(env, "01TEST_LIST") == []


async def test_privileged_read_audit_search_does_audit(env):
    env["session_factory"].enqueue([])
    async with await _client(env) as c:
        resp = await c.get(
            "/api/audit?limit=10",
            headers={"X-Request-ID": "01TEST_AUDIT_GET"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_AUDIT_GET")
    assert len(rows) == 1
    assert rows[0]["action"] == "audit_search"


async def test_privileged_read_chat_view_does_audit(env):
    redis = env["redis"]
    await redis.xadd(
        "queue:incoming",
        {"request_id": "01R1", "webex_thread_id": "T1",
         "person_email": "alice@x", "text": "hi",
         "ts": "2026-05-21T10:00:00Z"},
    )
    async with await _client(env) as c:
        resp = await c.get(
            "/api/chat/threads/T1/messages?count=5",
            headers={"X-Request-ID": "01TEST_CHAT_GET"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01TEST_CHAT_GET")
    assert len(rows) == 1
    assert rows[0]["action"] == "chat_view"
    assert rows[0]["resource"] == "thread:T1"
