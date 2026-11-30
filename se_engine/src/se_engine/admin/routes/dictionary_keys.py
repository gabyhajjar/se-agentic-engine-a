"""Canonical-key registry routes (W1: dictionary structure is runtime data).

- ``GET  /api/dictionary/keys``        — every canonical key
- ``POST /api/dictionary/keys``        — mint a new key (pattern must compile)
- ``PUT  /api/dictionary/keys/{name}`` — edit pattern / minted_by / description

The runtime dictionary validator reads ``app.dictionary_keys`` through a TTL
cache, so a pattern edit takes effect at the next ingest without restarts.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from starlette.responses import JSONResponse

from ..route_helpers import write_audit

router = APIRouter(prefix="/api/dictionary/keys", tags=["dictionary"])

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,62}$")
_ALLOWED_SQL_TYPES = {"TEXT", "BIGINT", "NUMERIC", "BOOLEAN", "DATE", "TIMESTAMPTZ"}


class CreateKeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    pattern: str
    sql_type: str = "TEXT"
    minted_by: str | None = None
    description: str | None = None


class EditKeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: str | None = None
    minted_by: str | None = None
    description: str | None = None


def _pattern_error(pattern: str) -> str | None:
    try:
        re.compile(pattern)
    except re.error as e:
        return f"pattern does not compile: {e}"
    return None


@router.get("")
async def list_keys(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text("SELECT name, pattern, sql_type, minted_by, description, "
                     "updated_by, updated_at FROM app.dictionary_keys ORDER BY name")
            )
        ).mappings().all()
    out = []
    for r in rows:
        d = dict(r)
        if hasattr(d.get("updated_at"), "isoformat"):
            d["updated_at"] = d["updated_at"].isoformat()
        out.append(d)
    return JSONResponse({"keys": out})


@router.post("", status_code=201)
async def create_key(body: CreateKeyBody, request: Request) -> JSONResponse:
    error: str | None = None
    if not _SLUG_RE.match(body.name):
        error = "name must be a lowercase slug ([a-z0-9_], max 63)"
    elif body.sql_type not in _ALLOWED_SQL_TYPES:
        error = f"sql_type must be one of {sorted(_ALLOWED_SQL_TYPES)}"
    else:
        error = _pattern_error(body.pattern)
    if error is not None:
        await write_audit(
            request, action="dictionary_key_add", result="error",
            resource=f"dictionary_key:{body.name}",
            payload={"pattern": body.pattern}, error=error,
        )
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": error},
        )

    factory = request.app.state.session_factory
    async with factory() as db:
        existing = (
            await db.execute(
                text("SELECT name FROM app.dictionary_keys WHERE name = :n"),
                {"n": body.name},
            )
        ).scalar_one_or_none()
        if existing is not None:
            await write_audit(
                request, action="dictionary_key_add", result="error",
                resource=f"dictionary_key:{body.name}",
                error="key already exists",
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"key {body.name!r} already exists"},
            )
        await db.execute(
            text(
                "INSERT INTO app.dictionary_keys "
                "(name, pattern, sql_type, minted_by, description, "
                " updated_by, updated_at) "
                "VALUES (:n, :p, :st, :mb, :d, :by, now())"
            ),
            {"n": body.name, "p": body.pattern, "st": body.sql_type,
             "mb": body.minted_by, "d": body.description,
             "by": request.state.actor_email},
        )
        await db.commit()

    await write_audit(
        request, action="dictionary_key_add", result="ok",
        resource=f"dictionary_key:{body.name}",
        payload={"pattern": body.pattern, "sql_type": body.sql_type},
    )
    return JSONResponse(
        {"name": body.name, "pattern": body.pattern, "sql_type": body.sql_type,
         "minted_by": body.minted_by, "description": body.description},
        status_code=201,
    )


@router.put("/{name}")
async def edit_key(name: str, body: EditKeyBody, request: Request) -> JSONResponse:
    fields = body.model_fields_set
    if not fields:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "no fields to update"},
        )
    if "pattern" in fields:
        if body.pattern is None:
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": "pattern cannot be null"},
            )
        error = _pattern_error(body.pattern)
        if error is not None:
            await write_audit(
                request, action="dictionary_key_edit", result="error",
                resource=f"dictionary_key:{name}",
                payload={"pattern": body.pattern}, error=error,
            )
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": error},
            )

    sets = []
    params: dict[str, object] = {"n": name, "by": request.state.actor_email}
    if "pattern" in fields:
        sets.append("pattern = :p")
        params["p"] = body.pattern
    if "minted_by" in fields:
        sets.append("minted_by = :mb")
        params["mb"] = body.minted_by
    if "description" in fields:
        sets.append("description = :d")
        params["d"] = body.description

    factory = request.app.state.session_factory
    async with factory() as db:
        res = await db.execute(
            text(
                f"UPDATE app.dictionary_keys SET {', '.join(sets)}, "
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
            detail={"code": "not_found", "message": f"unknown key: {name}"},
        )

    await write_audit(
        request, action="dictionary_key_edit", result="ok",
        resource=f"dictionary_key:{name}",
        payload={"fields": sorted(fields)},
    )
    return JSONResponse({"name": name, "updated": sorted(fields)})
