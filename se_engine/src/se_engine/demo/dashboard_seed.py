"""The Daily Brief dashboard: spec builder + idempotent seeder.

The spec is created THROUGH the create_dashboard action (dispatch), so every
block query is secure_query-validated and the creation is audited exactly like
a chat-created dashboard. The owner/actor must hold dashboard:public:create
(the pilot's se_manager — the brief's URL works for everyone because the
dashboard is public).

Design notes (dataviz method):
  - deadline-proximity colors on the timeline are STATUS colors (critical /
    warning / good — #d03b3b / #fab219 / #0ca30c, validated trio); identity is
    carried by the y-axis labels and tooltips, never by color alone.
  - metric tiles use format="compact" (1.6M, not 1,600,000).
  - the timeline is a raw Vega-Lite fragment (bar + x/x2 + a now()-based
    calculate transform), so its colors are genuinely "as of today" on every
    render — the one truly live-relative element of the dashboard.
"""

from __future__ import annotations

from typing import Any

import structlog
from sqlalchemy import text

from se_engine.actions import ActionContext, dispatch
from se_engine.actions._shared import (
    OPEN_CAPTURE_STATUSES as _OPEN_CAPTURE_STATUSES,
    OPEN_CASE_STATUSES as _OPEN_CASE_STATUSES,
    OPEN_STAGES as _OPEN_STAGES,
)
from se_engine.audit import write_audit_event
from se_engine.config import get_settings
from se_engine.tokens import make_dashboard_url

log = structlog.get_logger(__name__)
# Status trio (skill-validated): <7 days → critical, 7-21 → warning, else good.
_DEADLINE_COLORS = ["#d03b3b", "#fab219", "#0ca30c"]


def build_daily_brief_spec(
    *, quarter: str = "FY26Q4", se_email: str = "ghajjar@cisco.com"
) -> dict[str, Any]:
    """The CreateDashboardInput dict for the Daily Brief dashboard."""

    def agg(table: str, **kw: Any) -> dict[str, Any]:
        return {"table": table, **kw}

    quarter_open_filters = [
        {"column": "fiscal_quarter", "op": "eq", "value": quarter},
        {"column": "stage", "op": "in", "value": _OPEN_STAGES},
    ]

    timeline_query = {
        "table": "event_captures",
        "filters": [
            {"column": "owning_se_email", "op": "eq", "value": se_email},
            {"column": "follow_up_status", "op": "in", "value": _OPEN_CAPTURE_STATUSES},
        ],
        "select": ["interest_summary", "captured_date", "next_step_due"],
        "sort": [{"column": "next_step_due", "dir": "asc"}],
        "limit": 10,
    }
    timeline_vega = {
        "mark": {"type": "bar", "cornerRadius": 3},
        "transform": [
            {
                "calculate": "(toDate(datum.next_step_due) - now()) / 86400000",
                "as": "days_left",
            }
        ],
        "encoding": {
            "y": {
                "field": "interest_summary",
                "type": "nominal",
                "title": None,
                "sort": {"field": "next_step_due"},
            },
            "x": {"field": "captured_date", "type": "temporal", "title": None},
            "x2": {"field": "next_step_due"},
            "color": {
                "field": "days_left",
                "type": "quantitative",
                "scale": {
                    "type": "threshold",
                    "domain": [7, 21],
                    "range": _DEADLINE_COLORS,
                },
                "legend": None,
            },
            "tooltip": [
                {"field": "interest_summary", "title": "Activity"},
                {"field": "next_step_due", "type": "temporal", "title": "Deadline"},
                {
                    "field": "days_left",
                    "type": "quantitative",
                    "title": "Days left",
                    "format": ".0f",
                },
            ],
        },
    }

    return {
        "title": "Daily Brief",
        "description": (
            "The SE's day at a glance: quarter commit/upside, internal funnel, "
            "open activities with deadlines, TAC attention, deals at risk, and "
            "what's new. Linked by the bot's daily_brief action."
        ),
        "visibility": "public",
        "persistent": True,
        "rows": [
            {
                "blocks": [
                    {
                        "type": "metric",
                        "title": "SFDC Commit (quarter)",
                        "metric_spec": {
                            "query": agg(
                                "funnel",
                                metrics=[{"column": "amount_usd", "agg": "sum", "alias": "total_usd"}],
                                filters=[
                                    *quarter_open_filters,
                                    {"column": "forecast_category", "op": "eq", "value": "commit"},
                                ],
                            ),
                            "value_column": "total_usd",
                            "label": "SFDC Commit (quarter)",
                            "unit": "USD",
                            "format": "compact",
                        },
                    },
                    {
                        "type": "metric",
                        "title": "SFDC Upside (quarter)",
                        "metric_spec": {
                            "query": agg(
                                "funnel",
                                metrics=[{"column": "amount_usd", "agg": "sum", "alias": "total_usd"}],
                                filters=[
                                    *quarter_open_filters,
                                    {"column": "forecast_category", "op": "eq", "value": "upside"},
                                ],
                            ),
                            "value_column": "total_usd",
                            "label": "SFDC Upside (quarter)",
                            "unit": "USD",
                            "format": "compact",
                        },
                    },
                    {
                        "type": "metric",
                        "title": "Internal Pipeline Value",
                        "metric_spec": {
                            "query": agg(
                                "internal_funnel",
                                metrics=[{"column": "est_amount_usd", "agg": "sum", "alias": "total_usd"}],
                                filters=[{"column": "status", "op": "eq", "value": "active"}],
                            ),
                            "value_column": "total_usd",
                            "label": "Internal Pipeline Value",
                            "unit": "USD",
                            "format": "compact",
                        },
                    },
                    {
                        "type": "metric",
                        "title": "Open Activities",
                        "metric_spec": {
                            "query": agg(
                                "event_captures",
                                metrics=[{"column": "*", "agg": "count", "alias": "n"}],
                                filters=[
                                    {"column": "owning_se_email", "op": "eq", "value": se_email},
                                    {
                                        "column": "follow_up_status",
                                        "op": "in",
                                        "value": _OPEN_CAPTURE_STATUSES,
                                    },
                                ],
                            ),
                            "value_column": "n",
                            "label": "Open Activities",
                        },
                    },
                ]
            },
            {
                "blocks": [
                    {
                        "type": "chart",
                        "title": "SFDC Pipeline for the Quarter",
                        "span": 2,
                        "chart_spec": {
                            "chart_kind": "bar",
                            "query": agg(
                                "funnel",
                                group_by=["stage"],
                                metrics=[{"column": "amount_usd", "agg": "sum", "alias": "total_usd"}],
                                filters=quarter_open_filters,
                                sort=[{"column": "stage", "dir": "asc"}],
                            ),
                            "x": "stage",
                            "y": "total_usd",
                            "layout": {"yaxis_title": "USD"},
                        },
                    },
                    {
                        "type": "chart",
                        "title": "Open Activities Timeline",
                        "span": 2,
                        "vega_spec": {"query": timeline_query, "vega_lite": timeline_vega},
                    },
                ]
            },
            {
                "blocks": [
                    {
                        "type": "chart",
                        "title": "TAC & CX — my open cases",
                        "span": 2,
                        "chart_spec": {
                            "chart_kind": "pie",
                            "query": agg(
                                "tac_cases",
                                group_by=["case_id"],
                                metrics=[{"column": "*", "agg": "count", "alias": "n"}],
                                filters=[
                                    {"column": "owner_email", "op": "eq", "value": se_email},
                                    {"column": "status", "op": "in", "value": _OPEN_CASE_STATUSES},
                                ],
                            ),
                            "x": "case_id",
                            "y": "n",
                        },
                    },
                    {
                        "type": "table",
                        "title": "Deals at Risk",
                        "span": 2,
                        "table_spec": {
                            "query": {
                                "table": "funnel",
                                "filters": [
                                    {"column": "risk_flag", "op": "eq", "value": True}
                                ],
                                "select": [
                                    "deal_id", "opportunity_name", "account_name",
                                    "amount_usd", "risk_reason",
                                ],
                                "limit": 10,
                            }
                        },
                    },
                ]
            },
            {
                "blocks": [
                    {
                        "type": "table",
                        "title": "New Demos (ready)",
                        "table_spec": {
                            "query": {
                                "table": "assets",
                                "filters": [
                                    {"column": "readiness", "op": "eq", "value": "ready"}
                                ],
                                "select": ["asset_id", "title", "added_date"],
                                "sort": [{"column": "added_date", "dir": "desc"}],
                                "limit": 3,
                            }
                        },
                    },
                    {
                        "type": "table",
                        "title": "Latest News",
                        "span": 2,
                        "table_spec": {
                            "query": {
                                "table": "publications",
                                "select": ["publish_date", "title", "channel"],
                                "sort": [{"column": "publish_date", "dir": "desc"}],
                                "limit": 3,
                            }
                        },
                    },
                    {
                        "type": "table",
                        "title": "Events in Preparation",
                        "table_spec": {
                            "query": {
                                "table": "events",
                                "filters": [
                                    {
                                        "column": "status",
                                        "op": "in",
                                        "value": ["planned", "confirmed"],
                                    }
                                ],
                                "select": ["event_id", "event_name", "start_date"],
                                "limit": 3,
                            }
                        },
                    },
                ]
            },
        ],
    }


async def ensure_daily_brief_dashboard(
    ctx: ActionContext,
    *,
    title: str = "Daily Brief",
    quarter: str = "FY26Q4",
    se_email: str = "ghajjar@cisco.com",
    recreate: bool = False,
) -> dict[str, Any]:
    """Create the public Daily Brief dashboard if absent; return {id, url,
    created}. ``ctx`` must belong to an actor holding dashboard:public:create
    (the seeding path uses the se_manager persona). With ``recreate`` the
    existing dashboard(s) with this title are deleted first (spec changes)."""
    async with ctx.session_factory() as db:
        if recreate:
            result = await db.execute(
                text("DELETE FROM app.dashboards WHERE title = :t"), {"t": title}
            )
            # Hard rule: the mutation and its audit row commit atomically.
            await write_audit_event(
                db,
                request_id=ctx.request_id,
                service=ctx.audit_service,
                action="demo_dashboard_recreate",
                result="ok",
                actor_email=ctx.actor_email,
                resource="app.dashboards",
                payload={"title": title, "deleted": result.rowcount or 0},
            )
            await db.commit()
        row = (
            await db.execute(
                text(
                    "SELECT id::text AS id FROM app.dashboards "
                    "WHERE title = :t AND visibility = 'public' "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"t": title},
            )
        ).first()

    if row is not None:
        url = make_dashboard_url(
            get_settings(), dashboard_id=row.id, owner_user_id=ctx.actor_user_id
        )
        return {"id": row.id, "url": url, "created": False}

    spec = build_daily_brief_spec(quarter=quarter, se_email=se_email)
    spec["title"] = title
    out = await dispatch("create_dashboard", spec, ctx)
    log.info("daily_brief_dashboard_created", id=out.get("id"))
    return {"id": out.get("id"), "url": out.get("url"), "created": True}
