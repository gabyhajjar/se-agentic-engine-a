"""MBR exception ledger trigger (Lane P: playbook #14).

``POST /api/mbr/run`` — body ``{"dry_run": bool?}`` (optional; defaults to a
real run) → the worker's ``/internal/mbr/run``, which composes the ledger from
the running rules engine + tile aggregates, posts it to the governance space,
snapshots the decision-closure baseline, and audits ``mbr_digest``. This
portal hop is audited separately as ``mbr_run`` (F4b: every portal mutation
gets its own admin-portal audit row).
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import JSONResponse

from ..downstream import DownstreamError
from ..route_helpers import request_id as get_request_id, write_audit

router = APIRouter(prefix="/api/mbr", tags=["mbr"])


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dry_run: bool = False


@router.post("/run")
async def run_mbr(request: Request, body: RunBody | None = None) -> JSONResponse:
    """Run the MBR exception ledger NOW via the worker (dry_run composes
    without posting, snapshotting, or auditing on the worker side)."""
    dry_run = bool(body.dry_run) if body is not None else False
    downstream = request.app.state.downstream
    try:
        result = await downstream.mbr_run(
            dry_run=dry_run,
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="mbr_run", result="error",
            resource="mbr:digest", error=str(e),
        )
        raise

    await write_audit(
        request, action="mbr_run", result="ok",
        resource="mbr:digest",
        payload={
            "dry_run": dry_run,
            "posted": result.get("posted"),
            "findings": len(result.get("findings", [])),
        },
    )
    return JSONResponse(result)
