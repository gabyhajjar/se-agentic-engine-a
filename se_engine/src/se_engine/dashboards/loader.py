"""Load a dashboard row from app.dashboards and parse its spec."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

import structlog
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from .errors import NotFound, RenderError
from .schemas import DashboardSpec

log = structlog.get_logger(__name__)


@dataclass
class LoadedDashboard:
    id: str
    owner_user_id: int
    visibility: str
    persistent: bool
    expires_at: datetime | None
    spec: DashboardSpec


async def load_dashboard(
    factory: async_sessionmaker, dashboard_id: str
) -> LoadedDashboard:
    # Reject non-UUID ids up front: the column is UUID, so a malformed id would
    # otherwise raise a DBAPIError (→ generic 500) after a needless round trip.
    # Treat it as "not found" (404), same as any unknown id.
    try:
        uuid.UUID(dashboard_id)
    except (ValueError, TypeError, AttributeError):
        raise NotFound(f"dashboard {dashboard_id} not found") from None
    async with factory() as db:
        row = (
            await db.execute(
                text(
                    """
                    SELECT id::text AS id, owner_user_id, visibility, persistent,
                           expires_at, spec
                    FROM app.dashboards
                    WHERE id = CAST(:id AS UUID)
                    """
                ),
                {"id": dashboard_id},
            )
        ).first()
    if row is None:
        raise NotFound(f"dashboard {dashboard_id} not found")
    raw_spec = row.spec
    if not isinstance(raw_spec, dict):
        raise RenderError(f"dashboard {dashboard_id} spec is not an object")
    try:
        spec = DashboardSpec.model_validate(raw_spec)
    except ValidationError as e:
        log.error(
            "dashboard_spec_invalid",
            dashboard_id=dashboard_id, errors=e.errors()[:5],
        )
        raise RenderError(f"dashboard {dashboard_id} spec invalid") from e
    return LoadedDashboard(
        id=row.id,
        owner_user_id=row.owner_user_id,
        visibility=row.visibility,
        persistent=row.persistent,
        expires_at=row.expires_at,
        spec=spec,
    )
