"""Route tests for /api/slas: list (params + description + used_by_rules from
the app.rules join), upsert (scalar + per-severity map), description-only
update, shape validation, and the audit invariant on every mutation."""

from __future__ import annotations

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


def _audit_for(env: dict[str, Any], action: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("action") == action]


async def test_slas_require_auth(env):
    async with await _client(env, auth=False) as c:
        resp = await c.get("/api/slas")
    assert resp.status_code == 401


async def test_list_slas(env):
    # LEFT JOIN app.rules shape: one row per (sla, referencing rule); the rule
    # columns are NULL when no rule references the SLA.
    env["session_factory"].enqueue(
        [
            {"name": "gap_fill_days", "params": 14, "description": None,
             "updated_by": None, "updated_at": None,
             "rule": None, "source_table": None, "date_column": None,
             "enabled": None},
            {"name": "tac_stall_days", "params": '{"sev1": 2, "sev2": 5}',
             "description": "Maximum days a non-resolved TAC case may stall.",
             "updated_by": "admin", "updated_at": None,
             "rule": "tac_stall", "source_table": "tac_cases",
             "date_column": "last_update_date", "enabled": True},
            {"name": "tac_stall_days", "params": '{"sev1": 2, "sev2": 5}',
             "description": "Maximum days a non-resolved TAC case may stall.",
             "updated_by": "admin", "updated_at": None,
             "rule": "tac_stall_disabled", "source_table": "tac_cases",
             "date_column": "opened_date", "enabled": False},
        ]
    )
    async with await _client(env) as c:
        resp = await c.get("/api/slas")
    assert resp.status_code == 200
    slas = {s["name"]: s for s in resp.json()["slas"]}
    assert len(slas) == 2  # join rows collapse into one entry per SLA
    assert slas["gap_fill_days"]["params"] == 14
    assert slas["gap_fill_days"]["description"] is None
    assert slas["gap_fill_days"]["used_by_rules"] == []
    # JSONB-as-str is decoded to the map shape.
    assert slas["tac_stall_days"]["params"] == {"sev1": 2, "sev2": 5}
    assert slas["tac_stall_days"]["description"].startswith("Maximum days")
    assert slas["tac_stall_days"]["used_by_rules"] == [
        {"rule": "tac_stall", "source_table": "tac_cases",
         "date_column": "last_update_date", "enabled": True},
        {"rule": "tac_stall_disabled", "source_table": "tac_cases",
         "date_column": "opened_date", "enabled": False},
    ]


async def test_put_scalar_upserts_and_audits(env):
    async with await _client(env) as c:
        resp = await c.put(
            "/api/slas/gap_fill_days",
            headers={"X-Request-ID": "01SLA_PUT"},
            json={"params": 21},
        )
    assert resp.status_code == 200
    assert resp.json() == {"name": "gap_fill_days", "params": 21}
    rows = [r for r in env["audit"].rows if r.get("request_id") == "01SLA_PUT"]
    assert len(rows) == 1
    assert rows[0]["action"] == "sla_update"
    assert rows[0]["result"] == "ok"
    assert rows[0]["resource"] == "sla:gap_fill_days"


async def test_put_severity_map_ok(env):
    async with await _client(env) as c:
        resp = await c.put(
            "/api/slas/tac_stall_days",
            json={"params": {"sev1": 2, "sev2": 5, "sev3": 10}},
        )
    assert resp.status_code == 200
    assert resp.json()["params"] == {"sev1": 2, "sev2": 5, "sev3": 10}


@pytest.mark.parametrize(
    "params",
    [-1, "14", True, {}, {"sev1": -2}, {"sev1": "2"}, {"sev1": True}, [1, 2], None],
)
async def test_put_bad_shape_400_audits_error(env, params):
    async with await _client(env) as c:
        resp = await c.put("/api/slas/gap_fill_days", json={"params": params})
    assert resp.status_code == 400, f"{params!r} should be rejected"
    assert resp.json()["code"] == "validation"
    rows = _audit_for(env, "sla_update")
    assert rows and rows[-1]["result"] == "error"


async def test_put_bad_name_400(env):
    async with await _client(env) as c:
        resp = await c.put("/api/slas/Bad%20Name", json={"params": 3})
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"


# ────────── PUT description ──────────


async def test_put_description_only_updates_and_audits(env):
    env["session_factory"].enqueue("tac_stall_days")  # UPDATE ... RETURNING name
    async with await _client(env) as c:
        resp = await c.put(
            "/api/slas/tac_stall_days",
            headers={"X-Request-ID": "01SLA_DESC"},
            json={"description": "Portal-edited meaning."},
        )
    assert resp.status_code == 200
    assert resp.json() == {"name": "tac_stall_days",
                           "description": "Portal-edited meaning."}
    rows = [r for r in env["audit"].rows if r.get("request_id") == "01SLA_DESC"]
    assert len(rows) == 1
    assert rows[0]["action"] == "sla_update"
    assert rows[0]["result"] == "ok"
    assert rows[0]["payload"] == {"description": "Portal-edited meaning."}


async def test_put_description_only_unknown_sla_404(env):
    env["session_factory"].enqueue(None)  # UPDATE matches nothing
    async with await _client(env) as c:
        resp = await c.put("/api/slas/ghost_days", json={"description": "x"})
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_put_params_and_description_together(env):
    async with await _client(env) as c:
        resp = await c.put(
            "/api/slas/gap_fill_days",
            json={"params": 21, "description": "Days before a gap is flagged."},
        )
    assert resp.status_code == 200
    assert resp.json() == {"name": "gap_fill_days", "params": 21,
                           "description": "Days before a gap is flagged."}
    rows = _audit_for(env, "sla_update")
    assert rows[-1]["result"] == "ok"
    assert rows[-1]["payload"] == {"params": 21,
                                   "description": "Days before a gap is flagged."}


async def test_put_null_description_400(env):
    async with await _client(env) as c:
        resp = await c.put("/api/slas/gap_fill_days", json={"description": None})
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"


async def test_put_no_fields_400(env):
    async with await _client(env) as c:
        resp = await c.put("/api/slas/gap_fill_days", json={})
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation"


async def test_get_slas_does_not_audit(env):
    env["session_factory"].enqueue([])
    async with await _client(env) as c:
        resp = await c.get("/api/slas", headers={"X-Request-ID": "01SLA_GET"})
    assert resp.status_code == 200
    assert [r for r in env["audit"].rows if r.get("request_id") == "01SLA_GET"] == []
