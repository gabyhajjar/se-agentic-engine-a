"""Behavioral tests for the generic DB-driven rules engine (P8-4 v2).

The line-format tests transcribe the OLD hardcoded f-strings verbatim (from
the pre-rewrite ``rules/engine.py``) and assert the seeded templates in
``dictionary/rules.yaml`` reproduce them byte-for-byte for the same inputs.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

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


# ── seeded rule rows, copied from dictionary/rules.yaml ──

TAC_RULE = rule_row(
    name="tac_stall",
    source_table="tac_cases",
    id_column="case_id",
    display_column="title",
    account_column="account_name",
    owner_column="owner_email",
    date_column="last_update_date",
    severity_column="severity",
    sla_ref="tac_stall_days",
    filters=[{"column": "status", "op": "not_in", "value": ["resolved", "closed"]}],
    marker="🟠",
    escalate_values=["sev1", "sev2"],
    entity_prefix="tac",
    line_template=(
        "**TAC {id}** ({severity}) {account} — *{display}* — "
        "**{days}d silent** (SLA {limit}d), owner {owner}"
    ),
    sort=10,
)

BE_ASK_RULE = rule_row(
    name="be_ask_overdue",
    source_table="be_planning",
    id_column="plan_item_id",
    display_column="active_ask",
    account_column="account_name",
    owner_column="ask_owner_email",
    date_column="last_review_date",
    extra_column="be_tag",
    sla_ref="be_ask_overdue_escalate_days",
    filters=[{"column": "ask_status", "op": "eq", "value": "open"}],
    marker="⚪",
    entity_prefix="ask",
    line_template=(
        '**BE ask** {account} × {extra} — "{display}" '
        "open since review {date} ({owner})"
    ),
    sort=32,
)

TAC_SLAS = {"tac_stall_days": {"sev1": 2, "sev2": 3, "sev3": 7, "sev4": 10}}


def old_tac_line(r: dict, limit: int, silent: int) -> str:
    """The pre-rewrite `_r1_tac_stall` f-string, verbatim."""
    esc = r["severity"] in ("sev1", "sev2")
    return (f"{'🔴' if esc else '🟠'} **TAC {r['case_id']}** "
            f"({r['severity']}) {r['account_name']} — "
            f"*{r['title']}* — **{silent}d silent** (SLA {limit}d), "
            f"owner {r['owner_email']}")


def old_be_ask_line(r: dict) -> str:
    """The pre-rewrite `_r3_governance` BE-ask f-string, verbatim."""
    return (f"⚪ **BE ask** {r['account_name']} × {r['be_tag']} — "
            f"\"{r['active_ask']}\" open since review "
            f"{r['last_review_date']} ({r['ask_owner_email']})")


def tac_row(case_id: str, severity: str, days_silent: int) -> dict:
    return {
        "case_id": case_id,
        "severity": severity,
        "title": "Core switch flapping",
        "account_name": "Al Noor Banking Group",
        "owner_email": "rashid.alfarsi@cisco.com",
        "last_update_date": TODAY - timedelta(days=days_silent),
    }


# ── line output parity with the old hardcoded families ──


async def test_tac_stall_lines_match_old_format_per_severity(db_state, factory):
    db_state.rules = [TAC_RULE]
    db_state.slas = dict(TAC_SLAS)
    engine = make_engine(factory, PermissiveRegistry([]))
    rows = [
        tac_row("1042", "sev3", 12),   # 12 > 7  -> finding, 🟠
        tac_row("1043", "sev1", 5),    # 5 > 2   -> finding, 🔴 escalation
        tac_row("1044", "sev4", 10),   # 10 > 10 -> NOT a finding (strict)
    ]
    patch_fetch(engine, {"tac_cases": rows})

    found = await engine.preview("tac_stall")

    assert [f["entity_key"] for f in found] == ["tac:1042", "tac:1043"]
    assert found[0]["line"] == old_tac_line(rows[0], limit=7, silent=12)
    assert found[1]["line"] == old_tac_line(rows[1], limit=2, silent=5)
    assert found[0]["escalation"] is False
    assert found[1]["escalation"] is True
    assert found[1]["line"].startswith("🔴 ")
    assert found[0]["owner_email"] == "rashid.alfarsi@cisco.com"
    assert [f["days"] for f in found] == [12, 5]


async def test_be_ask_overdue_line_matches_old_format(db_state, factory):
    db_state.rules = [BE_ASK_RULE]
    db_state.slas = {"be_ask_overdue_escalate_days": 5}
    engine = make_engine(factory, PermissiveRegistry([]))
    row = {
        "plan_item_id": 5,
        "account_name": "Al Noor Banking Group",
        "be_tag": "security",
        "active_ask": "Zero-trust workshop",
        "ask_owner_email": "lina.haddad@cisco.com",
        "last_review_date": TODAY - timedelta(days=9),
    }
    patch_fetch(engine, {"be_planning": [row]})

    found = await engine.preview("be_ask_overdue")

    assert len(found) == 1
    assert found[0]["line"] == old_be_ask_line(row)
    assert found[0]["entity_key"] == "ask:5"


# ── threshold resolution ──


async def test_scalar_threshold_strict_vs_inclusive(db_state, factory):
    rows = [
        {"id": 1, "d": TODAY - timedelta(days=5)},
        {"id": 2, "d": TODAY - timedelta(days=6)},
    ]
    for inclusive, expected_ids in ((False, [2]), (True, [1, 2])):
        db_state.rules = [rule_row(
            name="r1", source_table="t", threshold_days=5,
            inclusive=inclusive, line_template="item {id}",
        )]
        engine = make_engine(factory, PermissiveRegistry([]))
        patch_fetch(engine, {"t": rows})
        found = await engine.preview("r1")
        assert [f["entity_key"] for f in found] == [f"r1:{i}" for i in expected_ids]


async def test_threshold_zero_is_valid_not_a_skip(db_state, factory):
    db_state.rules = [rule_row(
        name="overdue", source_table="t", threshold_days=0, line_template="{id}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch(engine, {"t": [
        {"id": 1, "d": TODAY},                      # 0 > 0 -> no
        {"id": 2, "d": TODAY - timedelta(days=1)},  # 1 > 0 -> yes
    ]})
    found = await engine.preview("overdue")
    assert [f["days"] for f in found] == [1]


async def test_sla_ref_missing_falls_back_to_threshold_days(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", source_table="t", sla_ref="nope", threshold_days=3,
        line_template="{id}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch(engine, {"t": [{"id": 1, "d": TODAY - timedelta(days=4)}]})
    assert len(await engine.preview("r1")) == 1


async def test_unresolvable_threshold_skips_rule_without_error(db_state, factory):
    db_state.rules = [rule_row(name="r1", source_table="t", sla_ref="nope",
                               threshold_days=None, line_template="{id}")]
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    patch_fetch(engine, {"t": [{"id": 1, "d": TODAY - timedelta(days=99)}]}, captured)
    assert await engine.preview("r1") == []
    assert captured == []  # skipped before any data query


async def test_per_severity_map_thresholds_and_map_miss_default(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", source_table="t", sla_ref="m", severity_column="sev",
        line_template="{id}",
    )]
    db_state.slas = {"m": json.dumps({"hot": 1, "cold": 20})}  # JSONB-as-string
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch(engine, {"t": [
        {"id": 1, "sev": "hot", "d": TODAY - timedelta(days=2)},    # 2 > 1  -> yes
        {"id": 2, "sev": "cold", "d": TODAY - timedelta(days=2)},   # 2 > 20 -> no
        {"id": 3, "sev": "unknown", "d": TODAY - timedelta(days=8)},  # default 7 -> yes
    ]})
    found = await engine.preview("r1")
    assert [f["entity_key"] for f in found] == ["r1:1", "r1:3"]


# ── query construction (the secure_query input) ──


async def test_query_input_carries_cutoff_prefilter_and_selects(db_state, factory):
    db_state.rules = [TAC_RULE]
    db_state.slas = dict(TAC_SLAS)
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    patch_fetch(engine, {"tac_cases": []}, captured)

    await engine.preview("tac_stall")

    (q,) = captured
    assert q.table == "tac_cases"
    assert q.limit == 10_000
    # non-null rule columns, deduped, order-preserving
    assert q.select == ["case_id", "title", "account_name", "owner_email",
                        "last_update_date", "severity"]
    dumped = [f.model_dump() for f in q.filters]
    assert dumped[0] == {"column": "status", "op": "not_in",
                         "value": ["resolved", "closed"]}
    assert dumped[1] == {"column": "last_update_date", "op": "is_not_null",
                         "value": None}
    # per-severity map -> prefilter on min(map.values()); strict -> "lt"
    assert dumped[2] == {"column": "last_update_date", "op": "lt",
                         "value": (TODAY - timedelta(days=2)).isoformat()}


async def test_inclusive_rule_prefilters_with_lte(db_state, factory):
    db_state.rules = [rule_row(name="r1", source_table="t", threshold_days=30,
                               inclusive=True, line_template="{id}")]
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    patch_fetch(engine, {"t": []}, captured)
    await engine.preview("r1")
    cutoff = captured[0].filters[-1]
    assert cutoff.op == "lte"
    assert cutoff.value == (TODAY - timedelta(days=30)).isoformat()


async def test_duplicate_rule_columns_dedupe_in_select(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", source_table="t", id_column="x", display_column="x",
        date_column="d", threshold_days=1, line_template="{id}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    patch_fetch(engine, {"t": []}, captured)
    await engine.preview("r1")
    assert captured[0].select == ["x", "d"]


# ── template rendering ──


async def test_template_missing_field_renders_empty_string(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", source_table="t", threshold_days=0, marker="🟡",
        line_template="**{id}** account=[{account}] days={days}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch(engine, {"t": [{"id": 9, "d": TODAY - timedelta(days=3)}]})
    found = await engine.preview("r1")
    # no account_column on the rule -> {account} formats as empty, no raise
    assert found[0]["line"] == "🟡 **9** account=[] days=3"


async def test_template_error_falls_back_to_generic_line(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", source_table="widgets", threshold_days=0, marker="🟡",
        date_column="due", line_template="**{id}** {",  # malformed template
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch(engine, {"widgets": [{"id": 7, "due": TODAY - timedelta(days=3)}]})
    found = await engine.preview("r1")
    assert found[0]["line"] == "🟡 **widgets 7** — **3d** past due"


# ── escalation ──


async def test_escalate_flag_forces_red_marker(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", source_table="t", threshold_days=0, marker="🟠",
        escalate=True, line_template="{id}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch(engine, {"t": [{"id": 1, "d": TODAY - timedelta(days=1)}]})
    found = await engine.preview("r1")
    assert found[0]["escalation"] is True
    assert found[0]["line"] == "🔴 1"


async def test_space_post_groups_escalations_with_old_heading_and_footer(
    db_state, factory
):
    db_state.rules = [TAC_RULE]
    db_state.slas = dict(TAC_SLAS)
    redis = FakeRedis()
    audit = FakeAudit()
    runtime = FakeRuntime({"notifications.governance_space_id": "ROOM-1"})
    engine = make_engine(factory, PermissiveRegistry([]), runtime, redis, audit)
    rows = [tac_row("1042", "sev3", 12), tac_row("1043", "sev1", 5)]
    patch_fetch(engine, {"tac_cases": rows})

    report = await engine.scan_once("req-1")

    assert report.findings == 2
    assert report.nudged == 2
    assert report.space_posted is True
    assert report.by_rule == {"tac_stall": 2}
    ((stream, fields),) = redis.xadds
    assert stream == "queue:outgoing"
    assert fields["to_room_id"] == "ROOM-1"
    md = fields["markdown"]
    assert md == "\n".join([
        "## ⏰ SE Engine governance scan",
        "**Escalations**",
        f"- {old_tac_line(rows[1], limit=2, silent=5)}",
        "**Needs attention**",
        f"- {old_tac_line(rows[0], limit=7, silent=12)}",
        "_Thresholds are runtime settings — tune them in the portal._",
    ])
    # nudges recorded + audited
    assert {w["k"] for w in db_state.nudge_writes} == {"tac:1042", "tac:1043"}
    assert audit.calls[0]["action"] == "nudges_sent"
    assert audit.calls[0]["payload"]["by_rule"] == {"tac_stall": 2}


# ── cooldown / channels / kill switch ──


async def test_cooldown_suppresses_recently_nudged_entities(db_state, factory):
    db_state.rules = [TAC_RULE]
    db_state.slas = dict(TAC_SLAS)
    db_state.cooldown_keys = ["tac_stall|tac:1042"]
    redis = FakeRedis()
    runtime = FakeRuntime({"notifications.governance_space_id": "ROOM-1"})
    engine = make_engine(factory, PermissiveRegistry([]), runtime, redis)
    patch_fetch(engine, {"tac_cases": [tac_row("1042", "sev3", 12),
                                       tac_row("1043", "sev1", 5)]})

    report = await engine.scan_once()

    assert report.findings == 2
    assert report.nudged == 1
    assert report.suppressed_cooldown == 1
    assert "1042" not in redis.xadds[0][1]["markdown"]
    assert [w["k"] for w in db_state.nudge_writes] == ["tac:1043"]


async def test_no_channel_reports_but_does_not_burn_cooldown(db_state, factory):
    db_state.rules = [TAC_RULE]
    db_state.slas = dict(TAC_SLAS)
    redis = FakeRedis()
    audit = FakeAudit()
    engine = make_engine(factory, PermissiveRegistry([]), None, redis, audit)
    patch_fetch(engine, {"tac_cases": [tac_row("1042", "sev3", 12)]})

    report = await engine.scan_once()

    assert report.findings == 1
    assert report.nudged == 0
    assert report.space_posted is False
    assert redis.xadds == []
    assert db_state.nudge_writes == []
    assert audit.calls == []


async def test_dms_batched_per_owner(db_state, factory):
    db_state.rules = [TAC_RULE]
    db_state.slas = dict(TAC_SLAS)
    redis = FakeRedis()
    runtime = FakeRuntime({"notifications.dm_enabled": True})
    engine = make_engine(factory, PermissiveRegistry([]), runtime, redis)
    patch_fetch(engine, {"tac_cases": [tac_row("1042", "sev3", 12),
                                       tac_row("1043", "sev1", 5)]})

    report = await engine.scan_once()

    assert report.space_posted is False
    assert report.dms_sent == 1  # same owner on both rows -> one DM
    ((_, fields),) = redis.xadds
    assert fields["to_person_email"] == "rashid.alfarsi@cisco.com"
    assert fields["markdown"].startswith("## ⏰ Your items need attention\n")
    assert fields["markdown"].count("\n- ") == 2


async def test_kill_switch_short_circuits_before_any_query(db_state, factory):
    db_state.rules = [TAC_RULE]
    runtime = FakeRuntime({"features.nudges_enabled": False})
    engine = make_engine(factory, PermissiveRegistry([]), runtime)

    report = await engine.scan_once()

    assert report.enabled is False
    assert report.findings == 0
    assert db_state.queries == []


# ── fail-open isolation ──


async def test_missing_pilot_table_skips_rule_and_scan_continues(db_state, factory):
    class _Registry(StaticRegistry):
        # empty base registry: get() raises IdentifierError for unknown names
        def get(self, internal_name):  # type: ignore[override]
            if internal_name == "known":
                return make_entry("known", {"id": "BIGINT", "d": "DATE"}, "id")
            return super().get(internal_name)

    db_state.rules = [
        rule_row(name="a_missing", source_table="ghost", threshold_days=0,
                 line_template="{id}", sort=1),
        rule_row(name="b_ok", source_table="known", threshold_days=0,
                 line_template="{id}", sort=2),
    ]
    engine = make_engine(factory, _Registry([]))
    patch_fetch(engine, {"known": [{"id": 1, "d": TODAY - timedelta(days=1)}]})

    report = await engine.scan_once()

    assert report.by_rule == {"b_ok": 1}


async def test_rule_exception_isolated_from_other_rules(db_state, factory):
    db_state.rules = [
        rule_row(name="a_boom", source_table="bad", threshold_days=0,
                 line_template="{id}", sort=1),
        rule_row(name="b_ok", source_table="good", threshold_days=0,
                 line_template="{id}", sort=2),
    ]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch(engine, {"good": [{"id": 1, "d": TODAY - timedelta(days=1)}]},
                fail_tables={"bad"})

    report = await engine.scan_once()

    assert report.by_rule == {"b_ok": 1}


# ── preview isolation ──


async def test_preview_runs_disabled_rules_and_writes_nothing(db_state, factory):
    db_state.rules = [rule_row(
        name="draft", enabled=False, source_table="t", threshold_days=0,
        marker="🟡", owner_column="owner", line_template="item {id}",
    )]
    redis = FakeRedis()
    audit = FakeAudit()
    engine = make_engine(factory, PermissiveRegistry([]), None, redis, audit)
    patch_fetch(engine, {"t": [
        {"id": 3, "owner": "sara@cisco.com", "d": TODAY - timedelta(days=4)},
    ]})

    found = await engine.preview("draft")

    assert found == [{
        "rule": "draft",
        "entity_key": "draft:3",
        "line": "🟡 item 3",
        "owner_email": "sara@cisco.com",
        "escalation": False,
        "days": 4,
    }]
    # no delivery, no cooldown, no nudge_log, no audit
    assert redis.xadds == []
    assert audit.calls == []
    assert db_state.nudge_writes == []
    assert not any("nudge_log" in q for q in db_state.queries)


async def test_preview_unknown_rule_raises_keyerror(db_state, factory):
    engine = make_engine(factory, PermissiveRegistry([]))
    with pytest.raises(KeyError):
        await engine.preview("does_not_exist")


# ── misc model semantics ──


async def test_entity_prefix_defaults_to_rule_name(db_state, factory):
    db_state.rules = [rule_row(name="myrule", source_table="t", threshold_days=0,
                               entity_prefix=None, line_template="{id}")]
    engine = make_engine(factory, PermissiveRegistry([]))
    patch_fetch(engine, {"t": [{"id": 42, "d": TODAY - timedelta(days=1)}]})
    found = await engine.preview("myrule")
    assert found[0]["entity_key"] == "myrule:42"


async def test_jsonb_fields_accepted_as_strings(db_state, factory):
    db_state.rules = [rule_row(
        name="r1", source_table="t", threshold_days=0, severity_column="sev",
        filters=json.dumps([{"column": "sev", "op": "eq", "value": "hot"}]),
        escalate_values=json.dumps(["hot"]),
        line_template="{id}",
    )]
    engine = make_engine(factory, PermissiveRegistry([]))
    captured: list = []
    patch_fetch(engine, {"t": [
        {"id": 1, "sev": "hot", "d": TODAY - timedelta(days=1)},
    ]}, captured)
    found = await engine.preview("r1")
    assert found[0]["escalation"] is True
    assert captured[0].filters[0].model_dump() == {
        "column": "sev", "op": "eq", "value": "hot"
    }


async def test_registry_refreshed_once_per_scan(db_state, factory):
    db_state.rules = [rule_row(name="a", source_table="t", threshold_days=0,
                               line_template="{id}", sort=1),
                      rule_row(name="b", source_table="t", threshold_days=0,
                               line_template="{id}", sort=2)]
    registry = PermissiveRegistry([])
    engine = make_engine(factory, registry)
    patch_fetch(engine, {"t": []})
    await engine.scan_once()
    assert registry.refreshes == 1


# ── end-to-end through the REAL secure_query build_select (incl. not_in) ──


async def test_executor_drives_real_build_select_with_not_in(db_state, factory):
    entry = make_entry(
        "tac_cases",
        {
            "case_id": "TEXT", "severity": "TEXT", "title": "TEXT",
            "account_name": "TEXT", "owner_email": "TEXT",
            "last_update_date": "DATE", "status": "TEXT",
        },
        pk="case_id",
    )
    db_state.rules = [TAC_RULE]
    db_state.slas = dict(TAC_SLAS)
    db_state.select_rows = [tac_row("1042", "sev3", 12)]
    engine = make_engine(factory, StaticRegistry([entry]))  # no patched seam

    found = await engine.preview("tac_stall")

    assert found[0]["line"] == old_tac_line(db_state.select_rows[0], 7, 12)
    (stmt,) = db_state.select_stmts
    sql = str(stmt)
    assert "NOT IN" in sql                       # the new not_in op, compiled
    assert "last_update_date IS NOT NULL" in sql
    assert "data.tac_cases" in sql


async def test_unknown_filter_column_is_identifier_skip_in_scan(db_state, factory):
    entry = make_entry("t", {"id": "BIGINT", "d": "DATE"}, pk="id")
    db_state.rules = [rule_row(
        name="bad_col", source_table="t", threshold_days=0,
        filters=[{"column": "ghost", "op": "eq", "value": 1}],
        line_template="{id}",
    )]
    engine = make_engine(factory, StaticRegistry([entry]))

    report = await engine.scan_once()

    assert report.findings == 0
    assert report.by_rule == {}
