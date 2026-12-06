"""Behavioral tests for the anti-join and cross-table join rule families
(Lane K), plus the family-dispatch regressions (default = v1 date_threshold,
unknown family skipped).

The row-fetch seam here is FILTER-AWARE (unlike ``patch_fetch``): the engine
pushes the anti-side recency window and the candidate in-list into the
secure_query Filter list, so the fake must evaluate them for the suppression
semantics to be observable end-to-end.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from se_engine.rules.engine import RulesEngine

from .conftest import (
    FakeAudit,
    FakeRedis,
    FakeRuntime,
    PermissiveRegistry,
    StaticRegistry,
    make_engine,
    make_entry,
    patch_fetch,
    rule_row,
)

TODAY = date.today()


# ── filter-aware row-fetch seam ──


def _norm(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return v


def _row_passes(row: dict[str, Any], flt: Any) -> bool:
    v = row.get(flt.column)
    if flt.op == "is_not_null":
        return v is not None
    if flt.op == "is_null":
        return v is None
    if flt.op == "in":
        return v in flt.value
    if flt.op == "not_in":
        return v not in flt.value
    if v is None:
        return False
    a, b = _norm(v), _norm(flt.value)
    return {
        "eq": a == b, "ne": a != b,
        "lt": a < b, "lte": a <= b,
        "gt": a > b, "gte": a >= b,
    }[flt.op]


def patch_fetch_filtered(
    engine: RulesEngine,
    rows_by_table: dict[str, list[dict[str, Any]]],
    captured: list | None = None,
) -> None:
    """Patch the row-fetch seam with canned rows that HONOR the query's
    filters (evaluated in Python) — the anti/join semantics live there."""

    async def fake_fetch(qinput):  # type: ignore[no-untyped-def]
        if captured is not None:
            captured.append(qinput)
        rows = [dict(r) for r in rows_by_table.get(qinput.table, [])]
        return [r for r in rows if all(_row_passes(r, f) for f in qinput.filters)]

    engine._fetch_rows = fake_fetch  # type: ignore[method-assign]


# ── seeded rule rows, copied from dictionary/rules.yaml (lane K) ──

COMMUNITY_GAP_RULE = rule_row(
    name="community_session_gap",
    family="anti_join",
    source_table="communities",
    id_column="community_id",
    display_column="community_name",
    owner_column="owner_se_email",
    date_column=None,
    anti_table="community_sessions",
    anti_join_source_column="community_id",
    anti_join_target_column="community_id",
    anti_date_column="session_date",
    sla_ref="community_session_gap_days",
    filters=[{"column": "active", "op": "eq", "value": True}],
    marker="⚪",
    entity_prefix="cmty",
    line_template="**{display}** ({id}) — no session in **{limit}d+** ({owner})",
    sort=50,
)

WON_STORY_RULE = rule_row(
    name="won_deal_no_story",
    family="anti_join",
    source_table="funnel",
    id_column="deal_id",
    display_column="opportunity_name",
    account_column="account_name",
    owner_column="se_email",
    date_column="close_date",
    anti_table="win_stories",
    anti_join_source_column="deal_id",
    anti_join_target_column="deal_id",
    sla_ref="won_story_grace_days",
    filters=[{"column": "stage", "op": "eq", "value": "5_closed_won"}],
    marker="🟡",
    entity_prefix="wonstory",
    line_template=(
        "**{display}** {account} closed won **{days}d ago** — "
        "no win story yet ({owner})"
    ),
    sort=52,
)

COMMIT_RISK_RULE = rule_row(
    name="commit_deal_at_risk",
    family="join",
    source_table="tac_cases",
    id_column="case_id",
    display_column="title",
    account_column="account_name",
    owner_column="owner_email",
    date_column="last_update_date",
    severity_column="severity",
    threshold_days=0,
    inclusive=True,
    join_table="funnel",
    join_source_column="deal_id",
    join_target_column="deal_id",
    join_display_column="opportunity_name",
    join_filters=[{"column": "forecast_category", "op": "eq", "value": "commit"}],
    filters=[
        {"column": "status", "op": "not_in", "value": ["resolved", "closed"]},
        {"column": "severity", "op": "in", "value": ["sev1", "sev2"]},
        {"column": "deal_id", "op": "is_not_null"},
    ],
    escalate_values=["sev1"],
    marker="🟠",
    entity_prefix="commitrisk",
    line_template=(
        "**TAC {id}** ({severity}) on COMMIT deal *{jdisplay}* — "
        "{account}, silent **{days}d** ({owner})"
    ),
    sort=53,
)


def community(cid: str, name: str, active: bool = True) -> dict[str, Any]:
    return {
        "community_id": cid,
        "community_name": name,
        "owner_se_email": "noor.kassem@cisco.com",
        "active": active,
    }


def session(cid: str, days_ago: int) -> dict[str, Any]:
    return {"community_id": cid, "session_date": TODAY - timedelta(days=days_ago)}


def won_deal(deal_id: str, days_since_close: int, stage: str = "5_closed_won"):
    return {
        "deal_id": deal_id,
        "opportunity_name": "DC refresh",
        "account_name": "Al Noor Banking Group",
        "se_email": "rashid.alfarsi@cisco.com",
        "stage": stage,
        "close_date": TODAY - timedelta(days=days_since_close),
    }


def tac_case(
    case_id: str, severity: str, deal_id: str | None, days_silent: int = 4,
    status: str = "open",
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "title": "Core switch flapping",
        "account_name": "Al Noor Banking Group",
        "owner_email": "rashid.alfarsi@cisco.com",
        "severity": severity,
        "status": status,
        "deal_id": deal_id,
        "last_update_date": TODAY - timedelta(days=days_silent),
    }


# ── anti_join mode (a): anti_date_column set — anti-side recency window ──


async def test_anti_mode_a_recent_anti_row_suppresses_stale_does_not(
    db_state, factory
):
    db_state.rules = [COMMUNITY_GAP_RULE]
    db_state.slas = {"community_session_gap_days": 45}
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch_filtered(engine, {
        "communities": [
            community("C-1", "AI Builders"),          # recent session -> quiet
            community("C-2", "SP Routing Guild"),     # stale session  -> fires
            community("C-3", "Retired Circle", active=False),  # filtered out
        ],
        "community_sessions": [
            session("C-1", 10),   # inside the 45d window: suppresses C-1
            session("C-2", 50),   # outside the window: does NOT suppress C-2
        ],
    })

    found = await engine.preview("community_session_gap")

    assert [f["entity_key"] for f in found] == ["cmty:C-2"]
    assert found[0]["line"] == (
        "⚪ **SP Routing Guild** (C-2) — no session in **45d+** "
        "(noor.kassem@cisco.com)"
    )
    assert found[0]["owner_email"] == "noor.kassem@cisco.com"
    assert found[0]["days"] == ""  # no source date clock in mode (a)


async def test_anti_mode_a_no_anti_rows_at_all_fires(db_state, factory):
    db_state.rules = [COMMUNITY_GAP_RULE]
    db_state.slas = {"community_session_gap_days": 45}
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch_filtered(engine, {
        "communities": [community("C-9", "Wireless Corner")],
        "community_sessions": [],
    })
    found = await engine.preview("community_session_gap")
    assert [f["entity_key"] for f in found] == ["cmty:C-9"]


async def test_anti_mode_a_query_carries_recency_filter_and_in_list(
    db_state, factory
):
    db_state.rules = [COMMUNITY_GAP_RULE]
    db_state.slas = {"community_session_gap_days": 45}
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    patch_fetch_filtered(engine, {
        "communities": [community("C-1", "AI Builders")],
        "community_sessions": [],
    }, captured)

    await engine.preview("community_session_gap")

    source_q, anti_q = captured
    # Source: filters only — no is_not_null/cutoff aging (mode a).
    assert source_q.table == "communities"
    assert [f.op for f in source_q.filters] == ["eq"]
    assert source_q.select == ["community_id", "community_name",
                               "owner_se_email"]
    # Anti: anti_filters (none here) + recency window + candidate in-list.
    assert anti_q.table == "community_sessions"
    dumped = [f.model_dump() for f in anti_q.filters]
    assert dumped[0] == {
        "column": "session_date", "op": "gte",
        "value": (TODAY - timedelta(days=45)).isoformat(),
    }
    assert dumped[1] == {"column": "community_id", "op": "in", "value": ["C-1"]}
    assert anti_q.select == ["community_id"]


async def test_anti_mode_a_days_renders_from_source_date_when_set(
    db_state, factory
):
    db_state.rules = [rule_row(
        name="r1", family="anti_join", source_table="src", id_column="id",
        date_column="opened", anti_table="anti",
        anti_join_source_column="id", anti_join_target_column="ref",
        anti_date_column="seen", threshold_days=5,
        line_template="{id} quiet, open {days}d, window {limit}d",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch_filtered(engine, {
        "src": [{"id": 7, "opened": TODAY - timedelta(days=12)}],
        "anti": [],
    })
    found = await engine.preview("r1")
    # Source NOT aged (12d old row fires with a 5d threshold on the ANTI side).
    assert found[0]["line"] == "⚪ 7 quiet, open 12d, window 5d"
    assert found[0]["days"] == 12


# ── anti_join mode (b): no anti_date_column — v1 source aging, any match ──


async def test_anti_mode_b_any_anti_row_suppresses_and_source_ages(
    db_state, factory
):
    db_state.rules = [WON_STORY_RULE]
    db_state.slas = {"won_story_grace_days": 7}
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch_filtered(engine, {
        "funnel": [
            won_deal("D-100", 10),                    # no story -> fires
            won_deal("D-101", 300),                   # ancient story suppresses
            won_deal("D-102", 3),                     # inside grace -> quiet
            won_deal("D-103", 10, stage="4_negotiation"),  # filtered out
        ],
        "win_stories": [
            {"deal_id": "D-101"},   # ANY story suppresses, however old
        ],
    })

    found = await engine.preview("won_deal_no_story")

    assert [f["entity_key"] for f in found] == ["wonstory:D-100"]
    assert found[0]["line"] == (
        "🟡 **DC refresh** Al Noor Banking Group closed won **10d ago** — "
        "no win story yet (rashid.alfarsi@cisco.com)"
    )
    assert found[0]["days"] == 10


async def test_anti_mode_b_query_has_no_recency_filter(db_state, factory):
    db_state.rules = [WON_STORY_RULE]
    db_state.slas = {"won_story_grace_days": 7}
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    patch_fetch_filtered(engine, {
        "funnel": [won_deal("D-100", 10)], "win_stories": [],
    }, captured)

    await engine.preview("won_deal_no_story")

    source_q, anti_q = captured
    # Source: v1 aging (is_not_null + strict cutoff on close_date).
    ops = [f.op for f in source_q.filters]
    assert ops == ["eq", "is_not_null", "lt"]
    assert source_q.filters[-1].value == (TODAY - timedelta(days=7)).isoformat()
    # Anti: just the in-list — no session_date/gte anywhere.
    assert [f.model_dump() for f in anti_q.filters] == [
        {"column": "deal_id", "op": "in", "value": ["D-100"]}
    ]


async def test_anti_mode_b_anti_filters_narrow_what_suppresses(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", family="anti_join", source_table="src", id_column="id",
        date_column="d", threshold_days=0, anti_table="anti",
        anti_join_source_column="id", anti_join_target_column="ref",
        anti_filters=[{"column": "kind", "op": "eq", "value": "published"}],
        line_template="{id}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch_filtered(engine, {
        "src": [
            {"id": 1, "d": TODAY - timedelta(days=2)},
            {"id": 2, "d": TODAY - timedelta(days=2)},
        ],
        "anti": [
            {"ref": 1, "kind": "draft"},      # fails anti_filters -> no suppress
            {"ref": 2, "kind": "published"},  # suppresses
        ],
    })
    found = await engine.preview("r1")
    assert [f["entity_key"] for f in found] == ["r1:1"]


async def test_anti_null_join_value_never_matches_so_it_fires(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", family="anti_join", source_table="src", id_column="id",
        date_column="d", threshold_days=0, anti_table="anti",
        anti_join_source_column="link", anti_join_target_column="ref",
        line_template="{id}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch_filtered(engine, {
        "src": [{"id": 1, "link": None, "d": TODAY - timedelta(days=2)}],
        "anti": [{"ref": None}],
    })
    found = await engine.preview("r1")
    assert [f["entity_key"] for f in found] == ["r1:1"]


# ── join family: source rows that DO have a matching row ──


async def test_join_match_required_jdisplay_rendered_join_filters_honored(
    db_state, factory
):
    db_state.rules = [COMMIT_RISK_RULE]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch_filtered(engine, {
        "tac_cases": [
            tac_case("1042", "sev1", "D-100"),            # commit deal -> 🔴
            tac_case("1043", "sev2", "D-200"),            # upside deal -> quiet
            tac_case("1044", "sev2", "D-999"),            # no funnel row -> quiet
            tac_case("1045", "sev2", None),               # is_not_null filter
            tac_case("1046", "sev3", "D-100"),            # severity filter
            tac_case("1047", "sev2", "D-100", status="resolved"),  # status filter
        ],
        "funnel": [
            {"deal_id": "D-100", "opportunity_name": "DC refresh",
             "forecast_category": "commit"},
            {"deal_id": "D-200", "opportunity_name": "Campus rollout",
             "forecast_category": "upside"},
        ],
    })

    found = await engine.preview("commit_deal_at_risk")

    assert [f["entity_key"] for f in found] == ["commitrisk:1042"]
    assert found[0]["line"] == (
        "🔴 **TAC 1042** (sev1) on COMMIT deal *DC refresh* — "
        "Al Noor Banking Group, silent **4d** (rashid.alfarsi@cisco.com)"
    )
    assert found[0]["escalation"] is True
    assert found[0]["days"] == 4


async def test_join_threshold_zero_inclusive_fires_today(db_state, factory):
    db_state.rules = [COMMIT_RISK_RULE]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch_filtered(engine, {
        "tac_cases": [tac_case("1042", "sev2", "D-100", days_silent=0)],
        "funnel": [{"deal_id": "D-100", "opportunity_name": "DC refresh",
                    "forecast_category": "commit"}],
    })
    found = await engine.preview("commit_deal_at_risk")
    assert [f["days"] for f in found] == [0]
    assert found[0]["escalation"] is False  # sev2 not in escalate_values
    assert found[0]["line"].startswith("🟠 ")


async def test_join_first_match_wins_for_jdisplay(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", family="join", source_table="src", id_column="id",
        date_column="d", threshold_days=0, inclusive=True,
        join_table="other", join_source_column="ref", join_target_column="key",
        join_display_column="label", line_template="{id}->{jdisplay}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch_filtered(engine, {
        "src": [{"id": 1, "ref": "K", "d": TODAY}],
        "other": [{"key": "K", "label": "first"}, {"key": "K", "label": "second"}],
    })
    found = await engine.preview("r1")
    assert found[0]["line"] == "⚪ 1->first"


async def test_join_in_list_chunked_at_500(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", family="join", source_table="src", id_column="id",
        date_column="d", threshold_days=0, inclusive=True,
        join_table="other", join_source_column="id", join_target_column="key",
        join_display_column="label", line_template="{id}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    src_rows = [{"id": i, "d": TODAY} for i in range(501)]
    other_rows = [{"key": i, "label": f"L{i}"} for i in range(501)]
    patch_fetch_filtered(engine, {"src": src_rows, "other": other_rows}, captured)

    found = await engine.preview("r1")

    assert len(found) == 501
    match_qs = [q for q in captured if q.table == "other"]
    assert len(match_qs) == 2  # 501 candidate values -> chunks of 500 + 1
    in_lists = [next(f for f in q.filters if f.op == "in").value for q in match_qs]
    assert [len(v) for v in in_lists] == [500, 1]
    assert sorted(in_lists[0] + in_lists[1]) == list(range(501))


# ── family dispatch: default + unknown + not-live isolation ──


async def test_missing_family_key_defaults_to_v1_date_threshold(db_state, factory):
    legacy = rule_row(name="r1", source_table="t", threshold_days=5,
                      line_template="item {id}")
    legacy.pop("family")  # pre-015 row shape
    db_state.rules = [legacy]
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    patch_fetch(engine, {"t": [{"id": 1, "d": TODAY - timedelta(days=6)}]}, captured)
    found = await engine.preview("r1")
    assert [f["entity_key"] for f in found] == ["r1:1"]
    assert len(captured) == 1  # v1 = single source query, no match query


async def test_unknown_family_skipped_scan_continues(db_state, factory):
    db_state.rules = [
        rule_row(name="a_new", family="quantum_join", source_table="t",
                 threshold_days=0, line_template="{id}", sort=1),
        rule_row(name="b_ok", source_table="t", threshold_days=0,
                 line_template="{id}", sort=2),
    ]
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    patch_fetch(engine, {"t": [{"id": 1, "d": TODAY - timedelta(days=1)}]}, captured)

    report = await engine.scan_once()

    assert report.by_rule == {"b_ok": 1}
    assert len(captured) == 1  # the unknown-family rule never queried


async def test_anti_table_not_live_skips_rule_not_scan(db_state, factory):
    class _Registry(StaticRegistry):
        def get(self, internal_name):  # type: ignore[override]
            if internal_name in ("src", "t"):
                return make_entry(internal_name, {"id": "BIGINT", "d": "DATE"}, "id")
            return super().get(internal_name)  # IdentifierError

    db_state.rules = [
        rule_row(name="a_anti", family="anti_join", source_table="src",
                 id_column="id", date_column="d", threshold_days=0,
                 anti_table="ghost", anti_join_source_column="id",
                 anti_join_target_column="ref", line_template="{id}", sort=1),
        rule_row(name="b_ok", source_table="t", threshold_days=0,
                 line_template="{id}", sort=2),
    ]
    engine = make_engine(factory, _Registry([]))
    patch_fetch(engine, {"t": [{"id": 1, "d": TODAY - timedelta(days=1)}]})

    report = await engine.scan_once()

    assert report.by_rule == {"b_ok": 1}


async def test_anti_findings_flow_through_scan_delivery(db_state, factory):
    """Anti-join findings ride the family-agnostic cooldown/delivery path."""
    db_state.rules = [COMMUNITY_GAP_RULE]
    db_state.slas = {"community_session_gap_days": 45}
    redis = FakeRedis()
    audit = FakeAudit()
    runtime = FakeRuntime({"notifications.governance_space_id": "ROOM-1"})
    engine = make_engine(factory, PermissiveRegistry([]), runtime, redis, audit)
    patch_fetch_filtered(engine, {
        "communities": [community("C-2", "SP Routing Guild")],
        "community_sessions": [],
    })

    report = await engine.scan_once("req-9")

    assert report.by_rule == {"community_session_gap": 1}
    assert report.space_posted is True
    ((_, fields),) = redis.xadds
    assert "no session in **45d+**" in fields["markdown"]
    assert {w["k"] for w in db_state.nudge_writes} == {"cmty:C-2"}
    assert audit.calls[0]["payload"]["by_rule"] == {"community_session_gap": 1}
