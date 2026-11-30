"""Dashboards admin list + force-delete.

Admin sees every dashboard regardless of visibility. Delete is force —
no soft-delete or owner check. The "deleted" listing is derived from the
audit trail (create_dashboard events whose id no longer exists in
app.dashboards), because both the sweep and force-delete remove rows
physically.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from ..route_helpers import write_audit

router = APIRouter(prefix="/api/dashboards")


def spec_summary(spec: Any) -> str:
    """One line derived from the stored spec: block counts by type + the
    tables queried. Defensive — a malformed spec yields ''."""
    try:
        blocks = [b for row in spec.get("rows", []) for b in row.get("blocks", [])]
        if not blocks:
            return ""
        counts: dict[str, int] = {}
        tables: list[str] = []
        for b in blocks:
            btype = b.get("type", "?")
            counts[btype] = counts.get(btype, 0) + 1
            for key in ("chart_spec", "vega_spec", "metric_spec", "table_spec"):
                table = (b.get(key) or {}).get("query", {}).get("table")
                if table and table not in tables:
                    tables.append(table)
        parts = ", ".join(f"{n} {t}" for t, n in sorted(counts.items()))
        summary = f"{len(blocks)} block{'s' if len(blocks) != 1 else ''}: {parts}"
        if tables:
            summary += " · over " + ", ".join(tables[:4])
            if len(tables) > 4:
                summary += ", …"
        return summary[:160]
    except Exception:
        return ""


@router.get("")
async def list_dashboards(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text(
                    """
                    SELECT d.id, d.title, d.visibility, d.persistent,
                           d.expires_at, d.created_at, d.updated_at, d.spec,
                           u.webex_email AS owner_email
                      FROM app.dashboards d
                      LEFT JOIN app.users u ON u.id = d.owner_user_id
                     ORDER BY d.updated_at DESC
                    """
                )
            )
        ).mappings().all()

    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["summary"] = spec_summary(d.pop("spec", None) or {})
        for k, v in list(d.items()):
            if hasattr(v, "isoformat"):
                d[k] = v.isoformat()
        d["id"] = str(d["id"])
        out.append(d)
    return JSONResponse({"dashboards": out})


@router.get("/deleted")
async def list_deleted_dashboards(request: Request) -> JSONResponse:
    """Dashboards that no longer exist, reconstructed from audit.

    A dashboard's in-transaction create_dashboard audit row carries
    {id, title}; if that id is gone from app.dashboards the dashboard was
    removed — by an admin (a force_delete_dashboard row exists for it) or
    by the expiry sweep (which only logs counts, so no per-id row).
    """
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text(
                    """
                    SELECT * FROM (
                        SELECT DISTINCT ON (a.payload->>'id')
                               a.payload->>'id'    AS id,
                               a.payload->>'title' AS title,
                               a.actor_email       AS created_by,
                               a.ts                AS created_at,
                               fd.ts               AS removed_at,
                               fd.actor_email      AS removed_by
                          FROM audit.events a
                          LEFT JOIN LATERAL (
                                SELECT ts, actor_email
                                  FROM audit.events
                                 WHERE action = 'force_delete_dashboard'
                                   AND resource = 'dashboard:' || (a.payload->>'id')
                                 ORDER BY ts DESC
                                 LIMIT 1
                               ) fd ON true
                         WHERE a.action = 'create_dashboard'
                           AND a.payload ? 'id'
                           AND (a.payload->>'id') ~ '^[0-9a-fA-F-]{36}$'
                           AND NOT EXISTS (
                                SELECT 1 FROM app.dashboards d
                                 WHERE d.id = (a.payload->>'id')::uuid
                               )
                         ORDER BY a.payload->>'id', a.ts DESC
                    ) gone
                    ORDER BY created_at DESC
                    LIMIT 200
                    """
                )
            )
        ).mappings().all()

    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        for k, v in list(d.items()):
            if hasattr(v, "isoformat"):
                d[k] = v.isoformat()
        d["cause"] = "admin" if d.get("removed_by") else "expired"
        out.append(d)
    return JSONResponse({"deleted": out})


@router.delete("/{dashboard_id}")
async def delete_dashboard(dashboard_id: str, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        result = await db.execute(
            text("DELETE FROM app.dashboards WHERE id = :id RETURNING title"),
            {"id": dashboard_id},
        )
        row = result.first()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": dashboard_id},
            )
        await db.commit()

    await write_audit(
        request, action="force_delete_dashboard", result="ok",
        resource=f"dashboard:{dashboard_id}",
        payload={"title": row[0]},
    )
    return JSONResponse({"id": dashboard_id, "deleted": True})
