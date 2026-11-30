"""Queues + DLQ inspection and replay.

Lists XLEN + group pending for the four canonical streams, peeks at DLQ
contents via XREVRANGE, and replays DLQ entries by XADDing them back to
the parent stream and XDELing from the DLQ.

Replay is portal-side for queue:incoming/outgoing/sync; for
queue:writeback the portal optionally proxies to sync-writeback's
existing /admin/dlq/replay route (its own logic handles authz re-check).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ..route_helpers import write_audit

router = APIRouter(prefix="/api")


STREAMS = [
    ("queue:incoming", "ai-engine"),
    ("queue:outgoing", "bot-adapter"),
    ("queue:sync", "sync-ingester"),
    ("queue:writeback", "sync-writeback"),
    ("queue:signals", "signals"),
    ("queue:ragaas", "ragaas_publisher"),
]

DLQ_STREAMS = [f"dlq:{s}" for s, _ in STREAMS]


@router.get("/queues")
async def queues(request: Request) -> JSONResponse:
    redis = request.app.state.redis

    out_queues: list[dict[str, Any]] = []
    for name, group in STREAMS:
        length = await redis.xlen(name) if await redis.exists(name) else 0
        groups: list[dict[str, Any]] = []
        if length > 0:
            try:
                raw = await redis.xinfo_groups(name)
                for g in raw:
                    g_name = g.get(b"name") if isinstance(g, dict) else g.get("name")
                    g_pending = g.get(b"pending") if isinstance(g, dict) else g.get("pending")
                    if isinstance(g_name, bytes):
                        g_name = g_name.decode()
                    groups.append({
                        "name": g_name,
                        "pending": int(g_pending or 0),
                    })
            except Exception:
                pass
        out_queues.append({"name": name, "length": length, "groups": groups})

    out_dlq: list[dict[str, Any]] = []
    for name in DLQ_STREAMS:
        length = await redis.xlen(name) if await redis.exists(name) else 0
        out_dlq.append({"name": name, "length": length})

    return JSONResponse({"queues": out_queues, "dlq": out_dlq})


@router.get("/dlq/{stream_name}/entries")
async def dlq_entries(stream_name: str, request: Request) -> JSONResponse:
    if not stream_name.startswith("dlq:"):
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "stream must start with 'dlq:'"},
        )
    if stream_name not in DLQ_STREAMS:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": f"unknown dlq stream {stream_name}"},
        )

    count = int(request.query_params.get("count", "50"))
    count = max(1, min(count, 500))

    redis = request.app.state.redis
    raw = await redis.xrevrange(stream_name, "+", "-", count=count)
    entries: list[dict[str, Any]] = []
    for entry_id, fields in raw:
        eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
        fld = {
            (k.decode() if isinstance(k, bytes) else k):
            (v.decode() if isinstance(v, bytes) else v)
            for k, v in fields.items()
        }
        entries.append({"id": eid, "fields": fld})
    return JSONResponse({"stream": stream_name, "entries": entries})


@router.post("/dlq/{stream_name}/replay")
async def dlq_replay(stream_name: str, request: Request) -> JSONResponse:
    if not stream_name.startswith("dlq:"):
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "stream must start with 'dlq:'"},
        )
    if stream_name not in DLQ_STREAMS:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": f"unknown dlq stream {stream_name}"},
        )

    try:
        body = await request.json()
    except Exception:
        body = {}
    entry_id = body.get("entry_id") if isinstance(body, dict) else None
    if not entry_id:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "entry_id required"},
        )

    parent = stream_name.removeprefix("dlq:")
    redis = request.app.state.redis
    # Fetch the entry, strip DLQ-only fields, XADD to parent, XDEL from DLQ.
    raw = await redis.xrange(stream_name, min=entry_id, max=entry_id, count=1)
    if not raw:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": entry_id}
        )
    _eid, fields = raw[0]
    fld = {
        (k.decode() if isinstance(k, bytes) else k):
        (v.decode() if isinstance(v, bytes) else v)
        for k, v in fields.items()
    }
    fld.pop("error", None)
    fld.pop("attempts", None)
    new_id = await redis.xadd(parent, fld)
    await redis.xdel(stream_name, entry_id)
    new_id = new_id.decode() if isinstance(new_id, bytes) else new_id

    await write_audit(
        request, action="replay_dlq", result="ok",
        resource=f"{stream_name}:{entry_id}",
        payload={"new_parent_id": new_id, "parent_stream": parent},
    )
    return JSONResponse({
        "stream": stream_name,
        "entry_id": entry_id,
        "replayed_to": parent,
        "new_id": new_id,
    })
