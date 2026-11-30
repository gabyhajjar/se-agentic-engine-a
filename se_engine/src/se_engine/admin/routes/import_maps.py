"""Import-map specs (W2: import maps are runtime data, P8-3).

- ``GET  /api/import-maps``             — every ``app.import_maps`` row
- ``POST /api/import-maps``             — create (spec must name a live
  target_table and carry a header_map dict)
- ``PUT  /api/import-maps/{name}``      — edit spec and/or enabled
- ``POST /api/import-maps/{name}/run``  — run via the worker; ``dry_run`` maps,
  quarantines, and reports without writing the sheet or archiving the export
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from starlette.responses import JSONResponse

from ..downstream import DownstreamError
from ..route_helpers import request_id as get_request_id, write_audit

router = APIRouter(prefix="/api/import-maps", tags=["import-maps"])

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,62}$")


class CreateMapBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    spec: dict[str, Any]
    enabled: bool = True


class EditMapBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: dict[str, Any] | None = None
    enabled: bool | None = None


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dry_run: bool = False


async def _spec_error(db: Any, spec: dict[str, Any]) -> str | None:
    """Contract checks: target_table names a live registry table and
    header_map is a dict."""
    target = spec.get("target_table")
    if not isinstance(target, str) or not target:
        return "spec.target_table is required"
    if not isinstance(spec.get("header_map"), dict):
        return "spec.header_map must be a dict"
    status = (
        await db.execute(
            text("SELECT status FROM app.table_registry WHERE internal_name = :t"),
            {"t": target},
        )
    ).scalar_one_or_none()
    if status != "live":
        return f"spec.target_table {target!r} is not a live table"
    return None


def _row_to_json(row: Any) -> dict[str, Any]:
    out = dict(row)
    if isinstance(out.get("spec"), str):
        try:
            out["spec"] = json.loads(out["spec"])
        except ValueError:
            pass
    if hasattr(out.get("updated_at"), "isoformat"):
        out["updated_at"] = out["updated_at"].isoformat()
    return out


@router.get("")
async def list_maps(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text("SELECT name, enabled, spec, updated_by, updated_at "
                     "FROM app.import_maps ORDER BY name")
            )
        ).mappings().all()
    return JSONResponse({"maps": [_row_to_json(r) for r in rows]})


@router.post("", status_code=201)
async def create_map(body: CreateMapBody, request: Request) -> JSONResponse:
    if not _SLUG_RE.match(body.name):
        await write_audit(
            request, action="import_map_create", result="error",
            resource=f"import_map:{body.name}",
            error="name must be a lowercase slug ([a-z0-9_])",
        )
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": "name must be a lowercase slug ([a-z0-9_], max 63)"},
        )
    factory = request.app.state.session_factory
    async with factory() as db:
        error = await _spec_error(db, body.spec)
        if error is not None:
            await write_audit(
                request, action="import_map_create", result="error",
                resource=f"import_map:{body.name}", error=error,
            )
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": error},
            )
        existing = (
            await db.execute(
                text("SELECT name FROM app.import_maps WHERE name = :n"),
                {"n": body.name},
            )
        ).scalar_one_or_none()
        if existing is not None:
            await write_audit(
                request, action="import_map_create", result="error",
                resource=f"import_map:{body.name}", error="map already exists",
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"import map {body.name!r} already exists"},
            )
        await db.execute(
            text(
                "INSERT INTO app.import_maps "
                "(name, enabled, spec, updated_by, updated_at) "
                "VALUES (:n, :e, CAST(:s AS JSONB), :by, now())"
            ),
            {"n": body.name, "e": body.enabled, "s": json.dumps(body.spec),
             "by": request.state.actor_email},
        )
        await db.commit()

    await write_audit(
        request, action="import_map_create", result="ok",
        resource=f"import_map:{body.name}",
        payload={"target_table": body.spec.get("target_table"),
                 "enabled": body.enabled},
    )
    return JSONResponse(
        {"name": body.name, "enabled": body.enabled, "spec": body.spec},
        status_code=201,
    )


@router.put("/{name}")
async def edit_map(name: str, body: EditMapBody, request: Request) -> JSONResponse:
    fields = body.model_fields_set
    if not fields:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "no fields to update"},
        )
    factory = request.app.state.session_factory
    async with factory() as db:
        sets: list[str] = []
        params: dict[str, Any] = {"n": name, "by": request.state.actor_email}
        if body.spec is not None:
            error = await _spec_error(db, body.spec)
            if error is not None:
                await write_audit(
                    request, action="import_map_edit", result="error",
                    resource=f"import_map:{name}", error=error,
                )
                raise HTTPException(
                    status_code=400,
                    detail={"code": "validation", "message": error},
                )
            sets.append("spec = CAST(:s AS JSONB)")
            params["s"] = json.dumps(body.spec)
        if body.enabled is not None:
            sets.append("enabled = :e")
            params["e"] = body.enabled
        if not sets:
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": "no fields to update"},
            )
        res = await db.execute(
            text(
                f"UPDATE app.import_maps SET {', '.join(sets)}, "
                "updated_by = :by, updated_at = now() "
                "WHERE name = :n RETURNING name"
            ),
            params,
        )
        updated = res.scalar_one_or_none()
        await db.commit()
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": f"no import map {name!r}"},
        )

    await write_audit(
        request, action="import_map_edit", result="ok",
        resource=f"import_map:{name}",
        payload={"fields": sorted(fields)},
    )
    return JSONResponse({"name": name, "updated": sorted(fields)})


@router.post("/{name}/run")
async def run_map(name: str, body: RunBody, request: Request) -> JSONResponse:
    """Run the import NOW through the worker. ``dry_run=true`` reports what
    would happen without writing the target sheet or archiving the export."""
    action = "import_dry_run" if body.dry_run else "import_run"
    factory = request.app.state.session_factory
    async with factory() as db:
        known = (
            await db.execute(
                text("SELECT name, enabled FROM app.import_maps WHERE name = :n"),
                {"n": name},
            )
        ).mappings().one_or_none()
    if known is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": f"no import map {name!r}"},
        )
    if not known["enabled"]:
        # Disabled maps are refused HERE, before any downstream call — the
        # worker's importer independently refuses them too (defense in depth).
        await write_audit(
            request, action=action, result="denied",
            resource=f"import_map:{name}", error="import map disabled",
        )
        raise HTTPException(
            status_code=409,
            detail={"code": "conflict", "message": "import map disabled"},
        )

    downstream = request.app.state.downstream
    try:
        result = await downstream.import_run(
            name,
            dry_run=body.dry_run,
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action=action, result="error",
            resource=f"import_map:{name}", error=str(e),
        )
        raise

    await write_audit(
        request, action=action, result="ok",
        resource=f"import_map:{name}",
        payload={"downstream_response": result},
    )
    return JSONResponse(result)
