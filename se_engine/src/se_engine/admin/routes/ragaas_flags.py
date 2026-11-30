"""Per-table RAGaaS collection flags (P8-7 R1.6; table: ``app.ragaas_flags``).

- ``GET  /api/ragaas-flags``               — every flags row
- ``POST /api/ragaas-flags``               — opt a table in (must be a live
  registry table, must not be on the never-ingest list)
- ``PUT  /api/ragaas-flags/{table_name}``  — edit templates / accesslevel /
  row_filter / opt_in / doctype

There is deliberately NO DELETE: removing the row would orphan whatever the
table already published. Opting out (``opt_in=false``) is the off switch —
the publisher removes the table's documents when it sees the flag
(build-plan invariant 4).

Re-sync marker: any edit that changes what published documents look like or
who may retrieve them (templates, accesslevel, row_filter, collection)
clears ``last_synced_at``. The R2 publisher treats a NULL ``last_synced_at``
on an opted-in table as "backfill required" and re-publishes the table —
until R2 lands, the portal's Run-now / ``./ops/ragaas-backfill`` do the same.

Never-ingest guardrail (build plan § Never ingest): transactional,
telemetry, sensitive-judgment, and PII tables are refused here regardless of
what a seed or a caller asks for — "RAG for narrative, ``secure_query`` for
exact numbers".
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from starlette.responses import JSONResponse

from ..route_helpers import write_audit

router = APIRouter(prefix="/api/ragaas-flags", tags=["ragaas-flags"])

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,62}$")

# Build plan § "Never ingest" — refused unconditionally.
NEVER_INGEST: frozenset[str] = frozenset(
    {
        # exact-number, high-churn transactional
        "funnel", "internal_funnel", "funnel_creation",
        # live-clock state
        "tac_cases",
        # pure telemetry
        "activities", "asset_usage", "pack_usage", "event_captures",
        "event_invites", "influence_events", "community_sessions",
        "assistant_feedback", "nudge_log",
        # sensitive partner judgments
        "partner_gaps", "partner_feedback",
        # exact per-account lookups (narrative rides the v2 account digest)
        "handoffs", "be_planning", "be_reviews",
    }
)

# Fields whose edit invalidates already-published documents (invariant 4).
_RESYNC_FIELDS = {"title_template", "doc_template", "description_template",
                  "row_filter", "accesslevel", "collection"}


class CreateFlagsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table_name: str
    collection: str | None = None
    title_template: str
    doc_template: str
    description_template: str = ""
    row_filter: list[dict[str, Any]] = []
    accesslevel: list[str] = []
    doctype: str = ""
    opt_in: bool = True


class EditFlagsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opt_in: bool | None = None
    collection: str | None = None
    title_template: str | None = None
    doc_template: str | None = None
    description_template: str | None = None
    row_filter: list[dict[str, Any]] | None = None
    accesslevel: list[str] | None = None
    doctype: str | None = None


def _row_to_json(row: Any) -> dict[str, Any]:
    out = dict(row)
    for k in ("row_filter", "accesslevel"):
        if isinstance(out.get(k), str):
            try:
                out[k] = json.loads(out[k])
            except ValueError:
                pass
    for k in ("last_synced_at", "updated_at"):
        if hasattr(out.get(k), "isoformat"):
            out[k] = out[k].isoformat()
    return out


def _validation_error(msg: str) -> HTTPException:
    return HTTPException(
        status_code=400, detail={"code": "validation", "message": msg}
    )


@router.get("")
async def list_flags(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT table_name, opt_in, collection, title_template, "
                    "doc_template, description_template, row_filter, "
                    "accesslevel, doctype, last_synced_at, updated_at "
                    "FROM app.ragaas_flags ORDER BY table_name"
                )
            )
        ).mappings().all()
    return JSONResponse({"flags": [_row_to_json(r) for r in rows]})


@router.post("", status_code=201)
async def create_flags(body: CreateFlagsBody, request: Request) -> JSONResponse:
    resource = f"ragaas_flags:{body.table_name}"
    if not _SLUG_RE.match(body.table_name):
        await write_audit(
            request, action="ragaas_flags_create", result="error",
            resource=resource, error="table_name must be a lowercase slug",
        )
        raise _validation_error("table_name must be a lowercase slug ([a-z0-9_], max 63)")
    if body.table_name in NEVER_INGEST:
        await write_audit(
            request, action="ragaas_flags_create", result="denied",
            resource=resource, error="table is on the never-ingest list",
        )
        raise _validation_error(
            f"{body.table_name!r} is on the never-ingest list "
            "(RAG for narrative, secure_query for exact numbers)"
        )
    if not body.title_template.strip() or not body.doc_template.strip():
        await write_audit(
            request, action="ragaas_flags_create", result="error",
            resource=resource, error="templates must be non-empty",
        )
        raise _validation_error("title_template and doc_template must be non-empty")

    factory = request.app.state.session_factory
    async with factory() as db:
        status = (
            await db.execute(
                text("SELECT status FROM app.table_registry WHERE internal_name = :t"),
                {"t": body.table_name},
            )
        ).scalar_one_or_none()
        if status != "live":
            await write_audit(
                request, action="ragaas_flags_create", result="error",
                resource=resource, error="not a live registry table",
            )
            raise _validation_error(
                f"{body.table_name!r} is not a live registry table"
            )
        existing = (
            await db.execute(
                text("SELECT table_name FROM app.ragaas_flags WHERE table_name = :t"),
                {"t": body.table_name},
            )
        ).scalar_one_or_none()
        if existing is not None:
            await write_audit(
                request, action="ragaas_flags_create", result="error",
                resource=resource, error="flags row already exists",
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"flags for {body.table_name!r} already exist"},
            )
        await db.execute(
            text(
                "INSERT INTO app.ragaas_flags "
                "(table_name, opt_in, collection, title_template, doc_template, "
                "description_template, row_filter, accesslevel, doctype, updated_at) "
                "VALUES (:t, :o, :c, :tt, :dt, :desc, CAST(:rf AS JSONB), "
                "CAST(:al AS JSONB), :dtype, now())"
            ),
            {
                "t": body.table_name, "o": body.opt_in,
                "c": body.collection or body.table_name,
                "tt": body.title_template, "dt": body.doc_template,
                "desc": body.description_template,
                "rf": json.dumps(body.row_filter),
                "al": json.dumps(body.accesslevel),
                "dtype": body.doctype,
            },
        )
        await db.commit()

    await write_audit(
        request, action="ragaas_flags_create", result="ok", resource=resource,
        payload={"collection": body.collection or body.table_name,
                 "opt_in": body.opt_in, "accesslevel": body.accesslevel},
    )
    return JSONResponse(
        {"table_name": body.table_name,
         "collection": body.collection or body.table_name,
         "opt_in": body.opt_in},
        status_code=201,
    )


@router.put("/{table_name}")
async def edit_flags(
    table_name: str, body: EditFlagsBody, request: Request
) -> JSONResponse:
    resource = f"ragaas_flags:{table_name}"
    fields = body.model_fields_set
    if not fields:
        raise _validation_error("no fields to update")
    if body.opt_in is True and table_name in NEVER_INGEST:
        await write_audit(
            request, action="ragaas_flags_edit", result="denied",
            resource=resource, error="table is on the never-ingest list",
        )
        raise _validation_error(
            f"{table_name!r} is on the never-ingest list"
        )
    for tmpl_field in ("title_template", "doc_template"):
        value = getattr(body, tmpl_field)
        if value is not None and not value.strip():
            await write_audit(
                request, action="ragaas_flags_edit", result="error",
                resource=resource, error=f"{tmpl_field} must be non-empty",
            )
            raise _validation_error(f"{tmpl_field} must be non-empty")

    sets: list[str] = []
    params: dict[str, Any] = {"t": table_name}
    if body.opt_in is not None:
        sets.append("opt_in = :o")
        params["o"] = body.opt_in
    if body.collection is not None:
        sets.append("collection = :c")
        params["c"] = body.collection
    if body.title_template is not None:
        sets.append("title_template = :tt")
        params["tt"] = body.title_template
    if body.doc_template is not None:
        sets.append("doc_template = :dt")
        params["dt"] = body.doc_template
    if body.description_template is not None:
        sets.append("description_template = :desc")
        params["desc"] = body.description_template
    if body.row_filter is not None:
        sets.append("row_filter = CAST(:rf AS JSONB)")
        params["rf"] = json.dumps(body.row_filter)
    if body.accesslevel is not None:
        sets.append("accesslevel = CAST(:al AS JSONB)")
        params["al"] = json.dumps(body.accesslevel)
    if body.doctype is not None:
        sets.append("doctype = :dtype")
        params["dtype"] = body.doctype

    resync = bool(_RESYNC_FIELDS & fields)
    if resync:
        # Invariant 4: published docs no longer match — mark re-sync required.
        sets.append("last_synced_at = NULL")

    factory = request.app.state.session_factory
    async with factory() as db:
        res = await db.execute(
            text(
                f"UPDATE app.ragaas_flags SET {', '.join(sets)}, "
                "updated_at = now() WHERE table_name = :t RETURNING table_name"
            ),
            params,
        )
        updated = res.scalar_one_or_none()
        await db.commit()
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found",
                    "message": f"no ragaas flags for {table_name!r}"},
        )

    await write_audit(
        request, action="ragaas_flags_edit", result="ok", resource=resource,
        payload={"fields": sorted(fields), "resync_required": resync},
    )
    return JSONResponse(
        {"table_name": table_name, "updated": sorted(fields),
         "resync_required": resync}
    )
