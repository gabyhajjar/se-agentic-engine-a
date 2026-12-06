"""Route tests for /api/rules: CRUD with the contract validation (live source
table, column existence, closed filter-op set, threshold/sla exclusivity,
line_template placeholders, family-conditional anti_join/join requirements),
enable toggle, preview + scan-now proxies, and the audit invariant on every
mutation."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from se_engine.admin.downstream import DownstreamError

pytestmark = pytest.mark.asyncio


COLUMNS = [
    {"name": "deal_id", "sql_type": "TEXT", "nullable": False,
     "source_header": "Deal ID", "key": "deal_id"},
    {"name": "deal_name", "sql_type": "TEXT", "nullable": True,
     "source_header": "Deal Name"},
    {"name": "owner_email", "sql_type": "TEXT", "nullable": True,
     "source_header": "Owner"},
    {"name": "stage", "sql_type": "TEXT", "nullable": True,
     "source_header": "Stage", "taxonomy": "funnel_stage"},
    {"name": "last_update", "sql_type": "DATE", "nullable": True,
     "source_header": "Last Update"},
]

LIVE_ROW = {"status": "live", "columns": COLUMNS}

RULE = {
    "name": "handoff_pending",
    "description": "deals stuck in handoff",
    "source_table": "internal_funnel",
    "id_column": "deal_id",
    "display_column": "deal_name",
    "owner_column": "owner_email",
    "date_column": "last_update",
    "filters": [{"column": "stage", "op": "eq", "value": "handoff"}],
    "threshold_days": 5,
    "line_template": "{display} ({id}) — {days}d over the {limit}d limit",
}

# The anti/join-side table (second registry lookup for the new families).
RELATED_COLUMNS = [
    {"name": "deal_id", "sql_type": "TEXT", "nullable": False,
     "source_header": "Deal ID", "key": "deal_id"},
    {"name": "opportunity_name", "sql_type": "TEXT", "nullable": True,
     "source_header": "Opportunity Name"},
    {"name": "forecast_category", "sql_type": "TEXT", "nullable": True,
     "source_header": "Forecast Category"},
    {"name": "touch_date", "sql_type": "DATE", "nullable": True,
     "source_header": "Touch Date"},
]

RELATED_LIVE_ROW = {"status": "live", "columns": RELATED_COLUMNS}

ANTI_RULE = {
    "name": "deal_untouched",
    "family": "anti_join",
    "source_table": "internal_funnel",
    "id_column": "deal_id",
    "display_column": "deal_name",
    "owner_column": "owner_email",
    "filters": [{"column": "stage", "op": "eq", "value": "handoff"}],
    "anti_table": "touches",
    "anti_join_source_column": "deal_id",
    "anti_join_target_column": "deal_id",
    "anti_date_column": "touch_date",
    "anti_filters": [{"column": "forecast_category", "op": "eq",
                      "value": "commit"}],
    "threshold_days": 14,
    "line_template": "{display} ({id}) — nothing in {limit}d+",
}

JOIN_RULE = {
    "name": "commit_deal_at_risk",
    "family": "join",
    "source_table": "internal_funnel",
    "id_column": "deal_id",
    "display_column": "deal_name",
    "owner_column": "owner_email",
    "date_column": "last_update",
    "filters": [{"column": "stage", "op": "eq", "value": "handoff"}],
    "join_table": "funnel",
    "join_source_column": "deal_id",
    "join_target_column": "deal_id",
    "join_display_column": "opportunity_name",
    "join_filters": [{"column": "forecast_category", "op": "eq",
                      "value": "commit"}],
    "threshold_days": 0,
    "inclusive": True,
    "line_template": "{id} on COMMIT deal {jdisplay} — silent {days}d",
}


async def _client(env: dict[str, Any], auth: bool = True) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=env["app"]),
        base_url="http://t",
        cookies=env["auth_cookies"] if auth else None,
    )


def _audit_for(env: dict[str, Any], request_id: str) -> list[dict[str, Any]]:
    return [r for r in env["audit"].rows if r.get("request_id") == request_id]


def _rule(**overrides: Any) -> dict[str, Any]:
    body = copy.deepcopy(RULE)
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


def _anti_rule(**overrides: Any) -> dict[str, Any]:
    body = copy.deepcopy(ANTI_RULE)
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


def _join_rule(**overrides: Any) -> dict[str, Any]:
    body = copy.deepcopy(JOIN_RULE)
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


# ────────── GET ──────────


async def test_list_rules_decodes_jsonb(env):
    env["session_factory"].enqueue(
        [
            {"name": "r1", "enabled": True, "source_table": "funnel",
             "filters": '[{"column": "stage", "op": "eq", "value": "won"}]',
             "escalate_values": None, "sort": 0, "updated_at": None},
        ]
    )
    async with await _client(env) as c:
        resp = await c.get("/api/rules")
    assert resp.status_code == 200
    rules = resp.json()["rules"]
    assert rules[0]["filters"] == [{"column": "stage", "op": "eq", "value": "won"}]


# ────────── POST (create) ──────────


async def test_create_rule_ok_audits(env):
    # Query order: registry lookup, (no sla_ref), conflict check, INSERT.
    env["session_factory"].enqueue(LIVE_ROW, None, None)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules", headers={"X-Request-ID": "01RULE_ADD"}, json=_rule()
        )
    assert resp.status_code == 201, resp.text
    assert resp.json() == {"name": "handoff_pending", "enabled": True}
    rows = _audit_for(env, "01RULE_ADD")
    assert len(rows) == 1
    assert rows[0]["action"] == "rule_create"
    assert rows[0]["result"] == "ok"
    assert rows[0]["resource"] == "rule:handoff_pending"


async def test_create_rule_with_sla_ref_ok(env):
    # Query order: registry lookup, sla_settings check, conflict check, INSERT.
    env["session_factory"].enqueue(LIVE_ROW, {"count": 1}, None, None)
    body = _rule(threshold_days=None, sla_ref="handoff_days",
                 severity_column="stage")
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=body)
    assert resp.status_code == 201, resp.text


async def test_create_rule_unknown_sla_ref_400(env):
    env["session_factory"].enqueue(LIVE_ROW, {"count": 0})
    body = _rule(threshold_days=None, sla_ref="ghost_sla")
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=body)
    assert resp.status_code == 400
    assert "sla_ref" in resp.json()["message"]


async def test_create_rule_both_threshold_and_sla_400(env):
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_rule(sla_ref="x_days"))
    assert resp.status_code == 400
    assert "exactly one" in resp.json()["message"]


async def test_create_rule_neither_threshold_nor_sla_400(env):
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_rule(threshold_days=None))
    assert resp.status_code == 400


async def test_create_rule_source_table_not_live_400(env):
    env["session_factory"].enqueue({"status": "pending", "columns": COLUMNS})
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_rule())
    assert resp.status_code == 400
    assert "not a live table" in resp.json()["message"]
    rows = [r for r in env["audit"].rows if r.get("action") == "rule_create"]
    assert rows and rows[-1]["result"] == "error"


async def test_create_rule_unknown_column_400(env):
    env["session_factory"].enqueue(LIVE_ROW)
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_rule(date_column="nope"))
    assert resp.status_code == 400
    assert "date_column" in resp.json()["message"]


async def test_create_rule_internal_columns_allowed(env):
    env["session_factory"].enqueue(LIVE_ROW, None, None)
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_rule(date_column="_ingested_at"))
    assert resp.status_code == 201, resp.text


async def test_create_rule_bad_filter_op_400(env):
    body = _rule(filters=[{"column": "stage", "op": "regex", "value": "x"}])
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=body)
    assert resp.status_code == 400
    assert "op" in resp.json()["message"]


async def test_create_rule_not_in_filter_ok(env):
    env["session_factory"].enqueue(LIVE_ROW, None, None)
    body = _rule(filters=[{"column": "stage", "op": "not_in",
                           "value": ["won", "lost"]}])
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=body)
    assert resp.status_code == 201, resp.text


async def test_create_rule_filter_unknown_column_400(env):
    env["session_factory"].enqueue(LIVE_ROW)
    body = _rule(filters=[{"column": "ghost", "op": "eq", "value": 1}])
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=body)
    assert resp.status_code == 400
    assert "ghost" in resp.json()["message"]


async def test_create_rule_bad_placeholder_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules", json=_rule(line_template="{display} at {hostname}")
        )
    assert resp.status_code == 400
    assert "hostname" in resp.json()["message"]


async def test_create_rule_bad_name_400(env):
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_rule(name="Bad Name"))
    assert resp.status_code == 400


async def test_create_rule_conflict_409(env):
    env["session_factory"].enqueue(LIVE_ROW, "handoff_pending")
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_rule())
    assert resp.status_code == 409
    rows = [r for r in env["audit"].rows if r.get("action") == "rule_create"]
    assert rows and rows[-1]["result"] == "error"


# ────────── POST — anti_join / join families ──────────


async def test_create_anti_join_mode_a_ok(env):
    # Query order: source registry, anti registry, conflict check, INSERT.
    env["session_factory"].enqueue(LIVE_ROW, RELATED_LIVE_ROW, None, None)
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_anti_rule())
    assert resp.status_code == 201, resp.text


async def test_create_anti_join_mode_b_ok(env):
    # date_column carries the aging; no anti-side recency window.
    env["session_factory"].enqueue(LIVE_ROW, RELATED_LIVE_ROW, None, None)
    body = _anti_rule(anti_date_column=None, date_column="last_update")
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=body)
    assert resp.status_code == 201, resp.text


async def test_create_anti_join_missing_anti_table_400(env):
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_anti_rule(anti_table=None))
    assert resp.status_code == 400
    assert "anti_table is required" in resp.json()["message"]


async def test_create_anti_join_no_aging_mode_400(env):
    body = _anti_rule(anti_date_column=None)  # and no date_column either
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=body)
    assert resp.status_code == 400
    assert "aging mode" in resp.json()["message"]


async def test_create_anti_join_anti_table_not_live_400(env):
    env["session_factory"].enqueue(
        LIVE_ROW, {"status": "pending", "columns": RELATED_COLUMNS}
    )
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_anti_rule())
    assert resp.status_code == 400
    assert "anti_table" in resp.json()["message"]
    assert "not a live table" in resp.json()["message"]


async def test_create_anti_join_unknown_anti_column_400(env):
    env["session_factory"].enqueue(LIVE_ROW, RELATED_LIVE_ROW)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules", json=_anti_rule(anti_join_target_column="ghost")
        )
    assert resp.status_code == 400
    assert "anti_join_target_column" in resp.json()["message"]


async def test_create_anti_join_source_column_checked_on_source_400(env):
    env["session_factory"].enqueue(LIVE_ROW)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules", json=_anti_rule(anti_join_source_column="ghost")
        )
    assert resp.status_code == 400
    assert "anti_join_source_column" in resp.json()["message"]
    assert "internal_funnel" in resp.json()["message"]


async def test_create_anti_join_bad_anti_filters_400(env):
    env["session_factory"].enqueue(LIVE_ROW, RELATED_LIVE_ROW)
    body = _anti_rule(anti_filters=[{"column": "ghost", "op": "eq", "value": 1}])
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=body)
    assert resp.status_code == 400
    assert "anti_filters[0]" in resp.json()["message"]


async def test_create_anti_join_anti_filters_bad_op_400(env):
    body = _anti_rule(anti_filters=[{"column": "touch_date", "op": "regex",
                                     "value": "x"}])
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=body)
    assert resp.status_code == 400
    assert "anti_filters[0].op" in resp.json()["message"]


async def test_create_join_ok(env):
    env["session_factory"].enqueue(LIVE_ROW, RELATED_LIVE_ROW, None, None)
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_join_rule())
    assert resp.status_code == 201, resp.text


async def test_create_join_missing_display_column_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules", json=_join_rule(join_display_column=None)
        )
    assert resp.status_code == 400
    assert "join_display_column is required" in resp.json()["message"]


async def test_create_join_missing_date_column_400(env):
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_join_rule(date_column=None))
    assert resp.status_code == 400
    assert "date_column" in resp.json()["message"]


async def test_create_join_table_not_live_400(env):
    env["session_factory"].enqueue(LIVE_ROW, None)
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_join_rule())
    assert resp.status_code == 400
    assert "join_table" in resp.json()["message"]


async def test_create_join_unknown_display_column_400(env):
    env["session_factory"].enqueue(LIVE_ROW, RELATED_LIVE_ROW)
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules", json=_join_rule(join_display_column="ghost")
        )
    assert resp.status_code == 400
    assert "join_display_column" in resp.json()["message"]


async def test_create_unknown_family_400(env):
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_rule(family="quantum_join"))
    assert resp.status_code == 400
    assert "family" in resp.json()["message"]


async def test_create_anti_fields_rejected_on_date_threshold_400(env):
    async with await _client(env) as c:
        resp = await c.post("/api/rules", json=_rule(anti_table="touches"))
    assert resp.status_code == 400
    assert "only valid for family 'anti_join'" in resp.json()["message"]


async def test_create_join_fields_rejected_on_anti_join_400(env):
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules", json=_anti_rule(join_display_column="opportunity_name")
        )
    assert resp.status_code == 400
    assert "only valid for family 'join'" in resp.json()["message"]


async def test_jdisplay_placeholder_only_for_join_family(env):
    # Rejected on the default family...
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules", json=_rule(line_template="{display} vs {jdisplay}")
        )
    assert resp.status_code == 400
    assert "jdisplay" in resp.json()["message"]
    # ...and on anti_join.
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules", json=_anti_rule(line_template="{display} {jdisplay}")
        )
    assert resp.status_code == 400
    assert "jdisplay" in resp.json()["message"]


async def test_edit_rule_to_join_family_ok(env):
    env["session_factory"].enqueue(LIVE_ROW, RELATED_LIVE_ROW, "commit_deal_at_risk")
    body = {k: v for k, v in _join_rule().items() if k != "name"}
    async with await _client(env) as c:
        resp = await c.put("/api/rules/commit_deal_at_risk", json=body)
    assert resp.status_code == 200, resp.text


async def test_list_rules_returns_and_decodes_family_fields(env):
    env["session_factory"].enqueue(
        [
            {"name": "r1", "enabled": True, "family": "anti_join",
             "source_table": "communities", "anti_table": "community_sessions",
             "anti_join_source_column": "community_id",
             "anti_join_target_column": "community_id",
             "anti_date_column": "session_date",
             "anti_filters": '[{"column": "active", "op": "eq", "value": true}]',
             "join_filters": None,
             "filters": "[]", "escalate_values": None, "sort": 50,
             "updated_at": None},
        ]
    )
    async with await _client(env) as c:
        resp = await c.get("/api/rules")
    assert resp.status_code == 200
    (rule,) = resp.json()["rules"]
    assert rule["family"] == "anti_join"
    assert rule["anti_table"] == "community_sessions"
    assert rule["anti_date_column"] == "session_date"
    assert rule["anti_filters"] == [
        {"column": "active", "op": "eq", "value": True}
    ]
    assert rule["join_filters"] is None


# ────────── PUT (edit / toggle) ──────────


async def test_edit_rule_ok_audits(env):
    env["session_factory"].enqueue(LIVE_ROW, "handoff_pending")
    body = {k: v for k, v in _rule(threshold_days=7).items() if k != "name"}
    async with await _client(env) as c:
        resp = await c.put(
            "/api/rules/handoff_pending",
            headers={"X-Request-ID": "01RULE_EDIT"},
            json=body,
        )
    assert resp.status_code == 200, resp.text
    rows = _audit_for(env, "01RULE_EDIT")
    assert len(rows) == 1
    assert rows[0]["action"] == "rule_edit"


async def test_edit_rule_unknown_404(env):
    env["session_factory"].enqueue(LIVE_ROW, None)  # UPDATE matches nothing
    body = {k: v for k, v in _rule().items() if k != "name"}
    async with await _client(env) as c:
        resp = await c.put("/api/rules/ghost", json=body)
    assert resp.status_code == 404


async def test_toggle_rule_audits(env):
    env["session_factory"].enqueue("handoff_pending")
    async with await _client(env) as c:
        resp = await c.put(
            "/api/rules/handoff_pending/enabled",
            headers={"X-Request-ID": "01RULE_TOG"},
            json={"enabled": False},
        )
    assert resp.status_code == 200
    assert resp.json() == {"name": "handoff_pending", "enabled": False}
    rows = _audit_for(env, "01RULE_TOG")
    assert len(rows) == 1
    assert rows[0]["action"] == "rule_toggle"


async def test_toggle_rule_unknown_404(env):
    env["session_factory"].enqueue(None)
    async with await _client(env) as c:
        resp = await c.put("/api/rules/ghost/enabled", json={"enabled": True})
    assert resp.status_code == 404


# ────────── DELETE ──────────


async def test_delete_rule_audits(env):
    env["session_factory"].enqueue("handoff_pending")
    async with await _client(env) as c:
        resp = await c.delete(
            "/api/rules/handoff_pending", headers={"X-Request-ID": "01RULE_DEL"}
        )
    assert resp.status_code == 200
    rows = _audit_for(env, "01RULE_DEL")
    assert len(rows) == 1
    assert rows[0]["action"] == "rule_delete"


async def test_delete_rule_unknown_404(env):
    env["session_factory"].enqueue(None)
    async with await _client(env) as c:
        resp = await c.delete("/api/rules/ghost")
    assert resp.status_code == 404


# ────────── preview + scan-now (worker proxies) ──────────


async def test_preview_proxies_and_audits(env):
    env["downstream"].expect(
        "rules_preview",
        {"rule": "handoff_pending",
         "findings": [{"rule": "handoff_pending", "entity_key": "D-1",
                       "line": "x", "owner_email": "a@x",
                       "escalation": False, "days": 7}]},
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules/handoff_pending/preview",
            headers={"X-Request-ID": "01RULE_PREV"},
        )
    assert resp.status_code == 200
    assert len(resp.json()["findings"]) == 1
    calls = [c for c in env["downstream"].calls if c[0] == "rules_preview"]
    assert len(calls) == 1
    rows = _audit_for(env, "01RULE_PREV")
    assert len(rows) == 1
    assert rows[0]["action"] == "rule_preview"


async def test_preview_unknown_rule_404(env):
    env["downstream"].expect_error(
        "rules_preview", DownstreamError("worker", 404, "no rule 'ghost'")
    )
    async with await _client(env) as c:
        resp = await c.post("/api/rules/ghost/preview")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


async def test_scan_now_proxies_and_audits(env):
    env["downstream"].expect(
        "rules_scan_now", {"rules_run": 5, "findings": 2, "nudges_sent": 1}
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules/scan-now", headers={"X-Request-ID": "01RULE_SCAN"}
        )
    assert resp.status_code == 200
    assert resp.json()["rules_run"] == 5
    rows = _audit_for(env, "01RULE_SCAN")
    assert len(rows) == 1
    assert rows[0]["action"] == "rules_scan_now"


async def test_scan_now_downstream_error_maps_502(env):
    env["downstream"].expect_error(
        "rules_scan_now", DownstreamError("worker", 503, "engine not wired")
    )
    async with await _client(env) as c:
        resp = await c.post(
            "/api/rules/scan-now", headers={"X-Request-ID": "01RULE_SCANERR"}
        )
    assert resp.status_code == 502
    rows = _audit_for(env, "01RULE_SCANERR")
    assert len(rows) == 1
    assert rows[0]["result"] == "error"
