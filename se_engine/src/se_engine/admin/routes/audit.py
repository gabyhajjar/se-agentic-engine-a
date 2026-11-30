"""audit.events search + CSV export."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import text

from ..route_helpers import write_audit

router = APIRouter(prefix="/api/audit")


def _parse_iso(value: str) -> datetime:
    """Accept ISO-8601 with a trailing Z (UTC) — asyncpg needs a real
    datetime, not a string, for TIMESTAMPTZ bind values."""
    s = value.replace("Z", "+00:00") if value.endswith("Z") else value
    try:
        return datetime.fromisoformat(s)
    except ValueError as e:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": f"invalid ISO-8601 timestamp: {value!r}"},
        ) from e


def _build_filter(qp) -> tuple[str, dict[str, Any]]:  # type: ignore[no-untyped-def]
    where: list[str] = []
    params: dict[str, Any] = {}
    if v := qp.get("actor_email"):
        where.append("actor_email ILIKE :ae")
        params["ae"] = f"%{v}%"
    if v := qp.get("service"):
        where.append("service = :sv")
        params["sv"] = v
    if v := qp.get("action"):
        where.append("action = :ac")
        params["ac"] = v
    if v := qp.get("result"):
        if v in ("ok", "denied", "error"):
            where.append("result = :rs")
            params["rs"] = v
    if v := qp.get("resource"):
        where.append("resource ILIKE :rc")
        params["rc"] = f"%{v}%"
    if v := qp.get("from"):
        where.append("ts >= :fr")
        params["fr"] = _parse_iso(v)
    if v := qp.get("to"):
        where.append("ts < :to")
        params["to"] = _parse_iso(v)
    return (" WHERE " + " AND ".join(where)) if where else "", params


@router.get("")
async def search_audit(request: Request) -> JSONResponse:
    qp = request.query_params
    limit = int(qp.get("limit", "100"))
    limit = max(1, min(limit, 1000))

    where_clause, params = _build_filter(qp)

    before_id = qp.get("before_id")
    if before_id:
        where_clause += (" AND " if where_clause else " WHERE ") + "id < :bid"
        params["bid"] = int(before_id)

    sql = (
        "SELECT id, ts, request_id, actor_email, service, action, resource, "
        "       payload, result, error "
        "  FROM audit.events"
        f"{where_clause}"
        " ORDER BY id DESC"
        f" LIMIT {limit + 1}"
    )
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (await db.execute(text(sql), params)).mappings().all()

    has_more = len(rows) > limit
    page = list(rows)[:limit]
    oldest_id = page[-1]["id"] if page else None
    events = [_row_to_json(r) for r in page]

    await write_audit(
        request, action="audit_search", result="ok",
        payload={"limit": limit, "filters_used": list(params.keys())},
    )
    return JSONResponse({
        "events": events,
        "oldest_id": oldest_id,
        "has_more": has_more,
    })


@router.get("/pulse")
async def audit_pulse(request: Request) -> JSONResponse:
    """Incremental activity feed for the live Workflow Map.

    Deliberately writes NO audit row: the map polls this every ~2s while
    open, and auditing the poll would flood audit.events with its own
    noise (and re-trigger the map's flashes, forever). Read-only, id-cursor
    based: first call (no ``after``) returns just the current cursor so the
    client never flashes on history.
    """
    qp = request.query_params
    after_raw = qp.get("after")
    factory = request.app.state.session_factory
    async with factory() as db:
        if after_raw is None:
            cur = (
                await db.execute(
                    text("SELECT COALESCE(MAX(id), 0) AS id FROM audit.events")
                )
            ).mappings().one()
            return JSONResponse({"cursor": int(cur["id"]), "events": []})
        try:
            after = int(after_raw)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": f"invalid cursor: {after_raw!r}"},
            ) from None
        rows = (
            await db.execute(
                text(
                    "SELECT id, service, action, result FROM audit.events "
                    "WHERE id > :aid ORDER BY id ASC LIMIT 500"
                ),
                {"aid": after},
            )
        ).mappings().all()
    cursor = int(rows[-1]["id"]) if rows else after
    return JSONResponse({
        "cursor": cursor,
        "events": [
            {"id": r["id"], "service": r["service"], "action": r["action"],
             "result": r["result"]}
            for r in rows
        ],
    })


@router.get("/{id}")
async def get_audit(id: int, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        row = (
            await db.execute(
                text(
                    "SELECT id, ts, request_id, actor_email, service, action, "
                    "       resource, payload, result, error "
                    "FROM audit.events WHERE id = :id"
                ),
                {"id": id},
            )
        ).mappings().one_or_none()
    if row is None:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": str(id)}
        )
    return JSONResponse(_row_to_json(row))


@router.get(".csv")
async def audit_csv(request: Request) -> StreamingResponse:
    """Stream the matching rows as CSV. Capped at 50k rows."""
    qp = request.query_params
    where_clause, params = _build_filter(qp)
    sql = (
        "SELECT id, ts, request_id, actor_email, service, action, resource, "
        "       result, error "
        "  FROM audit.events"
        f"{where_clause}"
        " ORDER BY id DESC LIMIT 50000"
    )

    factory = request.app.state.session_factory

    async def iter_csv():  # type: ignore[no-untyped-def]
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            ["id", "ts", "request_id", "actor_email", "service", "action",
             "resource", "result", "error"]
        )
        yield buf.getvalue().encode("utf-8")
        buf.seek(0)
        buf.truncate(0)

        async with factory() as db:
            rows = (await db.execute(text(sql), params)).all()
        for r in rows:
            writer.writerow([
                r[0], r[1].isoformat() if r[1] else "", r[2] or "",
                r[3] or "", r[4] or "", r[5] or "",
                r[6] or "", r[7] or "", (r[8] or "")[:200],
            ])
            yield buf.getvalue().encode("utf-8")
            buf.seek(0)
            buf.truncate(0)

    await write_audit(
        request, action="audit_export", result="ok",
        payload={"filters_used": list(params.keys())},
    )
    return StreamingResponse(
        iter_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="audit.csv"'},
    )


def _row_to_json(row) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    out: dict[str, Any] = dict(row)
    for k, v in list(out.items()):
        if hasattr(v, "isoformat"):
            out[k] = v.isoformat()
    return out
