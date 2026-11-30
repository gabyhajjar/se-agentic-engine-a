"""get_dashboard: return the spec for a dashboard the caller can read."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from se_engine.config import Settings
from se_engine.tokens import make_token
from .registry import ActionContext, ActionMeta, register_action


class GetDashboardInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str


class GetDashboardOutput(BaseModel):
    id: str
    title: str
    description: str
    visibility: str
    persistent: bool
    expires_at: str | None
    is_mine: bool
    spec: dict[str, Any]
    url: str | None = None


@register_action(
    ActionMeta(
        name="get_dashboard",
        description=(
            "Fetch a dashboard's spec by id. Returns the spec JSON, ownership, "
            "and a re-mintable URL the caller can open. Visible only to the "
            "owner or to anyone if visibility='public'."
        ),
        permission_template="dashboard:{id}:read",
        input_model=GetDashboardInput,
        output_model=GetDashboardOutput,
    )
)
async def get_dashboard_handler(
    ctx: ActionContext, input: GetDashboardInput
) -> GetDashboardOutput:
    async with ctx.session_factory() as db:
        row = (
            await db.execute(
                text(
                    """
                    SELECT id::text AS id, owner_user_id, title, spec,
                           visibility, persistent, expires_at, created_at
                    FROM app.dashboards
                    WHERE id = CAST(:id AS UUID)
                    """
                ),
                {"id": input.id},
            )
        ).first()
    if row is None:
        raise ValueError(f"dashboard {input.id!r} not found")

    is_mine = row.owner_user_id == ctx.actor_user_id
    if row.visibility != "public" and not is_mine:
        raise PermissionError(f"dashboard {input.id} not visible to this user")

    settings = Settings()  # type: ignore[call-arg]
    url: str | None = None
    if settings.DASHBOARD_URL_SECRET:
        token = make_token(
            settings.DASHBOARD_URL_SECRET,
            dashboard_id=row.id,
            owner_user_id=ctx.actor_user_id,
        )
        url = f"{settings.DASHBOARD_BASE_URL.rstrip('/')}/dash/{row.id}?t={token}"

    return GetDashboardOutput(
        id=row.id,
        title=row.title,
        description=row.spec.get("description", "") if isinstance(row.spec, dict) else "",
        visibility=row.visibility,
        persistent=row.persistent,
        expires_at=row.expires_at.isoformat() if row.expires_at else None,
        is_mine=is_mine,
        spec=row.spec or {},
        url=url,
    )
