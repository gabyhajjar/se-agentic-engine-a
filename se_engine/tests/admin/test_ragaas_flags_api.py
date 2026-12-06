"""Route tests for /api/ragaas-flags: list, create (live table + never-ingest
guardrail), edit (re-sync marker on governance fields), and the audit
invariant (P8-7 R1.6)."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio

FLAGS_BODY = {
    "table_name": "prevention_patterns",
    "title_template": "{title}",
    "doc_template": "# {title}\nSymptom: {symptom}",
    "accesslevel": ["se", "se_manager"],
}


async def _client(env: dict[str, Any], auth: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"] if auth else None,
    )


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


async def test_list_flags_decodes_json_fields(env):
    env["session_factory"].enqueue(
        [{"table_name": "prevention_patterns", "opt_in": True,
          "collection": "prevention_patterns", "title_template": "{title}",
          "doc_template": "# {title}", "description_template": "",
          "row_filter": "[]", "accesslevel": '["se", "se_manager"]',
          "doctype": "prevention_pattern",
          "last_synced_at": None, "updated_at": None}]
    )
    async with await _client(env) as c:
        resp = await c.get("/api/ragaas-flags")
    assert resp.status_code == 200
    flags = resp.json()["flags"]
    assert flags[0]["accesslevel"] == ["se", "se_manager"]
    assert flags[0]["row_filter"] == []


async def test_create_flags_ok_audits(env):
    # Query order: registry status check, conflict check, INSERT.
    env["session_factory"].enqueue("live", None, None)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/ragaas-flags",
            headers={"X-Request-ID": "01RAG_ADD"},
            json=FLAGS_BODY,
        )
    assert resp.status_code == 201, resp.text
    assert resp.json()["collection"] == "prevention_patterns"
    rows = _audit_for(env, "01RAG_ADD")
    assert len(rows) == 1
    assert rows[0]["action"] == "ragaas_flags_create"
    assert rows[0]["result"] == "ok"


async def test_create_never_ingest_table_denied(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/ragaas-flags",
            json=dict(FLAGS_BODY, table_name="funnel"),
        )
    assert resp.status_code == 400
    assert "never-ingest" in resp.json()["message"]
    rows = [r for r in env["audit"].rows
            if r.get("action") == "ragaas_flags_create"]
    assert rows and rows[-1]["result"] == "denied"


async def test_create_non_live_table_400(env):
    env["session_factory"].enqueue("pending")
    async with await _client(env) as c:
        resp = await c.post("/api/ragaas-flags", json=FLAGS_BODY)
    assert resp.status_code == 400
    assert "live" in resp.json()["message"]


async def test_create_blank_template_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/ragaas-flags",
            json=dict(FLAGS_BODY, title_template="   "),
        )
    assert resp.status_code == 400
    assert "non-empty" in resp.json()["message"]


async def test_edit_accesslevel_marks_resync(env):
    env["session_factory"].enqueue("prevention_patterns")
    async with await _client(env) as c:
        resp = await c.put(
            "/api/ragaas-flags/prevention_patterns",
            headers={"X-Request-ID": "01RAG_EDIT"},
            json={"accesslevel": ["se_manager"]},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["resync_required"] is True
    # Invariant 4: the UPDATE must clear last_synced_at.
    updates = env["session_factory"].statements("UPDATE app.ragaas_flags")
    assert updates and "last_synced_at = NULL" in updates[-1][0]
    rows = _audit_for(env, "01RAG_EDIT")
    assert rows[0]["payload"]["resync_required"] is True


async def test_edit_opt_in_only_does_not_resync(env):
    env["session_factory"].enqueue("prevention_patterns")
    async with await _client(env) as c:
        resp = await c.put(
            "/api/ragaas-flags/prevention_patterns", json={"opt_in": False}
        )
    assert resp.status_code == 200
    assert resp.json()["resync_required"] is False
    updates = env["session_factory"].statements("UPDATE app.ragaas_flags")
    assert updates and "last_synced_at = NULL" not in updates[-1][0]


async def test_edit_opt_in_true_on_never_ingest_denied(env):
    async with await _client(env) as c:
        resp = await c.put("/api/ragaas-flags/tac_cases", json={"opt_in": True})
    assert resp.status_code == 400
    assert "never-ingest" in resp.json()["message"]


async def test_edit_unknown_table_404(env):
    env["session_factory"].enqueue(None)
    async with await _client(env) as c:
        resp = await c.put(
            "/api/ragaas-flags/nope", json={"doc_template": "# x"}
        )
    assert resp.status_code == 404


async def test_unauthenticated_401(env):
    async with await _client(env, auth=False) as c:
        resp = await c.get("/api/ragaas-flags")
    assert resp.status_code == 401
