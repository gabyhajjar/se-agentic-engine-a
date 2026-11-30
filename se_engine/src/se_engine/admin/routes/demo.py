""""Prepare for the demo" — the Daily Brief reset trigger.

``POST /api/demo/prepare`` — body ``{"recreate_dashboard": bool?}`` (optional;
defaults false) → the worker's ``POST /internal/demo/prepare``, which
regenerates the pilot workbooks anchored to the current clock, uploads them
onto the known Graph item ids, forces a poll, re-arms nudge cooldowns, deletes
bot-created demo spaces, and ensures the public Daily Brief dashboard. The
worker's full ``PrepareReport`` JSON is returned to the SPA verbatim. This
portal hop is audited separately as ``demo_prepare`` (F4b: every portal
mutation gets its own admin-portal audit row); the downstream call runs with a
600 s timeout — the reset uploads 9 workbooks and polls, so it is minutes-long
by design.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import JSONResponse

from ..downstream import DownstreamError
from ..route_helpers import request_id as get_request_id, write_audit

router = APIRouter(prefix="/api/demo", tags=["demo"])


class PrepareBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recreate_dashboard: bool = False


@router.post("/prepare")
async def prepare_demo(
    request: Request, body: PrepareBody | None = None
) -> JSONResponse:
    """Reset the Daily Brief demo story to the current wall clock via the
    worker (recreate_dashboard drops + reseeds the dashboard after a spec
    change)."""
    recreate_dashboard = bool(body.recreate_dashboard) if body is not None else False
    downstream = request.app.state.downstream
    try:
        result = await downstream.demo_prepare(
            recreate_dashboard=recreate_dashboard,
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="demo_prepare", result="error",
            resource="demo:daily-brief", error=str(e),
        )
        raise

    warnings = result.get("warnings", [])
    await write_audit(
        request, action="demo_prepare",
        result="ok" if not warnings else "error",
        resource="demo:daily-brief",
        payload={
            "recreate_dashboard": recreate_dashboard,
            "anchor": result.get("anchor"),
            "workbooks_uploaded": len(result.get("workbooks_uploaded", [])),
            "spaces_deleted": len(result.get("spaces_deleted", [])),
            "warnings": warnings,
            "duration_ms": result.get("duration_ms"),
        },
        error="; ".join(str(w) for w in warnings)[:500] if warnings else None,
    )
    return JSONResponse(result)
