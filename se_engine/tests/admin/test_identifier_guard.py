"""Identifier-injection defense-in-depth for the tables admin surface.

Two layered guards, verified here:

1. ``RegisterTableBody.internal_name`` rejects anything that isn't a plain SQL
   identifier (charset guard mirroring ``schema_writer._IDENT_RE``). Rejection
   happens at request validation → HTTP 422, before the route handler runs, so
   a malicious name never reaches the DB or the audit log.
2. ``routes.tables.sample_rows`` re-asserts the same rule at the point where it
   interpolates ``internal_name`` into ``data."<name>"`` — belt-and-suspenders
   even if a malformed name were somehow marked ``live`` in the registry.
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


def _register_body(internal_name: str) -> dict[str, Any]:
    return {
        "internal_name": internal_name,
        "sharepoint_file_id": "file-1",
        "sharepoint_path": "/Projects.xlsx",
        "sheet_name": "Sheet1",
        "pk_column": "id",
        "columns": [
            {"name": "id", "sql_type": "BIGINT", "nullable": False,
             "source_header": "Id"},
        ],
    }


# ────────── registration-time charset guard (422) ──────────


async def test_register_rejects_quote_injection_internal_name(env):
    """A name carrying a double-quote (identifier break-out) is refused at
    validation time (422) and never reaches the handler, DB, or audit log."""
    async with await _client(env) as c:
        resp = await c.post(
            "/api/tables",
            json=_register_body('evil" AS x; DROP TABLE app.users; --'),
        )
    assert resp.status_code == 422
    locs = [d.get("loc", []) for d in resp.json()["detail"]]
    assert any("internal_name" in loc for loc in locs)
    # Rejected before the route body ran → nothing audited.
    assert env["audit"].rows == []


@pytest.mark.parametrize(
    "bad_name",
    ['a"b', "has space", "semi;colon", "1leading_digit", "dash-name", "paren()"],
)
async def test_register_rejects_non_identifier_names(env, bad_name):
    async with await _client(env) as c:
        resp = await c.post("/api/tables", json=_register_body(bad_name))
    assert resp.status_code == 422, f"{bad_name!r} should be rejected"


async def test_register_accepts_plain_identifier(env):
    """A clean identifier passes the charset validator and proceeds to the
    pk-in-columns business check — proving the validator does not over-reject
    (400 for the pk reason, not 422 for the name)."""
    body = _register_body("projects_2025")
    body["pk_column"] = "missing"  # force a clean downstream stop
    async with await _client(env) as c:
        resp = await c.post("/api/tables", json=body)
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"


# ────────── sample_rows point-of-interpolation guard (400) ──────────


async def test_sample_rows_guards_malformed_identifier(env):
    """Belt-and-suspenders: even if a malformed name were 'live' in the
    registry, sample_rows refuses to interpolate it into data."<name>"."""
    env["session_factory"].enqueue("live")  # status lookup → 'live'
    async with await _client(env) as c:
        resp = await c.get('/api/tables/evil"name/sample')
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"
    # The malformed name never reached a data.* SELECT, so no audit row.
    assert env["audit"].rows == []


async def test_sample_rows_allows_registered_identifier(env):
    """Happy path unchanged: a plain, live name returns its rows."""
    env["session_factory"].enqueue("live", [{"_id": 1, "name": "a"}])
    async with await _client(env) as c:
        resp = await c.get("/api/tables/projects/sample")
    assert resp.status_code == 200
    body = resp.json()
    assert body["internal_name"] == "projects"
    assert body["row_count"] == 1
