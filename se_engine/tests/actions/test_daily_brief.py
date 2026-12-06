"""daily_brief (Daily Brief demo): one deterministic gather of the SE's day.

The governed-read seams are faked at the module boundary — ``build_aggregate``
returns a table-keyed sentinel, ``run_query`` answers it from canned rows, and
``_rows`` routes on the ``QueryTableInput`` the handler constructed, so the
tests can assert the exact filters (actor scoping, quarter, wywg window)
without a DB. The only statement that reaches the fake session is the raw
dashboard lookup; ``Settings`` is stubbed so that leg is hermetic too.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

import se_engine.actions.daily_brief as db_mod
from se_engine.actions.daily_brief import (
    _OPEN_CAPTURE_STATUSES,
    _OPEN_CASE_STATUSES,
    _OPEN_STAGES,
    DailyBriefInput,
    daily_brief_handler,
)
from se_engine.secure_query import AggregateInput, QueryTableInput
from se_engine.tokens import verify_token


def _route(q: QueryTableInput) -> str:
    """Name the handler's list reads by table + first filter (funnel and
    events are each read twice for different purposes)."""
    if q.table == "events":
        return "event_names" if q.filters[0].column == "event_id" else "events_prep"
    if q.table == "funnel":
        return "linked_deals" if q.filters[0].column == "deal_id" else "deals_at_risk"
    assert q.table in ("event_captures", "tac_cases", "assets", "publications")
    return q.table


class _Result:
    def __init__(self, first_row: Any = None) -> None:
        self._first = first_row

    def first(self) -> Any:
        return self._first


class FakeSession:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        # Only the raw dashboard lookup reaches the session: aggregates go
        # through the patched run_query, list reads through the patched _rows.
        self.state["dash_params"].append(params)
        return _Result(self.state["dash_row"])


class FakeRegistry:
    def __init__(self) -> None:
        self.refreshes = 0

    async def refresh(self, db: Any) -> None:
        self.refreshes += 1


class DictRuntime:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    async def get(self, key: str) -> Any:
        return self.values.get(key)


class BoomRuntime:
    async def get(self, key: str) -> Any:
        raise RuntimeError("settings store down")


class Ctx:
    """Minimal ActionContext stand-in (handler touches these fields only)."""

    actor_email = "rashid.alfarsi@cisco.com"
    actor_user_id = 7
    request_id = "req-brief-1"
    writeback_maxlen = 10_000
    audit_service = "ai-engine"

    def __init__(self, state: dict[str, Any], runtime: Any = None) -> None:
        self.session_factory = lambda: FakeSession(state)
        self.table_registry = FakeRegistry()
        self.runtime = runtime


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "agg_inputs": [],
        "row_queries": [],
        "rows": {
            "funnel_agg": [],
            "internal_agg": [],
            "event_captures": [],
            "event_names": [],
            "tac_cases": [],
            "linked_deals": [],
            "deals_at_risk": [],
            "assets": [],
            "publications": [],
            "events_prep": [],
        },
        "dash_row": None,
        "dash_params": [],
        "secret": "",
    }

    def fake_build_aggregate(input: AggregateInput, registry: Any) -> tuple[str, str]:
        state["agg_inputs"].append(input)
        return ("agg", input.table)

    async def fake_run_query(db: Any, stmt: Any) -> list[dict[str, Any]]:
        assert stmt[0] == "agg"
        return state["rows"]["funnel_agg" if stmt[1] == "funnel" else "internal_agg"]

    async def fake_rows(db: Any, ctx: Any, q: QueryTableInput) -> list[dict[str, Any]]:
        state["row_queries"].append(q)
        return state["rows"][_route(q)]

    class FakeSettings:
        DASHBOARD_BASE_URL = "http://dash.local/"

        def __init__(self) -> None:
            self.DASHBOARD_URL_SECRET = state["secret"]

    monkeypatch.setattr(db_mod, "build_aggregate", fake_build_aggregate)
    monkeypatch.setattr(db_mod, "run_query", fake_run_query)
    monkeypatch.setattr(db_mod, "_rows", fake_rows)
    monkeypatch.setattr(db_mod, "get_settings", lambda: FakeSettings())
    return state


def _query_for(state: dict[str, Any], route: str) -> QueryTableInput:
    for q in state["row_queries"]:
        if _route(q) == route:
            return q
    raise AssertionError(f"no query captured for {route}")


# ── tiles: team-wide funnel commit/upside + internal sum ─────────────────────


async def test_tile_math_from_grouped_rows(patched: dict[str, Any]) -> None:
    patched["rows"]["funnel_agg"] = [
        {"forecast_category": "commit", "total_usd": Decimal("1250000")},
        {"forecast_category": "upside", "total_usd": 300000},
        {"forecast_category": "pipeline", "total_usd": 75000},  # not a tile
        {"forecast_category": "omitted", "total_usd": None},  # NULL sum → 0.0
    ]
    patched["rows"]["internal_agg"] = [{"total_usd": Decimal("42000.50")}]
    ctx = Ctx(patched)
    out = await daily_brief_handler(ctx, DailyBriefInput())

    assert out.commit_usd == 1250000.0
    assert out.upside_usd == 300000.0
    assert out.internal_active_usd == 42000.50
    assert ctx.table_registry.refreshes == 1

    # Both tiles are TEAM-wide (no actor filter): the funnel tile scopes on
    # quarter + open stages, the internal tile on status='active' only.
    funnel_in, internal_in = patched["agg_inputs"]
    assert funnel_in.table == "funnel"
    assert funnel_in.group_by == ["forecast_category"]
    assert [(m.column, m.agg, m.alias) for m in funnel_in.metrics] == [
        ("amount_usd", "sum", "total_usd")
    ]
    assert [(f.column, f.op, f.value) for f in funnel_in.filters] == [
        ("fiscal_quarter", "eq", "FY26Q4"),
        ("stage", "in", _OPEN_STAGES),
    ]
    assert internal_in.table == "internal_funnel"
    assert internal_in.group_by == []
    assert [(f.column, f.op, f.value) for f in internal_in.filters] == [
        ("status", "eq", "active")
    ]


# ── runtime settings: defaults + fail-open ───────────────────────────────────


async def test_runtime_none_uses_defaults(patched: dict[str, Any]) -> None:
    out = await daily_brief_handler(Ctx(patched, runtime=None), DailyBriefInput())
    assert out.quarter == "FY26Q4"
    assert out.wywg_window_days == 3
    assert out.internal_active_usd == 0.0  # no internal rows at all
    assert out.open_activities_count == 0
    assert out.dashboard_url is None  # no dashboard row registered


async def test_broken_settings_store_fails_open_to_defaults(
    patched: dict[str, Any],
) -> None:
    out = await daily_brief_handler(Ctx(patched, runtime=BoomRuntime()), DailyBriefInput())
    assert out.quarter == "FY26Q4"
    assert out.wywg_window_days == 3


async def test_runtime_values_scope_quarter_and_window(patched: dict[str, Any]) -> None:
    runtime = DictRuntime({"brief.quarter": "FY27Q1", "brief.wywg_window_days": 7})
    out = await daily_brief_handler(Ctx(patched, runtime=runtime), DailyBriefInput())
    assert out.quarter == "FY27Q1"
    assert out.wywg_window_days == 7
    # The funnel tile follows the configured quarter…
    assert patched["agg_inputs"][0].filters[0].value == "FY27Q1"
    # …and the wywg reads follow the configured window.
    today = datetime.now(timezone.utc).date()
    window_start = date.fromordinal(today.toordinal() - 7).isoformat()
    assert [(f.column, f.op, f.value) for f in _query_for(patched, "assets").filters] == [
        ("readiness", "eq", "ready"),
        ("added_date", "gte", window_start),
    ]
    assert [
        (f.column, f.op, f.value) for f in _query_for(patched, "publications").filters
    ] == [("publish_date", "gte", window_start)]


# ── actor scoping ────────────────────────────────────────────────────────────


async def test_actor_scoping_on_captures_and_cases(patched: dict[str, Any]) -> None:
    await daily_brief_handler(Ctx(patched), DailyBriefInput())

    cap_q = _query_for(patched, "event_captures")
    assert [(f.column, f.op, f.value) for f in cap_q.filters] == [
        ("owning_se_email", "eq", Ctx.actor_email),
        ("follow_up_status", "in", _OPEN_CAPTURE_STATUSES),
    ]
    assert [(s.column, s.dir) for s in cap_q.sort] == [("next_step_due", "asc")]

    case_q = _query_for(patched, "tac_cases")
    assert [(f.column, f.op, f.value) for f in case_q.filters] == [
        ("owner_email", "eq", Ctx.actor_email),
        ("status", "in", _OPEN_CASE_STATUSES),
    ]


# ── open activities: event-name join + due-date math ─────────────────────────


async def test_open_activities_event_join_and_due_math(patched: dict[str, Any]) -> None:
    today = datetime.now(timezone.utc).date()
    patched["rows"]["event_captures"] = [
        {
            "capture_id": 11,
            "interest_summary": "SD-WAN PoV",
            "account_name": "Alpha Bank",
            "sav_id": "SAV-1",
            "event_id": "EVT-9",
            "next_step": "Schedule workshop",
            "next_step_due": today + timedelta(days=2),
            "follow_up_status": "contacted",
        },
        {
            "capture_id": 12,
            "interest_summary": None,
            "account_name": None,
            "sav_id": None,
            "event_id": None,
            "next_step": None,
            "next_step_due": None,
            "follow_up_status": None,
        },
    ]
    patched["rows"]["event_names"] = [{"event_id": "EVT-9", "event_name": "Cisco Connect"}]

    out = await daily_brief_handler(Ctx(patched), DailyBriefInput())
    assert out.open_activities_count == 2
    a, b = out.open_activities
    assert a.capture_id == 11
    assert a.event_name == "Cisco Connect"
    assert a.due_date == (today + timedelta(days=2)).isoformat()
    assert a.days_to_due == 2  # due IN two days (positive = future)
    assert b.title == "(no summary)"
    assert b.status == "new"
    assert b.days_to_due is None and b.event_name is None

    # The names lookup asked only for the captures' event ids.
    names_q = _query_for(patched, "event_names")
    assert [(f.column, f.op, f.value) for f in names_q.filters] == [
        ("event_id", "in", ["EVT-9"])
    ]


# ── TAC attention: display mapping, hour ages, reasons, linked deal ──────────


async def test_tac_display_hours_and_attention_reasons(patched: dict[str, Any]) -> None:
    now = datetime.now(timezone.utc)
    today = now.date()
    patched["rows"]["tac_cases"] = [
        {
            "case_id": "699000111",
            "account_name": "Alpha Bank",
            "title": "N9K crash loop",
            "severity": "sev1",
            "status": "pending_cisco",
            # tz-aware datetime AND ISO string must both yield hour ages
            "severity_since": now - timedelta(hours=5, minutes=2),
            "status_since": (now - timedelta(hours=2, minutes=2)).isoformat(),
            "opened_date": today - timedelta(days=100),
            "escalated": False,
            "deal_id": "D-77",
            "next_action": "Awaiting RCA",
            "notes": "exec visibility",
        },
        {
            "case_id": "699000222",
            "account_name": None,
            "title": "Firmware query",
            "severity": "sev3",
            "status": "escalated",
            "severity_since": None,
            "status_since": None,
            "opened_date": today - timedelta(days=10),
            "escalated": True,
            "deal_id": None,
            "next_action": None,
            "notes": None,
        },
    ]
    patched["rows"]["linked_deals"] = [
        {
            "deal_id": "D-77",
            "opportunity_name": "Alpha DC refresh",
            "account_name": "Alpha Bank",
            "forecast_category": "commit",
            "amount_usd": Decimal("500000"),
            "risk_reason": None,
        }
    ]

    out = await daily_brief_handler(Ctx(patched), DailyBriefInput())
    p1, esc = out.tac_attention

    assert (p1.severity_display, p1.status_display) == ("P1", "Cisco Pending")
    assert p1.hours_since_severity_change == 5
    assert p1.hours_since_status_change == 2
    assert p1.opened_days_ago == 100
    assert p1.attention_reasons == ["P1 severity", "open 100 days"]
    assert p1.linked_deal is not None
    assert p1.linked_deal.deal_id == "D-77"
    assert p1.linked_deal.amount_usd == 500000.0

    assert (esc.severity_display, esc.status_display) == ("P3", "Escalated")
    assert esc.escalated is True
    assert esc.attention_reasons == ["escalated"]
    assert esc.hours_since_severity_change is None
    assert esc.linked_deal is None

    # The linked-deal lookup asked only for the referenced deal ids.
    deals_q = _query_for(patched, "linked_deals")
    assert [(f.column, f.op, f.value) for f in deals_q.filters] == [
        ("deal_id", "in", ["D-77"])
    ]


# ── deals at risk + while-you-were-gone lists ────────────────────────────────


async def test_deals_at_risk_and_wywg_lists(patched: dict[str, Any]) -> None:
    today = datetime.now(timezone.utc).date()
    patched["rows"]["deals_at_risk"] = [
        {
            "deal_id": "D-9",
            "opportunity_name": "Beta campus",
            "account_name": "Beta Retail",
            "forecast_category": "upside",
            "amount_usd": 120000,
            "risk_reason": "stalled 30 days",
        }
    ]
    patched["rows"]["assets"] = [
        {
            "asset_id": "AST-4",
            "title": "EVPN fabric demo",
            "location_url": "https://dcloud.example/evpn",
            "added_date": today - timedelta(days=1),
        }
    ]
    patched["rows"]["publications"] = [
        {
            "publication_id": 3,
            "title": "SONiC wins",
            "url": "https://news.example/sonic",
            "publish_date": today,
            "channel": "blog",
        }
    ]
    patched["rows"]["events_prep"] = [
        {
            "event_id": "EVT-2",
            "event_name": "GITEX 2026",
            "start_date": today + timedelta(days=30),
            "status": "planned",
        }
    ]

    out = await daily_brief_handler(Ctx(patched), DailyBriefInput())

    assert [d.deal_id for d in out.deals_at_risk] == ["D-9"]
    assert out.deals_at_risk[0].amount_usd == 120000.0
    assert out.deals_at_risk[0].risk_reason == "stalled 30 days"
    risk_q = _query_for(patched, "deals_at_risk")
    assert [(f.column, f.op, f.value) for f in risk_q.filters] == [
        ("risk_flag", "eq", True)
    ]

    demo = out.new_ready_demos[0]
    assert (demo.id, demo.title, demo.url) == (
        "AST-4", "EVPN fabric demo", "https://dcloud.example/evpn",
    )
    assert demo.date == (today - timedelta(days=1)).isoformat()

    news = out.news_published[0]
    assert (news.id, news.url, news.extra) == ("3", "https://news.example/sonic", "blog")
    assert news.date == today.isoformat()

    prep = out.events_in_preparation[0]
    assert (prep.id, prep.title, prep.extra) == ("EVT-2", "GITEX 2026", "planned")
    assert prep.date == (today + timedelta(days=30)).isoformat()
    prep_q = _query_for(patched, "events_prep")
    assert [(f.column, f.op, f.value) for f in prep_q.filters] == [
        ("status", "in", ["planned", "confirmed"])
    ]


# ── dashboard URL ────────────────────────────────────────────────────────────


async def test_dashboard_url_none_without_row_or_secret(patched: dict[str, Any]) -> None:
    # No dashboard row → no URL, even with a signing secret configured.
    patched["secret"] = "s3cret"
    patched["dash_row"] = None
    out = await daily_brief_handler(Ctx(patched), DailyBriefInput())
    assert out.dashboard_url is None

    # A row but no signing secret → still no URL (never an unsigned link).
    patched["secret"] = ""
    patched["dash_row"] = SimpleNamespace(id="dash-1")
    out = await daily_brief_handler(Ctx(patched), DailyBriefInput())
    assert out.dashboard_url is None


async def test_dashboard_url_signed_for_the_actor(patched: dict[str, Any]) -> None:
    patched["secret"] = "s3cret"
    patched["dash_row"] = SimpleNamespace(id="dash-1")
    out = await daily_brief_handler(Ctx(patched), DailyBriefInput())

    assert out.dashboard_url is not None
    base, _, token = out.dashboard_url.partition("?t=")
    assert base == "http://dash.local/dash/dash-1"
    claims = verify_token(
        "s3cret", token, expected_dashboard_id="dash-1", max_age_seconds=60
    )
    assert claims["owner_user_id"] == Ctx.actor_user_id
    # The lookup used the (default) configured dashboard title.
    assert patched["dash_params"][-1] == {"title": "Daily Brief"}
