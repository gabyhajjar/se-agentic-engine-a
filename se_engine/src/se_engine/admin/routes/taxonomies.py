"""Taxonomy vocabulary routes (P8-1, ground rule 11: vocabulary is runtime data).

- ``GET  /api/taxonomies``                          — every taxonomy: values +
  ``used_by`` (engine tags of the live registry tables referencing it)
- ``POST /api/taxonomies``                          — create a NEW taxonomy + values
- ``POST /api/taxonomies/{name}/values``            — add a value (slug-validated)
- ``PUT  /api/taxonomies/{name}/values/{value}``    — activate / deactivate
- ``POST /api/taxonomies/{name}/propagate``         — rewrite workbook ``_Lists``

Values are deactivated, never deleted: rows in ``data.*`` may reference them.
The ingest validator reads active values through a 60s TTL cache, so a change
here is honored at the next ingest without restarts. ``/propagate`` closes the
formerly-deferred loop: the worker rewrites the ``_Lists`` dropdown sources in
every workbook that has a live table using the taxonomy.
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from starlette.responses import JSONResponse

from ..downstream import DownstreamError
from ..route_helpers import request_id as get_request_id, write_audit

router = APIRouter(prefix="/api/taxonomies", tags=["taxonomies"])

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,62}$")


class AddValueBody(BaseModel):
    value: str


class SetActiveBody(BaseModel):
    active: bool


class CreateTaxonomyBody(BaseModel):
    name: str
    values: list[str] = Field(min_length=1)


def _decode_columns(raw: Any) -> list[dict[str, Any]]:
    """Registry ``columns`` JSONB — may arrive as a string, decode defensively."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, list):
        return []
    return [c for c in raw if isinstance(c, dict)]


@router.get("")
async def list_taxonomies(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        res = await db.execute(
            text(
                "SELECT taxonomy, value, active, sort, updated_by "
                "FROM app.taxonomy_values ORDER BY taxonomy, sort, value"
            )
        )
        rows = res.mappings().all()
        reg = await db.execute(
            text(
                "SELECT engine, columns FROM app.table_registry "
                "WHERE status = 'live'"
            )
        )
        reg_rows = reg.mappings().all()

    # ONE registry scan: taxonomy -> engine tags of the live tables using it.
    used_by: dict[str, set[str]] = {}
    for r in reg_rows:
        for c in _decode_columns(r["columns"]):
            taxonomy = c.get("taxonomy")
            if taxonomy and r["engine"] is not None:
                used_by.setdefault(taxonomy, set()).add(r["engine"])

    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        group = out.setdefault(
            r["taxonomy"],
            {"values": [], "used_by": sorted(used_by.get(r["taxonomy"], set()))},
        )
        group["values"].append(
            {"value": r["value"], "active": r["active"], "sort": r["sort"],
             "updated_by": r["updated_by"]}
        )
    return JSONResponse({"taxonomies": out})


@router.post("", status_code=201)
async def create_taxonomy(body: CreateTaxonomyBody, request: Request) -> JSONResponse:
    """Create a NEW taxonomy with its initial values (lifts the 404-on-unknown
    restriction that add_value keeps). Name and every value are slug-validated;
    409 if the taxonomy already has rows."""
    name = body.name.strip()
    values = [v.strip() for v in body.values]
    bad = [v for v in [name, *values] if not _SLUG_RE.match(v)]
    if bad:
        await write_audit(
            request, action="taxonomy_create", result="error",
            resource=f"taxonomy:{body.name}", payload={"invalid": bad[:5]},
            error="name and values must be lowercase slugs ([a-z0-9_])",
        )
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": "name and values must be lowercase slugs "
                               "([a-z0-9_], max 63); invalid: "
                               f"{bad[:5]}"},
        )
    # De-duplicate while preserving the given (sort) order.
    values = list(dict.fromkeys(values))

    factory = request.app.state.session_factory
    async with factory() as db:
        existing = (
            await db.execute(
                text("SELECT count(*) FROM app.taxonomy_values WHERE taxonomy = :t"),
                {"t": name},
            )
        ).scalar_one()
        if existing:
            await write_audit(
                request, action="taxonomy_create", result="error",
                resource=f"taxonomy:{name}", payload={"values": len(values)},
                error="taxonomy already exists",
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"taxonomy {name!r} already exists"},
            )
        for i, value in enumerate(values):
            await db.execute(
                text(
                    "INSERT INTO app.taxonomy_values "
                    "(taxonomy, value, active, sort, updated_by) "
                    "VALUES (:t, :v, true, :s, :by) "
                    "ON CONFLICT (taxonomy, value) DO NOTHING"
                ),
                {"t": name, "v": value, "s": i,
                 "by": request.state.actor_email},
            )
        await db.commit()

    await write_audit(
        request, action="taxonomy_create", result="ok",
        resource=f"taxonomy:{name}", payload={"values": values},
    )
    return JSONResponse({"taxonomy": name, "values": values}, status_code=201)


@router.post("/{name}/values", status_code=201)
async def add_value(name: str, body: AddValueBody, request: Request) -> JSONResponse:
    value = body.value.strip()
    if not _SLUG_RE.match(value):
        await write_audit(
            request, action="taxonomy_value_add", result="error",
            resource=f"taxonomy:{name}", payload={"value": body.value},
            error="value must be a lowercase slug ([a-z0-9_])",
        )
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": "value must be a lowercase slug ([a-z0-9_], max 63)"},
        )
    factory = request.app.state.session_factory
    async with factory() as db:
        known = (
            await db.execute(
                text("SELECT count(*) FROM app.taxonomy_values WHERE taxonomy = :t"),
                {"t": name},
            )
        ).scalar_one()
        if not known:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"unknown taxonomy: {name}"},
            )
        await db.execute(
            text(
                "INSERT INTO app.taxonomy_values (taxonomy, value, active, sort, updated_by) "
                "VALUES (:t, :v, true, 999, :by) "
                "ON CONFLICT (taxonomy, value) "
                "DO UPDATE SET active = true, updated_by = EXCLUDED.updated_by, "
                "updated_at = now()"
            ),
            {"t": name, "v": value, "by": request.state.actor_email},
        )
        await db.commit()
    await write_audit(
        request, action="taxonomy_value_add", result="ok",
        resource=f"taxonomy:{name}", payload={"value": value},
    )
    return JSONResponse({"taxonomy": name, "value": value, "active": True},
                        status_code=201)


@router.put("/{name}/values/{value}")
async def set_active(
    name: str, value: str, body: SetActiveBody, request: Request
) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        res = await db.execute(
            text(
                "UPDATE app.taxonomy_values "
                "SET active = :a, updated_by = :by, updated_at = now() "
                "WHERE taxonomy = :t AND value = :v RETURNING value"
            ),
            {"a": body.active, "by": request.state.actor_email,
             "t": name, "v": value},
        )
        updated = res.scalar_one_or_none()
        await db.commit()
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found",
                    "message": f"no value {value!r} in taxonomy {name!r}"},
        )
    await write_audit(
        request, action="taxonomy_value_set_active", result="ok",
        resource=f"taxonomy:{name}", payload={"value": value, "active": body.active},
    )
    return JSONResponse({"taxonomy": name, "value": value, "active": body.active})


@router.post("/{name}/propagate")
async def propagate(name: str, request: Request) -> JSONResponse:
    """Rewrite the ``_Lists`` dropdown sources in every workbook containing a
    live table that uses this taxonomy (worker ``/internal/taxonomies/propagate``)."""
    downstream = request.app.state.downstream
    try:
        result = await downstream.taxonomies_propagate(
            name,
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="taxonomy_propagate", result="error",
            resource=f"taxonomy:{name}", error=str(e),
        )
        raise

    # Surface per-file outcomes: a locked workbook (open in Excel) is a FAILURE,
    # not a silent success. Add a human message the portal can show.
    files = result.get("files", [])
    ok = result.get("ok", True)
    locked = [f for f in files if isinstance(f, dict) and f.get("locked")]
    if not ok:
        result["message"] = (
            "The workbook is open in Excel — close it, then click Propagate again."
            if locked else
            "Some workbooks could not be updated — see details and retry."
        )
    await write_audit(
        request, action="taxonomy_propagate",
        result="ok" if ok else "error",
        resource=f"taxonomy:{name}",
        payload={"files": len(files), "ok": ok, "locked": len(locked)},
    )
    return JSONResponse(result)
