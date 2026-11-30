"""list_dashboards: list the actor's own dashboards plus any public ones."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from .registry import ActionContext, ActionMeta, register_action


class ListDashboardsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["mine", "public", "all"] = "all"


class DashboardSummary(BaseModel):
    id: str
    title: str
    visibility: str
    persistent: bool
    owner_email: str | None
    is_mine: bool
    expires_at: str | None
    created_at: str


class ListDashboardsOutput(BaseModel):
    dashboards: list[DashboardSummary]


@register_action(
    ActionMeta(
        name="list_dashboards",
        description=(
            "List dashboards the caller can read: their own + any with "
            "visibility='public'. Filter via the scope parameter."
        ),
        permission_template="dashboard:*:read",
        input_model=ListDashboardsInput,
        output_model=ListDashboardsOutput,
    )
)
async def list_dashboards_handler(
    ctx: ActionContext, input: ListDashboardsInput
) -> ListDashboardsOutput:
    base = (
        "SELECT d.id::text AS id, d.title, d.visibility, d.persistent, "
        "u.webex_email AS owner_email, "
        "(d.owner_user_id = :me) AS is_mine, d.expires_at, d.created_at "
        "FROM app.dashboards d "
        "LEFT JOIN app.users u ON u.id = d.owner_user_id "
    )
    if input.scope == "mine":
        sql = base + "WHERE d.owner_user_id = :me ORDER BY d.created_at DESC LIMIT 100"
    elif input.scope == "public":
        sql = base + "WHERE d.visibility = 'public' ORDER BY d.created_at DESC LIMIT 100"
    else:
        sql = (
            base
            + "WHERE d.owner_user_id = :me OR d.visibility = 'public' "
            + "ORDER BY d.created_at DESC LIMIT 100"
        )

    async with ctx.session_factory() as db:
        rows = (await db.execute(text(sql), {"me": ctx.actor_user_id})).all()

    return ListDashboardsOutput(
        dashboards=[
            DashboardSummary(
                id=r.id,
                title=r.title,
                visibility=r.visibility,
                persistent=r.persistent,
                owner_email=r.owner_email,
                is_mine=bool(r.is_mine),
                expires_at=r.expires_at.isoformat() if r.expires_at else None,
                created_at=r.created_at.isoformat(),
            )
            for r in rows
        ]
    )
