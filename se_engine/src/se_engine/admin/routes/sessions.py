"""Session inspect/clear — Redis-hot session:webex:* keys."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ..route_helpers import write_audit

router = APIRouter(prefix="/api/sessions")


@router.get("")
async def list_sessions(request: Request) -> JSONResponse:
    redis = request.app.state.redis
    out: list[dict[str, Any]] = []
    async for raw_key in redis.scan_iter(match="session:webex:*", count=100):
        key = raw_key.decode() if isinstance(raw_key, bytes) else raw_key
        thread_id = key.removeprefix("session:webex:")
        raw_hash = await redis.hgetall(raw_key)
        ttl = await redis.ttl(raw_key)
        fields = {
            (k.decode() if isinstance(k, bytes) else k):
            (v.decode() if isinstance(v, bytes) else v)
            for k, v in raw_hash.items()
        }
        out.append({
            "webex_thread_id": thread_id,
            "actor_email": fields.get("actor_email", ""),
            "actor_user_id": int(fields.get("actor_user_id", "0") or 0),
            "circuit_session_id": fields.get("circuit_session_id"),
            "active_prompt": fields.get("active_prompt"),
            "last_seen": fields.get("last_seen", ""),
            "ttl_seconds": int(ttl) if ttl and ttl > 0 else None,
        })
    out.sort(key=lambda s: s["last_seen"], reverse=True)
    return JSONResponse({"sessions": out})


@router.delete("/{thread_id}")
async def clear_session(thread_id: str, request: Request) -> JSONResponse:
    redis = request.app.state.redis
    key = f"session:webex:{thread_id}"
    deleted = await redis.delete(key)
    if deleted == 0:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": thread_id}
        )
    await write_audit(
        request, action="clear_session", result="ok",
        resource=f"thread:{thread_id}",
    )
    return JSONResponse({"webex_thread_id": thread_id, "cleared": True})
