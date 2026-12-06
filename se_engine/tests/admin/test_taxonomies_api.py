"""Route tests for /api/taxonomies (P8-1): list (values + used_by engine tags
from the live registry scan), add (slug-validated), activate/deactivate,
unknown-target 404s, and the audit invariant."""

from __future__ import annotations

import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio


async def _client(env: dict[str, Any], auth: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"] if auth else None,
    )


async def test_list_groups_by_taxonomy(env):
    env["session_factory"].enqueue(
        [
            {"taxonomy": "be_tag", "value": "security", "active": True, "sort": 0,
             "updated_by": None},
            {"taxonomy": "be_tag", "value": "data_center", "active": True, "sort": 1,
             "updated_by": None},
            {"taxonomy": "severity", "value": "sev1", "active": True, "sort": 0,
             "updated_by": None},
        ],
        [],  # registry scan: no live tables
    )
    async with await _client(env) as c:
        resp = await c.get("/api/taxonomies")
    assert resp.status_code == 200
    body = resp.json()["taxonomies"]
    assert [v["value"] for v in body["be_tag"]["values"]] == [
        "security", "data_center"
    ]
    assert body["be_tag"]["used_by"] == []
    assert "severity" in body


async def test_list_used_by_from_live_registry(env):
    tax_rows = [
        {"taxonomy": "be_tag", "value": "security", "active": True, "sort": 0,
         "updated_by": None},
        {"taxonomy": "severity", "value": "sev1", "active": True, "sort": 0,
         "updated_by": None},
        {"taxonomy": "vertical", "value": "banking_finance", "active": True,
         "sort": 0, "updated_by": None},
    ]
    reg_rows = [
        # Plain JSONB list; two taxonomy columns on one table.
        {"engine": "3-cx-tac-governance",
         "columns": [{"name": "severity", "taxonomy": "severity"},
                     {"name": "be_tag", "taxonomy": "be_tag",
                      "multi_value": True}]},
        # JSONB arriving as a string must be decoded defensively.
        {"engine": "1-pipeline-activities-be",
         "columns": json.dumps([{"name": "be_tags", "taxonomy": "be_tag"},
                                {"name": "account", "sql_type": "TEXT"}])},
        # Duplicate engine tag: used_by stays distinct.
        {"engine": "1-pipeline-activities-be",
         "columns": [{"name": "be_tag", "taxonomy": "be_tag"}]},
        # Engine-less row: contributes nothing to used_by.
        {"engine": None,
         "columns": [{"name": "severity", "taxonomy": "severity"}]},
    ]
    env["session_factory"].enqueue(tax_rows, reg_rows)
    async with await _client(env) as c:
        resp = await c.get("/api/taxonomies")
    assert resp.status_code == 200
    body = resp.json()["taxonomies"]
    assert body["be_tag"]["used_by"] == [
        "1-pipeline-activities-be", "3-cx-tac-governance"
    ]
    assert body["severity"]["used_by"] == ["3-cx-tac-governance"]
    # Referenced by no live table -> [].
    assert body["vertical"]["used_by"] == []


async def test_add_value_validates_slug(env):
    async with await _client(env) as c:
        resp = await c.post("/api/taxonomies/be_tag/values", json={"value": "Bad Value"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"
    audits = [r for r in env["audit"].rows if r.get("action") == "taxonomy_value_add"]
    assert audits and audits[-1]["result"] == "error"


async def test_add_value_unknown_taxonomy_404(env):
    env["session_factory"].enqueue({"count": 0})
    async with await _client(env) as c:
        resp = await c.post("/api/taxonomies/nope/values", json={"value": "x_y"})
    assert resp.status_code == 404


async def test_add_value_ok_audits(env):
    env["session_factory"].enqueue({"count": 8}, [])  # known-check, then insert
    async with await _client(env) as c:
        resp = await c.post("/api/taxonomies/be_tag/values", json={"value": "quantum_networking"})
    assert resp.status_code == 201
    assert resp.json() == {"taxonomy": "be_tag", "value": "quantum_networking",
                           "active": True}
    audits = [r for r in env["audit"].rows if r.get("action") == "taxonomy_value_add"]
    assert audits and audits[-1]["result"] == "ok"


async def test_set_active_deactivates(env):
    env["session_factory"].enqueue([{"value": "security"}])
    async with await _client(env) as c:
        resp = await c.put("/api/taxonomies/be_tag/values/security",
                           json={"active": False})
    assert resp.status_code == 200
    assert resp.json()["active"] is False
    audits = [r for r in env["audit"].rows
              if r.get("action") == "taxonomy_value_set_active"]
    assert audits and audits[-1]["result"] == "ok"


async def test_set_active_missing_404(env):
    env["session_factory"].enqueue([])
    async with await _client(env) as c:
        resp = await c.put("/api/taxonomies/be_tag/values/ghost", json={"active": True})
    assert resp.status_code == 404


# ────────── POST /api/taxonomies (create new taxonomy) ──────────


async def test_create_taxonomy_ok_audits(env):
    env["session_factory"].enqueue({"count": 0})  # unknown → creatable
    async with await _client(env) as c:
        resp = await c.post(
            "/api/taxonomies",
            headers={"X-Request-ID": "01TAX_NEW"},
            json={"name": "capture_status", "values": ["new", "curated", "won"]},
        )
    assert resp.status_code == 201, resp.text
    assert resp.json() == {"taxonomy": "capture_status",
                           "values": ["new", "curated", "won"]}
    rows = [r for r in env["audit"].rows if r.get("request_id") == "01TAX_NEW"]
    assert len(rows) == 1
    assert rows[0]["action"] == "taxonomy_create"
    assert rows[0]["result"] == "ok"


async def test_create_taxonomy_existing_409(env):
    env["session_factory"].enqueue({"count": 4})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/taxonomies", json={"name": "be_tag", "values": ["x"]}
        )
    assert resp.status_code == 409
    audits = [r for r in env["audit"].rows if r.get("action") == "taxonomy_create"]
    assert audits and audits[-1]["result"] == "error"


async def test_create_taxonomy_bad_slug_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/taxonomies", json={"name": "ok_name", "values": ["Bad Value"]}
        )
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"


async def test_create_taxonomy_requires_values(env):
    async with await _client(env) as c:
        resp = await c.post("/api/taxonomies", json={"name": "x", "values": []})
    assert resp.status_code == 422  # min_length=1


# ────────── POST /api/taxonomies/{name}/propagate ──────────


async def test_propagate_proxies_and_audits(env):
    from se_engine.admin.downstream import DownstreamError  # noqa: F401

    env["downstream"].expect(
        "taxonomies_propagate",
        {"taxonomy": "be_tag", "values": 8,
         "files": [{"file_id": "f1", "updated": True, "validations_fixed": 2}]},
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/taxonomies/be_tag/propagate",
            headers={"X-Request-ID": "01TAX_PROP"},
        )
    assert resp.status_code == 200
    assert resp.json()["files"][0]["file_id"] == "f1"
    calls = [c for c in env["downstream"].calls if c[0] == "taxonomies_propagate"]
    assert len(calls) == 1
    rows = [r for r in env["audit"].rows if r.get("request_id") == "01TAX_PROP"]
    assert len(rows) == 1
    assert rows[0]["action"] == "taxonomy_propagate"
    assert rows[0]["result"] == "ok"


async def test_propagate_downstream_error_maps_502(env):
    from se_engine.admin.downstream import DownstreamError

    env["downstream"].expect_error(
        "taxonomies_propagate", DownstreamError("worker", 503, "graph down")
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/taxonomies/be_tag/propagate",
            headers={"X-Request-ID": "01TAX_PROPERR"},
        )
    assert resp.status_code == 502
    rows = [r for r in env["audit"].rows if r.get("request_id") == "01TAX_PROPERR"]
    assert len(rows) == 1
    assert rows[0]["result"] == "error"
