"""daily_brief: one deterministic server-side gather of the SE's day.

Composes the Daily Brief from governed reads (every data.* access goes through
secure_query — the hard rule holds; this module only *constructs* the same
validated inputs the LLM would) plus the persistent Daily Brief dashboard's
signed URL. The LLM narrates the returned structure instead of orchestrating
six queries under a token budget — deterministic numbers, demo-safe, and a
real product feature.

Scoping model:
  - funnel commit/upside tiles: TEAM-wide for the configured quarter
    (`brief.quarter`), non-closed stages only.
  - internal funnel tile: TEAM-wide, status='active'.
  - open activities: the ACTOR's open Engine-5 event captures (follow-up not
    converted/dropped), soonest deadline first.
  - TAC attention: the ACTOR's non-resolved cases, each annotated with why it
    needs attention (P1, >90 days open, escalated) and hour-scale ages from
    severity_since / status_since.
  - deals at risk: funnel rows with risk_flag=true (curated columns).
  - while you were gone: ready demos added / news published within
    `brief.wywg_window_days` days, plus events still in preparation.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from se_engine.config import get_settings
from se_engine.secure_query import AggregateInput, Metric, QueryTableInput
from se_engine.secure_query.builders import build_aggregate, build_select
from se_engine.secure_query.builders import run as run_query
from se_engine.tokens import make_dashboard_url
from ._shared import (
    OPEN_CAPTURE_STATUSES as _OPEN_CAPTURE_STATUSES,
    OPEN_CASE_STATUSES as _OPEN_CASE_STATUSES,
    OPEN_STAGES as _OPEN_STAGES,
    SEVERITY_DISPLAY,
    STATUS_DISPLAY,
    days_ago as _days_ago,
    hours_ago as _hours_ago,
    setting_or_default as _setting,
)
from .registry import ActionContext, ActionMeta, register_action

log = structlog.get_logger(__name__)

# List caps: high enough that len(list) == the true count at any realistic
# team scale (the dashboard tile counts the same filters uncapped — the brief
# must never contradict it), low enough to bound a pathological table.
_LIST_LIMIT = 200


class DailyBriefInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BriefDeal(BaseModel):
    deal_id: str
    opportunity_name: str | None = None
    account_name: str | None = None
    forecast_category: str | None = None
    amount_usd: float | None = None
    risk_reason: str | None = None


class BriefCapture(BaseModel):
    capture_id: int
    title: str
    account_name: str | None = None
    sav_id: str | None = None
    event_name: str | None = None
    next_step: str | None = None
    due_date: str | None = None
    days_to_due: int | None = None
    status: str


class BriefTacCase(BaseModel):
    case_id: str
    account_name: str | None = None
    title: str
    severity: str
    severity_display: str
    status: str
    status_display: str
    opened_days_ago: int | None = None
    hours_since_severity_change: int | None = None
    hours_since_status_change: int | None = None
    escalated: bool = False
    next_action: str | None = None
    linked_deal: BriefDeal | None = None
    notes: str | None = None
    attention_reasons: list[str] = []


class BriefItem(BaseModel):
    id: str
    title: str
    url: str | None = None
    date: str | None = None
    extra: str | None = None


class DailyBriefOutput(BaseModel):
    quarter: str
    commit_usd: float
    upside_usd: float
    internal_active_usd: float
    open_activities_count: int
    open_activities: list[BriefCapture]
    tac_attention: list[BriefTacCase]
    deals_at_risk: list[BriefDeal]
    new_ready_demos: list[BriefItem]
    news_published: list[BriefItem]
    events_in_preparation: list[BriefItem]
    wywg_window_days: int
    dashboard_url: str | None = None


_DEAL_COLUMNS = [
    "deal_id", "opportunity_name", "account_name",
    "forecast_category", "amount_usd", "risk_reason",
]


def _brief_deal(row: dict[str, Any]) -> BriefDeal:
    return BriefDeal(
        deal_id=row["deal_id"],
        opportunity_name=row.get("opportunity_name"),
        account_name=row.get("account_name"),
        forecast_category=row.get("forecast_category"),
        amount_usd=float(row["amount_usd"]) if row.get("amount_usd") is not None else None,
        risk_reason=row.get("risk_reason"),
    )


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


async def _rows(db: Any, ctx: ActionContext, q: QueryTableInput) -> list[dict[str, Any]]:
    stmt = build_select(q, ctx.table_registry)
    return await run_query(db, stmt)


@register_action(
    ActionMeta(
        name="daily_brief",
        description=(
            "Build the SE's daily brief in one call: team commit/upside for the "
            "current quarter and internal-funnel totals, the caller's open "
            "activities (event follow-ups) with deadlines, their TAC cases "
            "needing attention (with P1..P4 display severities and hour-scale "
            "ages), deals flagged at risk with reasons, what's new since they "
            "were last here (ready demos, news, events in preparation), and "
            "the Daily Brief dashboard URL. Call this FIRST for any 'brief', "
            "'daily brief', 'catch me up', or 'where do we stand' request, "
            "then narrate the returned facts — do not re-query them."
        ),
        permission_template="table:*:read",
        input_model=DailyBriefInput,
        output_model=DailyBriefOutput,
    )
)
async def daily_brief_handler(
    ctx: ActionContext, input: DailyBriefInput
) -> DailyBriefOutput:
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)

    now = datetime.now(timezone.utc)
    today = now.date()
    quarter = str(await _setting(ctx.runtime, "brief.quarter", "FY26Q4"))
    window_days = int(await _setting(ctx.runtime, "brief.wywg_window_days", 3))
    dash_title = str(await _setting(ctx.runtime, "brief.dashboard_title", "Daily Brief"))
    window_start = date.fromordinal(today.toordinal() - window_days).isoformat()

    funnel_agg = build_aggregate(
        AggregateInput(
            table="funnel",
            group_by=["forecast_category"],
            metrics=[Metric(column="amount_usd", agg="sum", alias="total_usd")],
            filters=[
                {"column": "fiscal_quarter", "op": "eq", "value": quarter},
                {"column": "stage", "op": "in", "value": _OPEN_STAGES},
            ],
        ),
        ctx.table_registry,
    )
    internal_agg = build_aggregate(
        AggregateInput(
            table="internal_funnel",
            metrics=[Metric(column="est_amount_usd", agg="sum", alias="total_usd")],
            filters=[{"column": "status", "op": "eq", "value": "active"}],
        ),
        ctx.table_registry,
    )

    # All reads share ONE session — a brief is ~10 governed queries; one pool
    # checkout, not ten.
    async with ctx.session_factory() as db:
        funnel_rows = await run_query(db, funnel_agg)
        internal_rows = await run_query(db, internal_agg)

        captures = await _rows(
            db, ctx,
            QueryTableInput(
                table="event_captures",
                filters=[
                    {"column": "owning_se_email", "op": "eq", "value": ctx.actor_email},
                    {
                        "column": "follow_up_status",
                        "op": "in",
                        "value": _OPEN_CAPTURE_STATUSES,
                    },
                ],
                sort=[{"column": "next_step_due", "dir": "asc"}],
                limit=_LIST_LIMIT,
            ),
        )
        event_ids = sorted({c["event_id"] for c in captures if c.get("event_id")})
        event_names: dict[str, str] = {}
        if event_ids:
            for e in await _rows(
                db, ctx,
                QueryTableInput(
                    table="events",
                    filters=[{"column": "event_id", "op": "in", "value": event_ids}],
                    select=["event_id", "event_name"],
                    limit=_LIST_LIMIT,
                ),
            ):
                event_names[e["event_id"]] = e["event_name"]

        cases = await _rows(
            db, ctx,
            QueryTableInput(
                table="tac_cases",
                filters=[
                    {"column": "owner_email", "op": "eq", "value": ctx.actor_email},
                    {"column": "status", "op": "in", "value": _OPEN_CASE_STATUSES},
                ],
                sort=[{"column": "opened_date", "dir": "asc"}],
                limit=_LIST_LIMIT,
            ),
        )
        linked_ids = sorted({c["deal_id"] for c in cases if c.get("deal_id")})
        linked_deals: dict[str, dict[str, Any]] = {}
        if linked_ids:
            for r in await _rows(
                db, ctx,
                QueryTableInput(
                    table="funnel",
                    filters=[{"column": "deal_id", "op": "in", "value": linked_ids}],
                    select=_DEAL_COLUMNS,
                    limit=_LIST_LIMIT,
                ),
            ):
                linked_deals[r["deal_id"]] = r

        risk_rows = await _rows(
            db, ctx,
            QueryTableInput(
                table="funnel",
                filters=[{"column": "risk_flag", "op": "eq", "value": True}],
                select=_DEAL_COLUMNS,
                limit=_LIST_LIMIT,
            ),
        )

        demo_rows = await _rows(
            db, ctx,
            QueryTableInput(
                table="assets",
                filters=[
                    {"column": "readiness", "op": "eq", "value": "ready"},
                    {"column": "added_date", "op": "gte", "value": window_start},
                ],
                select=["asset_id", "title", "location_url", "added_date"],
                sort=[{"column": "added_date", "dir": "desc"}],
                limit=10,
            ),
        )
        news_rows = await _rows(
            db, ctx,
            QueryTableInput(
                table="publications",
                filters=[{"column": "publish_date", "op": "gte", "value": window_start}],
                select=["publication_id", "title", "url", "publish_date", "channel"],
                sort=[{"column": "publish_date", "dir": "desc"}],
                limit=10,
            ),
        )
        prep_rows = await _rows(
            db, ctx,
            QueryTableInput(
                table="events",
                filters=[
                    {"column": "status", "op": "in", "value": ["planned", "confirmed"]}
                ],
                select=["event_id", "event_name", "start_date", "status"],
                sort=[{"column": "start_date", "dir": "asc"}],
                limit=10,
            ),
        )

        # The persistent Daily Brief dashboard's signed URL (app.* lookup).
        dash = (
            await db.execute(
                text(
                    """
                    SELECT id::text AS id
                    FROM app.dashboards
                    WHERE title = :title
                    ORDER BY (visibility = 'public') DESC, created_at DESC
                    LIMIT 1
                    """
                ),
                {"title": dash_title},
            )
        ).first()

    open_activities = [
        BriefCapture(
            capture_id=int(c["capture_id"]),
            title=c.get("interest_summary") or "(no summary)",
            account_name=c.get("account_name"),
            sav_id=c.get("sav_id"),
            event_name=event_names.get(c.get("event_id") or ""),
            next_step=c.get("next_step"),
            due_date=_iso(c.get("next_step_due")),
            days_to_due=(
                -d if (d := _days_ago(c.get("next_step_due"), today)) is not None else None
            ),
            status=c.get("follow_up_status") or "new",
        )
        for c in captures
    ]

    tac_attention: list[BriefTacCase] = []
    for c in cases:
        opened_days = _days_ago(c.get("opened_date"), today)
        reasons: list[str] = []
        if c.get("severity") == "sev1":
            reasons.append("P1 severity")
        if opened_days is not None and opened_days > 90:
            reasons.append(f"open {opened_days} days")
        if c.get("escalated"):
            reasons.append("escalated")
        linked = linked_deals.get(c.get("deal_id") or "")
        tac_attention.append(
            BriefTacCase(
                case_id=str(c["case_id"]),
                account_name=c.get("account_name"),
                title=c.get("title") or "",
                severity=c.get("severity") or "",
                severity_display=SEVERITY_DISPLAY.get(
                    c.get("severity") or "", c.get("severity") or ""
                ),
                status=c.get("status") or "",
                status_display=STATUS_DISPLAY.get(
                    c.get("status") or "", c.get("status") or ""
                ),
                opened_days_ago=opened_days,
                hours_since_severity_change=_hours_ago(c.get("severity_since"), now),
                hours_since_status_change=_hours_ago(c.get("status_since"), now),
                escalated=bool(c.get("escalated")),
                next_action=c.get("next_action"),
                linked_deal=_brief_deal(linked) if linked else None,
                notes=c.get("notes"),
                attention_reasons=reasons,
            )
        )

    dashboard_url: str | None = None
    if dash is not None:
        dashboard_url = make_dashboard_url(
            get_settings(), dashboard_id=dash.id, owner_user_id=ctx.actor_user_id
        )

    by_cat = {r["forecast_category"]: float(r["total_usd"] or 0) for r in funnel_rows}
    internal_total = float(internal_rows[0]["total_usd"] or 0) if internal_rows else 0.0

    return DailyBriefOutput(
        quarter=quarter,
        commit_usd=by_cat.get("commit", 0.0),
        upside_usd=by_cat.get("upside", 0.0),
        internal_active_usd=internal_total,
        open_activities_count=len(open_activities),
        open_activities=open_activities,
        tac_attention=tac_attention,
        deals_at_risk=[_brief_deal(r) for r in risk_rows],
        new_ready_demos=[
            BriefItem(
                id=r["asset_id"], title=r["title"], url=r.get("location_url"),
                date=_iso(r.get("added_date")),
            )
            for r in demo_rows
        ],
        news_published=[
            BriefItem(
                id=str(r["publication_id"]), title=r["title"], url=r.get("url"),
                date=_iso(r.get("publish_date")), extra=r.get("channel"),
            )
            for r in news_rows
        ],
        events_in_preparation=[
            BriefItem(
                id=r["event_id"], title=r["event_name"],
                date=_iso(r.get("start_date")), extra=r.get("status"),
            )
            for r in prep_rows
        ],
        wywg_window_days=window_days,
        dashboard_url=dashboard_url,
    )
