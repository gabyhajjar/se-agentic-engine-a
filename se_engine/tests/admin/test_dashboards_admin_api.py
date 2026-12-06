"""Tests for the dashboards admin surface: list w/ spec summary + audit-derived deleted tab."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from se_engine.admin.routes.dashboards import spec_summary

pytestmark = pytest.mark.asyncio

TS = datetime(2026, 7, 16, 12, 0, tzinfo=timezone.utc)

SPEC = {
    "rows": [
        {"blocks": [
            {"type": "metric", "metric_spec": {"query": {"table": "tac_cases"}}},
            {"type": "chart", "chart_spec": {"query": {"table": "funnel"}}},
        ]},
        {"blocks": [{"type": "text", "text": "hello"}]},
    ]
}


async def _get(env, url: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=env["app"])
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", cookies=env["auth_cookies"]
    ) as client:
        return await client.get(url)


def test_spec_summary_counts_blocks_and_tables() -> None:
    s = spec_summary(SPEC)
    assert s == "3 blocks: 1 chart, 1 metric, 1 text · over tac_cases, funnel"


def test_spec_summary_is_defensive() -> None:
    assert spec_summary({}) == ""
    assert spec_summary(None) == ""
    assert spec_summary({"rows": "garbage"}) == ""


def test_spec_summary_includes_vega_spec_tables() -> None:
    spec = {
        "rows": [
            {"blocks": [
                {"type": "chart", "vega_spec": {"query": {"table": "funnel"},
                                                "vega_lite": {"mark": "bar"}}},
            ]},
        ]
    }
    assert spec_summary(spec) == "1 block: 1 chart · over funnel"


async def test_list_includes_summary_not_spec(env) -> None:
    env["session_factory"].enqueue([
        {
            "id": "7dbe25d9-dbfb-406d-8cdf-ed298e4ff835",
            "title": "Ops overview",
            "visibility": "public",
            "persistent": True,
            "expires_at": None,
            "created_at": TS,
            "updated_at": TS,
            "spec": SPEC,
            "owner_email": "ghajjar@cisco.com",
        }
    ])
    resp = await _get(env, "/api/dashboards")
    assert resp.status_code == 200
    (d,) = resp.json()["dashboards"]
    assert d["title"] == "Ops overview"
    assert d["summary"].startswith("3 blocks:")
    assert "spec" not in d


async def test_deleted_tab_derives_cause(env) -> None:
    env["session_factory"].enqueue([
        {
            "id": "aaaaaaaa-1111-2222-3333-444444444444",
            "title": "Old pipeline board",
            "created_by": "ghajjar@cisco.com",
            "created_at": TS,
            "removed_at": TS,
            "removed_by": "admin",
        },
        {
            "id": "bbbbbbbb-1111-2222-3333-444444444444",
            "title": "Expired review board",
            "created_by": "lena.haddad@cisco.com",
            "created_at": TS,
            "removed_at": None,
            "removed_by": None,
        },
    ])
    resp = await _get(env, "/api/dashboards/deleted")
    assert resp.status_code == 200
    rows = resp.json()["deleted"]
    assert [r["cause"] for r in rows] == ["admin", "expired"]
    # derivation must exclude ids still present in app.dashboards
    stmts = env["session_factory"].statements("NOT EXISTS")
    assert stmts and "create_dashboard" in stmts[0][0]


async def test_deleted_tab_writes_no_audit_row(env) -> None:
    env["session_factory"].enqueue([])
    await _get(env, "/api/dashboards/deleted")
    assert env["audit"].rows == []


async def test_deleted_requires_auth(env) -> None:
    transport = httpx.ASGITransport(app=env["app"])
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/dashboards/deleted")
    assert resp.status_code in (307, 401, 403)
