"""Read-only database-browser API (routes/database.py).

Verifies, against the in-process app + StubSessionFactory:

* /tree groups only the app/audit/data schemas.
* /columns returns type/nullable/pk shape; unknown table → 404.
* /rows happy path (columns + total + rows + default sort), limit cap, offset,
  explicit order_by/dir.
* identifier guard: unknown schema → 400 (no SQL), malformed table → 400
  (no SQL), bogus order_by → 400 with NO row SELECT built (via .statements()).
* redaction: a token_hash-style column is never returned in cleartext, incl.
  under order_by + paging.
* audit invariant: /rows audits exactly once; /tree and /columns do not.
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = pytest.mark.asyncio


async def _client(env: dict[str, Any]) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"],
    )


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


# ────────── /tree ──────────


async def test_tree_groups_allowed_schemas(env):
    env["session_factory"].enqueue(
        [
            {"schema": "app", "name": "users", "columns": 5, "est_rows": 12},
            {"schema": "audit", "name": "events", "columns": 9, "est_rows": 4000},
            {"schema": "data", "name": "funnel", "columns": 14, "est_rows": 88},
        ]
    )
    async with await _client(env) as c:
        resp = await c.get("/api/database/tree",
                           headers={"X-Request-ID": "01TREE"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [s["schema"] for s in body["schemas"]] == ["app", "audit", "data"]
    app_tables = next(s for s in body["schemas"] if s["schema"] == "app")["tables"]
    assert app_tables == [{"name": "users", "columns": 5, "est_rows": 12}]
    # metadata read → not audited
    assert _audit_for(env, "01TREE") == []


async def test_tree_binds_allowed_schemas(env):
    env["session_factory"].enqueue([])
    async with await _client(env) as c:
        resp = await c.get("/api/database/tree")
    assert resp.status_code == 200
    stmts = env["session_factory"].statements("information_schema.tables")
    assert stmts, "tree must query information_schema.tables"
    assert stmts[0][1] == {"allowed": ["app", "audit", "data"]}


# ────────── /columns ──────────


async def test_columns_shape(env):
    env["session_factory"].enqueue(
        [  # information_schema.columns
            {"name": "_id", "data_type": "bigint", "is_nullable": "NO",
             "ordinal_position": 1},
            {"name": "project_name", "data_type": "text", "is_nullable": "YES",
             "ordinal_position": 2},
        ],
        [{"name": "_id"}],  # pk rows
    )
    async with await _client(env) as c:
        resp = await c.get("/api/database/schemas/data/tables/funnel/columns",
                           headers={"X-Request-ID": "01COLS"})
    assert resp.status_code == 200, resp.text
    cols = resp.json()["columns"]
    assert cols[0] == {"name": "_id", "data_type": "bigint", "nullable": False,
                       "is_pk": True, "ordinal": 1}
    assert cols[1]["is_pk"] is False and cols[1]["nullable"] is True
    # metadata read → not audited
    assert _audit_for(env, "01COLS") == []


async def test_columns_unknown_table_404(env):
    env["session_factory"].enqueue([])  # no columns
    async with await _client(env) as c:
        resp = await c.get("/api/database/schemas/app/tables/nope/columns")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_columns_rejects_bad_schema(env):
    async with await _client(env) as c:
        resp = await c.get("/api/database/schemas/pg_catalog/tables/pg_class/columns")
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"
    assert env["session_factory"].executed == []  # never hit the DB


# ────────── /rows happy path + paging ──────────


def _rows_fixture(env, *, cols, count, rows):
    env["session_factory"].enqueue(
        [{"column_name": c} for c in cols],  # information_schema.columns
        count,                               # count(*)
        rows,                                # the row page
    )


async def test_rows_happy_path_default_sort(env):
    _rows_fixture(
        env,
        cols=["_id", "name"],
        count=2,
        rows=[{"_id": 2, "name": "b"}, {"_id": 1, "name": "a"}],
    )
    async with await _client(env) as c:
        resp = await c.get(
            "/api/database/schemas/data/tables/funnel/rows",
            headers={"X-Request-ID": "01ROWS"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["columns"] == ["_id", "name"]
    assert body["total"] == 2
    assert body["order_by"] == "_id" and body["dir"] == "desc"
    # default sort newest-first on _id
    sel = env["session_factory"].statements("SELECT * FROM")
    assert sel and 'ORDER BY "_id" DESC' in sel[0][0]
    assert sel[0][1] == {"limit": 50, "offset": 0}


async def test_rows_limit_capped_and_offset(env):
    _rows_fixture(env, cols=["a"], count=0, rows=[])
    async with await _client(env) as c:
        resp = await c.get(
            "/api/database/schemas/app/tables/users/rows?limit=9999&offset=40"
        )
    assert resp.status_code == 200
    assert resp.json()["limit"] == 200 and resp.json()["offset"] == 40
    sel = env["session_factory"].statements("SELECT * FROM")
    assert sel[0][1] == {"limit": 200, "offset": 40}
    # no _id column → no ORDER BY clause
    assert "ORDER BY" not in sel[0][0]


async def test_rows_explicit_order_by(env):
    _rows_fixture(env, cols=["id", "name"], count=1, rows=[{"id": 1, "name": "a"}])
    async with await _client(env) as c:
        resp = await c.get(
            "/api/database/schemas/data/tables/t/rows?order_by=name&dir=desc"
        )
    assert resp.status_code == 200
    assert resp.json()["order_by"] == "name" and resp.json()["dir"] == "desc"
    sel = env["session_factory"].statements("SELECT * FROM")
    assert 'ORDER BY "name" DESC' in sel[0][0]


# ────────── identifier guard ──────────


async def test_rows_rejects_bad_schema_no_sql(env):
    async with await _client(env) as c:
        resp = await c.get("/api/database/schemas/pg_catalog/tables/pg_class/rows")
    assert resp.status_code == 400
    assert env["session_factory"].executed == []


@pytest.mark.parametrize("bad_table", ["dash-name", "has space", 'a"b', "semi;colon"])
async def test_rows_rejects_malformed_table_no_sql(env, bad_table):
    async with await _client(env) as c:
        resp = await c.get(f"/api/database/schemas/app/tables/{bad_table}/rows")
    assert resp.status_code == 400, f"{bad_table!r} should be rejected"
    assert env["session_factory"].executed == []


async def test_rows_bogus_order_by_builds_no_data_select(env):
    """A column not on the table is rejected — and the row SELECT is never
    built (only the catalog column lookup ran)."""
    env["session_factory"].enqueue([{"column_name": "id"}])  # only cols lookup
    async with await _client(env) as c:
        resp = await c.get(
            "/api/database/schemas/data/tables/t/rows?order_by=evil",
            headers={"X-Request-ID": "01BOGUS"},
        )
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"
    # the catalog lookup ran, but no count / row SELECT was ever constructed
    assert env["session_factory"].statements("SELECT * FROM") == []
    assert env["session_factory"].statements("count(*)") == []
    assert _audit_for(env, "01BOGUS") == []


# ────────── redaction ──────────


async def test_rows_redacts_token_hash(env):
    _rows_fixture(
        env,
        cols=["id", "token_hash", "_row_hash"],
        count=1,
        rows=[{"id": 1, "token_hash": "deadbeefsecret", "_row_hash": "abc123"}],
    )
    async with await _client(env) as c:
        resp = await c.get(
            "/api/database/schemas/app/tables/api_tokens/rows?order_by=id&dir=asc"
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    row = body["rows"][0]
    assert row["token_hash"] == "••••••"
    assert "deadbeefsecret" not in resp.text
    assert body["redacted"] == ["token_hash"]
    # _row_hash is NOT a secret — stays visible
    assert row["_row_hash"] == "abc123"


# ────────── audit invariant ──────────


async def test_openapi_spec_served(env):
    async with await _client(env) as c:
        resp = await c.get("/api/database/openapi.json",
                           headers={"X-Request-ID": "01OPENAPI"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["openapi"].startswith("3.1")
    assert "/api/database/tree" in body["paths"]
    assert "/api/database/schemas/{schema}/tables/{table}/rows" in body["paths"]
    assert "sessionCookie" in body["components"]["securitySchemes"]
    # metadata read → not audited
    assert _audit_for(env, "01OPENAPI") == []


async def test_rows_audits_once(env):
    _rows_fixture(env, cols=["id"], count=1, rows=[{"id": 1}])
    async with await _client(env) as c:
        resp = await c.get(
            "/api/database/schemas/data/tables/funnel/rows",
            headers={"X-Request-ID": "01ROWAUD"},
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01ROWAUD")
    assert len(rows) == 1
    assert rows[0]["action"] == "db_browse"
    assert rows[0]["resource"] == "db:data.funnel"
    assert rows[0]["result"] == "ok"
