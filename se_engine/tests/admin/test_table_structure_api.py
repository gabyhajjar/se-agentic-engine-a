"""Route tests for the table structure editor (W1) on routes/tables.py:

- GET/POST /api/tables/{name}/columns (live-only add, worker-DDL →
  worker-sheet-header → registry-append order, mid-way failure audit)
- PUT /api/tables/{name}/columns/{col} (rule-field edit, null-clears,
  source_header rename via worker, unknown-key preservation)
- DELETE /api/tables/{name}/columns/{col} (retire; pk 409)
- PATCH /api/tables/{name} (engine tag)
- POST /api/tables/sheets (new sheet + pending registration)
- register accepts optional engine
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from se_engine.admin.downstream import DownstreamError

pytestmark = pytest.mark.asyncio


COLUMNS = [
    {"name": "deal_id", "sql_type": "TEXT", "nullable": False,
     "source_header": "Deal ID", "key": "deal_id"},
    {"name": "stage", "sql_type": "TEXT", "nullable": True,
     "source_header": "Stage", "taxonomy": "funnel_stage",
     "custom_annotation": "keep-me"},  # unknown key must survive rewrites
]


def _registry_row(status: str = "live") -> dict[str, Any]:
    return {
        "sharepoint_file_id": "f1",
        "sheet_name": "Deals",
        "pk_column": "deal_id",
        "status": status,
        "columns": [dict(c) for c in COLUMNS],
    }


async def _client(env: dict[str, Any], auth: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"] if auth else None,
    )


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


# ────────── GET columns ──────────


async def test_get_columns(env):
    row = _registry_row()
    row["engine"] = "engine1_demand"
    env["session_factory"].enqueue(row)
    async with await _client(env) as c:
        resp = await c.get("/api/tables/internal_funnel/columns")
    assert resp.status_code == 200
    body = resp.json()
    assert body["pk_column"] == "deal_id"
    assert body["status"] == "live"
    assert body["engine"] == "engine1_demand"
    assert body["columns"][1]["taxonomy"] == "funnel_stage"
    assert body["columns"][1]["custom_annotation"] == "keep-me"


async def test_get_columns_unknown_404(env):
    env["session_factory"].enqueue(None)
    async with await _client(env) as c:
        resp = await c.get("/api/tables/ghost/columns")
    assert resp.status_code == 404


# ────────── POST columns (add on live) ──────────


ADD = {"name": "campaign_id", "sql_type": "TEXT", "source_header": "Campaign",
       "nullable": True, "key": "campaign_id"}


async def test_add_column_happy_path(env):
    # Session query order: registry row, key-existence count, UPDATE.
    env["session_factory"].enqueue(_registry_row(), {"count": 1}, None)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/internal_funnel/columns",
            headers={"X-Request-ID": "01COL_ADD"},
            json=ADD,
        )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["column"]["name"] == "campaign_id"
    assert body["column"]["key"] == "campaign_id"
    assert len(body["columns"]) == 3

    # Execution order: worker DDL first, then sheet header with fill=empty.
    calls = [c for c in env["downstream"].calls]
    assert [c[0] for c in calls] == ["schema_add_column", "sharepoint_add_column"]
    assert calls[0][1]["name"] == "campaign_id"
    assert calls[0][1]["sql_type"] == "TEXT"
    assert calls[1][1]["column_name"] == "Campaign"
    assert calls[1][1]["fill"] == "empty"
    assert calls[1][1]["sheet"] == "Deals"

    rows = _audit_for(env, "01COL_ADD")
    assert len(rows) == 1
    assert rows[0]["action"] == "table_column_add"
    assert rows[0]["result"] == "ok"
    assert rows[0]["payload"]["steps"] == [
        "schema_add_column", "sharepoint_add_column", "registry_append"
    ]


async def test_add_column_unknown_table_404(env):
    env["session_factory"].enqueue(None)
    async with await _client(env) as c:
        resp = await c.post("/api/tables/ghost/columns", json=ADD)
    assert resp.status_code == 404


async def test_add_column_pending_table_409(env):
    env["session_factory"].enqueue(_registry_row(status="pending"))
    async with await _client(env) as c:
        resp = await c.post("/api/tables/internal_funnel/columns", json=ADD)
    assert resp.status_code == 409
    assert env["downstream"].calls == []


@pytest.mark.parametrize(
    "patch, fragment",
    [
        ({"name": "deal_id"}, "already exists"),
        # generated columns (_id/_row_hash/...) fail the slug rule outright
        ({"name": "_row_hash"}, "slug"),
        ({"name": "Bad Name"}, "slug"),
        ({"nullable": False}, "nullable"),
        ({"source_header": "Stage"}, "already used"),
        ({"source_header": "  "}, "non-empty"),
    ],
)
async def test_add_column_validation_400(env, patch, fragment):
    env["session_factory"].enqueue(_registry_row())
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/internal_funnel/columns", json={**ADD, **patch}
        )
    assert resp.status_code == 400, resp.text
    assert fragment in resp.json()["message"]
    # Validation fails before any downstream call.
    assert env["downstream"].calls == []
    audits = [r for r in env["audit"].rows if r.get("action") == "table_column_add"]
    assert audits and audits[-1]["result"] == "error"


async def test_add_column_unknown_taxonomy_400(env):
    env["session_factory"].enqueue(_registry_row(), {"count": 0})
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/internal_funnel/columns",
            json={**ADD, "key": None, "taxonomy": "ghost"},
        )
    assert resp.status_code == 400
    assert "taxonomy" in resp.json()["message"]


async def test_add_column_ddl_failure_audits_stage_no_registry_write(env):
    env["session_factory"].enqueue(_registry_row(), {"count": 1})
    env["downstream"].expect_error(
        "schema_add_column", DownstreamError("worker", 503, "writer not wired")
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/internal_funnel/columns",
            headers={"X-Request-ID": "01COL_DDLFAIL"},
            json=ADD,
        )
    assert resp.status_code == 502
    rows = _audit_for(env, "01COL_DDLFAIL")
    assert len(rows) == 1
    assert rows[0]["result"] == "error"
    assert rows[0]["payload"]["stage"] == "schema_add_column"
    # Stage 2 never ran.
    assert [c[0] for c in env["downstream"].calls] == ["schema_add_column"]


async def test_add_column_sheet_failure_audits_stage(env):
    env["session_factory"].enqueue(_registry_row(), {"count": 1})
    env["downstream"].expect_error(
        "sharepoint_add_column", DownstreamError("worker", 502, "graph down")
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/internal_funnel/columns",
            headers={"X-Request-ID": "01COL_SHEETFAIL"},
            json=ADD,
        )
    assert resp.status_code == 502
    rows = _audit_for(env, "01COL_SHEETFAIL")
    assert len(rows) == 1
    assert rows[0]["payload"]["stage"] == "sharepoint_add_column"


# ────────── PUT columns/{col} (edit rules / rename header) ──────────


async def test_edit_column_rule_fields_preserves_unknown_keys(env):
    env["session_factory"].enqueue(_registry_row(), {"count": 1}, None)
    async with await _client(env) as c:
        resp = await c.put(
            "/api/tables/internal_funnel/columns/stage",
            headers={"X-Request-ID": "01COL_EDIT"},
            json={"taxonomy": "sfdc_stage", "multi_value": False},
        )
    assert resp.status_code == 200, resp.text
    col = resp.json()["column"]
    assert col["taxonomy"] == "sfdc_stage"
    assert col["multi_value"] is False
    assert col["custom_annotation"] == "keep-me"  # unknown key preserved
    rows = _audit_for(env, "01COL_EDIT")
    assert len(rows) == 1
    assert rows[0]["action"] == "table_column_edit"
    assert env["downstream"].calls == []  # no header change → no worker call


async def test_edit_column_null_clears_rule_field(env):
    env["session_factory"].enqueue(_registry_row(), None)
    async with await _client(env) as c:
        resp = await c.put(
            "/api/tables/internal_funnel/columns/stage",
            json={"taxonomy": None},
        )
    assert resp.status_code == 200
    assert "taxonomy" not in resp.json()["column"]


async def test_edit_column_rename_header_calls_worker_first(env):
    env["session_factory"].enqueue(_registry_row(), None)
    async with await _client(env) as c:
        resp = await c.put(
            "/api/tables/internal_funnel/columns/stage",
            json={"source_header": "Funnel Stage"},
        )
    assert resp.status_code == 200
    assert resp.json()["column"]["source_header"] == "Funnel Stage"
    calls = [c for c in env["downstream"].calls if c[0] == "sheets_rename_header"]
    assert len(calls) == 1
    assert calls[0][1]["old"] == "Stage"
    assert calls[0][1]["new"] == "Funnel Stage"
    assert calls[0][1]["sheet"] == "Deals"


async def test_edit_column_rename_conflict_400(env):
    env["session_factory"].enqueue(_registry_row())
    async with await _client(env) as c:
        resp = await c.put(
            "/api/tables/internal_funnel/columns/stage",
            json={"source_header": "Deal ID"},
        )
    assert resp.status_code == 400
    assert env["downstream"].calls == []


async def test_edit_column_rename_downstream_failure_502(env):
    env["session_factory"].enqueue(_registry_row())
    env["downstream"].expect_error(
        "sheets_rename_header", DownstreamError("worker", 502, "locked")
    )
    async with await _client(env) as c:
        resp = await c.put(
            "/api/tables/internal_funnel/columns/stage",
            headers={"X-Request-ID": "01COL_RENFAIL"},
            json={"source_header": "Funnel Stage"},
        )
    assert resp.status_code == 502
    rows = _audit_for(env, "01COL_RENFAIL")
    assert len(rows) == 1
    assert rows[0]["result"] == "error"
    assert rows[0]["payload"]["stage"] == "sheets_rename_header"


async def test_edit_column_rejects_sql_type(env):
    async with await _client(env) as c:
        resp = await c.put(
            "/api/tables/internal_funnel/columns/stage",
            json={"sql_type": "BIGINT"},
        )
    assert resp.status_code == 422  # extra=forbid


async def test_edit_column_unknown_column_404(env):
    env["session_factory"].enqueue(_registry_row())
    async with await _client(env) as c:
        resp = await c.put(
            "/api/tables/internal_funnel/columns/ghost", json={"format": "date"}
        )
    assert resp.status_code == 404


# ────────── DELETE columns/{col} (retire) ──────────


async def test_retire_column_audits(env):
    env["session_factory"].enqueue(_registry_row(), None)
    async with await _client(env) as c:
        resp = await c.delete(
            "/api/tables/internal_funnel/columns/stage",
            headers={"X-Request-ID": "01COL_RET"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["column"] == "stage"
    assert [c["name"] for c in body["columns"]] == ["deal_id"]
    rows = _audit_for(env, "01COL_RET")
    assert len(rows) == 1
    assert rows[0]["action"] == "table_column_retire"


async def test_retire_pk_column_409(env):
    env["session_factory"].enqueue(_registry_row())
    async with await _client(env) as c:
        resp = await c.delete("/api/tables/internal_funnel/columns/deal_id")
    assert resp.status_code == 409


async def test_retire_unknown_column_404(env):
    env["session_factory"].enqueue(_registry_row())
    async with await _client(env) as c:
        resp = await c.delete("/api/tables/internal_funnel/columns/ghost")
    assert resp.status_code == 404


# ────────── PATCH /api/tables/{name} (engine tag) ──────────


async def test_patch_engine_audits(env):
    env["session_factory"].enqueue([{"internal_name": "internal_funnel"}])
    async with await _client(env) as c:
        resp = await c.patch(
            "/api/tables/internal_funnel",
            headers={"X-Request-ID": "01ENG_SET"},
            json={"engine": "engine1_demand"},
        )
    assert resp.status_code == 200
    assert resp.json() == {"internal_name": "internal_funnel",
                           "engine": "engine1_demand"}
    rows = _audit_for(env, "01ENG_SET")
    assert len(rows) == 1
    assert rows[0]["action"] == "table_engine_set"


async def test_patch_engine_unknown_404(env):
    env["session_factory"].enqueue([])
    async with await _client(env) as c:
        resp = await c.patch("/api/tables/ghost", json={"engine": "engine1"})
    assert resp.status_code == 404


async def test_patch_engine_bad_slug_422(env):
    async with await _client(env) as c:
        resp = await c.patch(
            "/api/tables/internal_funnel", json={"engine": "Bad Slug"}
        )
    assert resp.status_code == 422


async def test_patch_engine_accepts_canonical_hyphenated_slugs(env):
    """The portfolio tenant slugs from dictionary/tables/*.yaml are
    hyphenated ("1-pipeline-activities-be") — the API must accept them, or
    the portal cannot tag tables with the slugs the DB rows already carry."""
    for slug in ("1-pipeline-activities-be", "10-ecosystem-communities"):
        env["session_factory"].enqueue([{"internal_name": "internal_funnel"}])
        async with await _client(env) as c:
            resp = await c.patch(
                "/api/tables/internal_funnel", json={"engine": slug}
            )
        assert resp.status_code == 200, slug
        assert resp.json()["engine"] == slug


# ────────── POST /api/tables/sheets ──────────


SHEET_BODY = {
    "sharepoint_file_id": "f9",
    "sharepoint_path": "/Pilots/Engine4.xlsx",
    "sheet_name": "Captures",
    "internal_name": "captures",
    "engine": "engine4_capture",
    "pk_column": "capture_id",
    "pk_strategy": "natural",
    "columns": [
        {"name": "capture_id", "sql_type": "TEXT", "nullable": False,
         "source_header": "Capture ID", "key": "capture_id"},
        {"name": "status", "sql_type": "TEXT", "nullable": True,
         "source_header": "Status", "taxonomy": "capture_status"},
    ],
}


def _sheet_registry_row() -> dict[str, Any]:
    return {
        "internal_name": "captures",
        "sharepoint_file_id": "f9",
        "sharepoint_path": "/Pilots/Engine4.xlsx",
        "sheet_name": "Captures",
        "pk_column": "capture_id",
        "pk_strategy": "natural",
        "columns": SHEET_BODY["columns"],
        "last_seen_etag": None,
        "last_synced_at": None,
        "status": "pending",
        "engine": "engine4_capture",
        "created_at": datetime.now(timezone.utc),
        "confirmed_at": None,
    }


async def test_create_sheet_happy_path(env):
    # Session query order: conflict check, INSERT, SELECT row.
    env["session_factory"].enqueue(None, None, _sheet_registry_row())
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/sheets",
            headers={"X-Request-ID": "01SHEET_ADD"},
            json=SHEET_BODY,
        )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "pending"
    assert body["engine"] == "engine4_capture"

    calls = [c for c in env["downstream"].calls if c[0] == "sheets_create"]
    assert len(calls) == 1
    assert calls[0][1]["sheet_name"] == "Captures"
    assert calls[0][1]["headers"] == ["Capture ID", "Status"]
    assert calls[0][1]["dropdowns"] == {"Status": "capture_status"}

    rows = _audit_for(env, "01SHEET_ADD")
    assert len(rows) == 1
    assert rows[0]["action"] == "sheet_create"
    assert rows[0]["result"] == "ok"


async def test_create_sheet_conflict_409(env):
    env["session_factory"].enqueue("captures")
    async with await _client(env) as c:
        resp = await c.post("/api/tables/sheets", json=SHEET_BODY)
    assert resp.status_code == 409
    assert env["downstream"].calls == []


async def test_create_sheet_pk_not_in_columns_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/sheets", json={**SHEET_BODY, "pk_column": "ghost"}
        )
    assert resp.status_code == 400


async def test_create_sheet_downstream_failure_502(env):
    env["session_factory"].enqueue(None)
    env["downstream"].expect_error(
        "sheets_create", DownstreamError("worker", 502, "workbook locked")
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables/sheets",
            headers={"X-Request-ID": "01SHEET_FAIL"},
            json=SHEET_BODY,
        )
    assert resp.status_code == 502
    rows = _audit_for(env, "01SHEET_FAIL")
    assert len(rows) == 1
    assert rows[0]["result"] == "error"
    assert rows[0]["payload"]["stage"] == "sheets_create"


# ────────── register accepts engine ──────────


async def test_register_table_stores_engine(env):
    env["session_factory"].enqueue(
        None,  # conflict check
        None,  # INSERT
        {
            "internal_name": "test_t", "sharepoint_file_id": "abc",
            "sharepoint_path": "/p", "sheet_name": "Sheet1",
            "pk_column": "id", "pk_strategy": "natural",
            "columns": [{"name": "id", "sql_type": "BIGINT", "nullable": False,
                         "source_header": "Id"}],
            "last_seen_etag": None, "last_synced_at": None,
            "status": "pending", "engine": "engine9_ai",
            "created_at": datetime.now(timezone.utc), "confirmed_at": None,
        },
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables",
            json={
                "internal_name": "test_t",
                "sharepoint_file_id": "abc",
                "sharepoint_path": "/p",
                "pk_column": "id",
                "engine": "engine9_ai",
                "columns": [{"name": "id", "sql_type": "BIGINT",
                             "nullable": False, "source_header": "Id"}],
            },
        )
    assert resp.status_code == 201, resp.text
    assert resp.json()["engine"] == "engine9_ai"


async def test_register_table_bad_engine_slug_422(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables",
            json={
                "internal_name": "test_t",
                "sharepoint_file_id": "abc",
                "pk_column": "id",
                "engine": "Not A Slug",
                "columns": [{"name": "id", "sql_type": "BIGINT",
                             "nullable": False, "source_header": "Id"}],
            },
        )
    assert resp.status_code == 422
