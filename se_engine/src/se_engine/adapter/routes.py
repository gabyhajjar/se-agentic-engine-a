"""FastAPI routes: /healthz, /metrics, /internal/webex/rooms.

The internal routes carry no auth: the adapter binds :8000 on the docker
network only and edge-proxy does not route it — the same trust model as the
worker's /internal/* surface.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict
from ulid import ULID

import httpx

from .errors import WebexSendError

router = APIRouter()


@router.get("/healthz")
async def healthz(request: Request) -> Response:
    redis = request.app.state.redis
    recv = request.app.state.recv
    try:
        await redis.ping()
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"webex_connected": False, "redis": "down"},
        )
    if not recv.connected:
        return JSONResponse(
            status_code=503,
            content={"webex_connected": False, "redis": "ok"},
        )
    return JSONResponse({"webex_connected": True, "redis": "ok"})


@router.get("/metrics")
async def metrics_endpoint() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


class CreateRoomBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    member_emails: list[str] = []


@router.post("/internal/webex/rooms")
async def create_webex_room(body: CreateRoomBody, request: Request) -> JSONResponse:
    if not body.title.strip():
        raise HTTPException(status_code=400, detail="title must be non-empty")
    rooms = request.app.state.rooms
    audit = request.app.state.audit
    request_id = str(ULID())
    try:
        result = await rooms.create_room(body.title, body.member_emails)
    except (WebexSendError, httpx.HTTPError) as e:
        await audit.write(
            request_id=request_id,
            action="webex_room_created",
            result="error",
            payload={"title": body.title, "member_emails": body.member_emails},
            error=str(e),
        )
        raise HTTPException(status_code=502, detail=str(e)) from e
    await audit.write(
        request_id=request_id,
        action="webex_room_created",
        result="ok",
        resource=f"room:{result['room_id']}",
        payload={
            "title": result["title"],
            "room_id": result["room_id"],
            "added": result["added"],
            "failed": result["failed"],
        },
    )
    return JSONResponse(result)


@router.delete("/internal/webex/rooms/{room_id}")
async def delete_webex_room(room_id: str, request: Request) -> JSONResponse:
    rooms = request.app.state.rooms
    audit = request.app.state.audit
    request_id = str(ULID())
    try:
        deleted = await rooms.delete_room(room_id)
    except (WebexSendError, httpx.HTTPError) as e:
        await audit.write(
            request_id=request_id,
            action="webex_room_deleted",
            result="error",
            resource=f"room:{room_id}",
            payload={"room_id": room_id},
            error=str(e),
        )
        raise HTTPException(status_code=502, detail=str(e)) from e
    await audit.write(
        request_id=request_id,
        action="webex_room_deleted",
        result="ok",
        resource=f"room:{room_id}",
        payload={"room_id": room_id, "deleted": deleted},
    )
    return JSONResponse({"deleted": deleted})
