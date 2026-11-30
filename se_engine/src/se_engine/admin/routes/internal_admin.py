"""Ops-script ``/internal/admin/*`` surface (folded in from ai-engine).

``edge-proxy`` routes ``/internal/admin/*`` (HTTP basic auth) to this admin
process — the same surface ops scripts hit (`06-operations.md`: e.g.
``curl -u admin:… .../internal/admin/prompts/reload``). ai-engine used to own
the handler; now the single ``worker`` owns the prompt library + the authz
Redis cache, so these routes **forward** to the worker's
``POST /internal/prompts/reload`` and ``POST /internal/authz/flush`` over the
docker network (hard-rule 7: admin never reaches Graph / CIRCUIT / Webex — it
only calls internal services). Each call writes one ``audit.events`` row with
``service="admin-portal"``.

These paths are **not** under ``/api/``, so ``SessionAuthMiddleware`` passes
them through unauthenticated at the app layer — edge-proxy's basic-auth gate is
the trust boundary (the same model ai-engine's ``/admin/*`` had). ``actor_email``
is taken from the JSON body's ``actor_email``, then the ``X-Actor-Email`` header,
then ``"admin@local"``.
"""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..downstream import DownstreamError
from ..route_helpers import request_id as get_request_id, write_audit

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/internal/admin")


def _actor_email(request: Request, body: dict[str, Any] | None) -> str:
    if body and isinstance(body.get("actor_email"), str) and body["actor_email"]:
        return body["actor_email"]
    hdr = request.headers.get("X-Actor-Email")
    if hdr:
        return hdr
    return "admin@local"


# ────────── POST /internal/admin/prompts/reload ──────────


@router.post("/prompts/reload")
async def prompts_reload(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        body = None
    body = body if isinstance(body, dict) else None
    # Non-/api path: the session middleware doesn't stamp actor_email, so derive
    # it here (body → header → default) before write_audit reads request.state.
    request.state.actor_email = _actor_email(request, body)

    downstream = request.app.state.downstream
    try:
        result = await downstream.worker_reload_prompts(
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(request, action="reload_prompts", result="error", error=str(e))
        raise

    await write_audit(
        request, action="reload_prompts", result="ok",
        payload={"downstream_response": result},
    )
    return JSONResponse(result)


# ────────── POST /internal/admin/authz/flush ──────────


@router.post("/authz/flush")
async def authz_flush(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    email = body.get("email")
    all_users = bool(body.get("all"))

    # ?email=… / ?all=… query forms for ops-script compatibility.
    if not email and not all_users:
        q_email = request.query_params.get("email")
        q_all = request.query_params.get("all")
        if q_email:
            email = q_email
        elif q_all and q_all.lower() in {"1", "true", "yes"}:
            all_users = True

    request.state.actor_email = _actor_email(request, body)

    if not email and not all_users:
        await write_audit(
            request, action="authz_flush", result="error",
            error="must supply email or all=true",
        )
        return JSONResponse(
            {"code": "validation", "message": "supply email or all=true"},
            status_code=400,
        )

    downstream = request.app.state.downstream
    try:
        result = await downstream.worker_flush_authz(
            email=email, all_users=all_users,
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="authz_flush", result="error",
            payload={"email": email, "all": all_users}, error=str(e),
        )
        raise

    await write_audit(
        request, action="authz_flush", result="ok",
        resource=f"authz:{email or '*all*'}",
        payload={"downstream_response": result},
    )
    return JSONResponse(result)
