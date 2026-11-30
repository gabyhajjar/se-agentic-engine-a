"""SLA thresholds (runtime data, ground rule 10/11).

- ``GET /api/slas``        — every SLA with its params, description, and the
  rules that reference it (``used_by_rules``, via ``app.rules.sla_ref``)
- ``PUT /api/slas/{name}`` — upsert; ``params`` = int ≥ 0 or a non-empty
  ``{str: int ≥ 0}`` map (per-severity thresholds like ``tac_stall_days``);
  ``description`` (string) may be updated alone or alongside ``params``

The rules engine reads ``app.sla_settings`` on every scan, so an edit here is
honored on the next cycle without restarts.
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

router = APIRouter(prefix="/api/slas", tags=["slas"])

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,62}$")


class PutSlaBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    params: Any = None
    description: str | None = None


def _params_error(params: Any) -> str | None:
    """Contract shape: int ≥ 0, or a non-empty map of str → int ≥ 0."""
    if isinstance(params, bool):
        return "params must be an integer or a {str: int} map"
    if isinstance(params, int):
        return None if params >= 0 else "params must be ≥ 0"
    if isinstance(params, dict):
        if not params:
            return "params map must not be empty"
        for k, v in params.items():
            if not isinstance(k, str):
                return "params map keys must be strings"
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                return f"params[{k!r}] must be an integer ≥ 0"
        return None
    return "params must be an integer or a {str: int} map"


def _decode_params(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return raw
    return raw


@router.get("")
async def list_slas(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT s.name, s.params, s.description, s.updated_by, "
                    "s.updated_at, r.name AS rule, r.source_table, "
                    "r.date_column, r.enabled "
                    "FROM app.sla_settings s "
                    "LEFT JOIN app.rules r ON r.sla_ref = s.name "
                    "ORDER BY s.name, r.name"
                )
            )
        ).mappings().all()
    slas: dict[str, dict[str, Any]] = {}
    for r in rows:
        entry = slas.setdefault(
            r["name"],
            {
                "name": r["name"],
                "params": _decode_params(r["params"]),
                "description": r["description"],
                "used_by_rules": [],
                "updated_by": r["updated_by"],
                "updated_at": (
                    r["updated_at"].isoformat()
                    if hasattr(r["updated_at"], "isoformat") else r["updated_at"]
                ),
            },
        )
        if r["rule"] is not None:
            entry["used_by_rules"].append(
                {"rule": r["rule"], "source_table": r["source_table"],
                 "date_column": r["date_column"], "enabled": r["enabled"]}
            )
    return JSONResponse({"slas": list(slas.values())})


@router.put("/{name}")
async def put_sla(name: str, body: PutSlaBody, request: Request) -> JSONResponse:
    if not _SLUG_RE.match(name):
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": "SLA name must be a lowercase slug ([a-z0-9_], max 63)"},
        )
    fields = body.model_fields_set
    if not fields:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "no fields to update"},
        )
    if "description" in fields and body.description is None:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "description must be a string"},
        )
    if "params" in fields:
        error = _params_error(body.params)
        if error is not None:
            await write_audit(
                request, action="sla_update", result="error",
                resource=f"sla:{name}", payload={"params": body.params}, error=error,
            )
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": error},
            )

    factory = request.app.state.session_factory
    if "params" in fields:
        # Upsert threshold(s); carry the description along when given.
        set_desc = ", description = EXCLUDED.description" if "description" in fields else ""
        async with factory() as db:
            await db.execute(
                text(
                    "INSERT INTO app.sla_settings "
                    "(name, params, description, updated_by, updated_at) "
                    "VALUES (:n, CAST(:p AS JSONB), :d, :by, now()) "
                    "ON CONFLICT (name) DO UPDATE SET params = EXCLUDED.params"
                    f"{set_desc}, "
                    "updated_by = EXCLUDED.updated_by, updated_at = now()"
                ),
                {"n": name, "p": json.dumps(body.params),
                 "d": body.description, "by": request.state.actor_email},
            )
            await db.commit()
    else:
        # Description-only: plain UPDATE, 404 when the SLA does not exist.
        async with factory() as db:
            res = await db.execute(
                text(
                    "UPDATE app.sla_settings SET description = :d, "
                    "updated_by = :by, updated_at = now() "
                    "WHERE name = :n RETURNING name"
                ),
                {"n": name, "d": body.description,
                 "by": request.state.actor_email},
            )
            updated = res.scalar_one_or_none()
            await db.commit()
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"unknown SLA: {name}"},
            )

    payload: dict[str, Any] = {}
    out: dict[str, Any] = {"name": name}
    if "params" in fields:
        payload["params"] = body.params
        out["params"] = body.params
    if "description" in fields:
        payload["description"] = body.description
        out["description"] = body.description
    await write_audit(
        request, action="sla_update", result="ok",
        resource=f"sla:{name}", payload=payload,
    )
    return JSONResponse(out)
