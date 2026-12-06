"""Route tests for /api/import-maps: list, create (live target_table +
header_map dict), edit, run + dry-run proxies, and the audit invariant."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from se_engine.admin.downstream import DownstreamError

pytestmark = pytest.mark.asyncio

SPEC = {
    "target_table": "funnel",
    "header_map": {"Opportunity Name": "deal_name", "Stage": "stage"},
    "source": {"folder": "/imports/sfdc", "filename_glob": "*.xlsx"},
}


async def _client(env: dict[str, Any], auth: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"] if auth else None,
    )


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


async def test_list_maps_decodes_spec(env):
    env["session_factory"].enqueue(
        [{"name": "sfdc_funnel", "enabled": True,
          "spec": '{"target_table": "funnel", "header_map": {}}',
          "updated_by": None, "updated_at": None}]
    )
    async with await _client(env) as c:
        resp = await c.get("/api/import-maps")
    assert resp.status_code == 200
    maps = resp.json()["maps"]
    assert maps[0]["spec"]["target_table"] == "funnel"


async def test_create_map_ok_audits(env):
    # Query order: registry status check, conflict check, INSERT.
    env["session_factory"].enqueue("live", None, None)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps",
            headers={"X-Request-ID": "01MAP_ADD"},
            json={"name": "sfdc_funnel", "spec": SPEC},
        )
    assert resp.status_code == 201, resp.text
    assert resp.json()["enabled"] is True
    rows = _audit_for(env, "01MAP_ADD")
    assert len(rows) == 1
    assert rows[0]["action"] == "import_map_create"
    assert rows[0]["result"] == "ok"


async def test_create_map_target_not_live_400(env):
    env["session_factory"].enqueue("pending")
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps", json={"name": "m1", "spec": SPEC}
        )
    assert resp.status_code == 400
    assert "target_table" in resp.json()["message"]
    rows = [r for r in env["audit"].rows
            if r.get("action") == "import_map_create"]
    assert rows and rows[-1]["result"] == "error"


async def test_create_map_missing_header_map_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps",
            json={"name": "m1", "spec": {"target_table": "funnel"}},
        )
    assert resp.status_code == 400
    assert "header_map" in resp.json()["message"]


async def test_create_map_bad_slug_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps", json={"name": "Bad Name", "spec": SPEC}
        )
    assert resp.status_code == 400


async def test_create_map_conflict_409(env):
    env["session_factory"].enqueue("live", "sfdc_funnel")
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps", json={"name": "sfdc_funnel", "spec": SPEC}
        )
    assert resp.status_code == 409


async def test_edit_map_enabled_only_audits(env):
    env["session_factory"].enqueue("sfdc_funnel")  # UPDATE ... RETURNING
    async with await _client(env) as c:
        resp = await c.put(
            "/api/import-maps/sfdc_funnel",
            headers={"X-Request-ID": "01MAP_EDIT"},
            json={"enabled": False},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01MAP_EDIT")
    assert len(rows) == 1
    assert rows[0]["action"] == "import_map_edit"


async def test_edit_map_spec_revalidates(env):
    env["session_factory"].enqueue("disabled")  # registry says not live
    async with await _client(env) as c:
        resp = await c.put(
            "/api/import-maps/sfdc_funnel", json={"spec": SPEC}
        )
    assert resp.status_code == 400


async def test_edit_map_unknown_404(env):
    env["session_factory"].enqueue(None)
    async with await _client(env) as c:
        resp = await c.put("/api/import-maps/ghost", json={"enabled": True})
    assert resp.status_code == 404


async def test_run_map_proxies_and_audits_import_run(env):
    # Existence + enabled pre-check reads (name, enabled).
    env["session_factory"].enqueue({"name": "sfdc_funnel", "enabled": True})
    env["downstream"].expect(
        "import_run", {"result": "ok", "files": 1, "rows_written": 20}
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps/sfdc_funnel/run",
            headers={"X-Request-ID": "01MAP_RUN"},
            json={"dry_run": False},
        )
    assert resp.status_code == 200
    assert resp.json()["result"] == "ok"
    calls = [c for c in env["downstream"].calls if c[0] == "import_run"]
    assert len(calls) == 1
    assert calls[0][1]["dry_run"] is False
    rows = _audit_for(env, "01MAP_RUN")
    assert len(rows) == 1
    assert rows[0]["action"] == "import_run"


async def test_dry_run_audits_import_dry_run(env):
    env["session_factory"].enqueue({"name": "sfdc_funnel", "enabled": True})
    env["downstream"].expect("import_run", {"result": "ok", "dry_run": True})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps/sfdc_funnel/run",
            headers={"X-Request-ID": "01MAP_DRY"},
            json={"dry_run": True},
        )
    assert resp.status_code == 200
    calls = [c for c in env["downstream"].calls if c[0] == "import_run"]
    assert calls[0][1]["dry_run"] is True
    rows = _audit_for(env, "01MAP_DRY")
    assert len(rows) == 1
    assert rows[0]["action"] == "import_dry_run"


async def test_run_unknown_map_404(env):
    env["session_factory"].enqueue(None)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps/ghost/run", json={"dry_run": False}
        )
    assert resp.status_code == 404
    assert not any(c[0] == "import_run" for c in env["downstream"].calls)


async def test_run_disabled_map_409_never_calls_downstream(env):
    env["session_factory"].enqueue({"name": "sfdc_funnel", "enabled": False})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps/sfdc_funnel/run",
            headers={"X-Request-ID": "01MAP_OFF"},
            json={"dry_run": False},
        )
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "conflict"
    assert body["message"] == "import map disabled"
    assert not any(c[0] == "import_run" for c in env["downstream"].calls)
    rows = _audit_for(env, "01MAP_OFF")
    assert len(rows) == 1
    assert rows[0]["action"] == "import_run"
    assert rows[0]["result"] == "denied"


async def test_run_downstream_error_audits(env):
    env["session_factory"].enqueue({"name": "sfdc_funnel", "enabled": True})
    env["downstream"].expect_error(
        "import_run", DownstreamError("worker", 503, "importer not wired")
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/import-maps/sfdc_funnel/run",
            headers={"X-Request-ID": "01MAP_ERR"},
            json={"dry_run": False},
        )
    assert resp.status_code == 502
    rows = _audit_for(env, "01MAP_ERR")
    assert len(rows) == 1
    assert rows[0]["result"] == "error"
