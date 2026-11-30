"""Runtime settings routes (P8-10, ground rule 11: config-over-code).

The portal is the only place operational values change at runtime:

- ``GET    /api/settings``        — every definition + baseline + override state
- ``PUT    /api/settings/{key}``  — validate + upsert an override, hot-invalidate
- ``DELETE /api/settings/{key}``  — drop the override (back to env/code baseline)

Every mutation writes an ``audit.events`` row before returning. Validation is
done by the shared definition registry (``se_engine.runtime_settings``), so the
portal cannot store a value the runtime would refuse.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from starlette.responses import JSONResponse

from se_engine.runtime_settings import DEFINITIONS, RuntimeSettings, SettingsError

from ..route_helpers import write_audit

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _store(request: Request) -> RuntimeSettings:
    # Per-request construction is deliberate: the admin process is a writer, it
    # needs no cache/listener — set()/reset() publish invalidations for readers.
    return RuntimeSettings(
        request.app.state.session_factory, redis=request.app.state.redis
    )


class PutSettingBody(BaseModel):
    value: Any


@router.get("")
async def list_settings(request: Request) -> JSONResponse:
    settings = await _store(request).list_all()
    return JSONResponse({"settings": settings})


@router.put("/{key}")
async def put_setting(key: str, body: PutSettingBody, request: Request) -> JSONResponse:
    if key not in DEFINITIONS:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": f"unknown setting: {key}"},
        )
    store = _store(request)
    try:
        value = await store.set(key, body.value, updated_by=request.state.actor_email)
    except SettingsError as e:
        await write_audit(
            request, action="setting_update", result="error",
            resource=f"setting:{key}", payload={"value": body.value}, error=str(e),
        )
        raise HTTPException(
            status_code=400, detail={"code": "validation", "message": str(e)}
        )
    await write_audit(
        request, action="setting_update", result="ok",
        resource=f"setting:{key}", payload={"value": value},
    )
    return JSONResponse({"key": key, "value": value, "overridden": True})


@router.delete("/{key}")
async def reset_setting(key: str, request: Request) -> JSONResponse:
    if key not in DEFINITIONS:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": f"unknown setting: {key}"},
        )
    store = _store(request)
    await store.reset(key, updated_by=request.state.actor_email)
    await write_audit(
        request, action="setting_reset", result="ok", resource=f"setting:{key}",
    )
    return JSONResponse({"key": key, "overridden": False})
