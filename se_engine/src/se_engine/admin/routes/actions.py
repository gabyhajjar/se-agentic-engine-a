"""Action registry viewer + per-action kill switch (W2).

- ``GET /api/actions``        — every registered action with its metadata and
  the resolved ``actions.<name>.enabled`` runtime setting
- ``PUT /api/actions/{name}`` — toggle: ``enabled=false`` stores an override;
  ``enabled=true`` resets to the baseline (true)

Importing :mod:`se_engine.actions` (done in the admin composition root and
again here) registers every action AND its ``actions.<name>.enabled`` setting
definition, so RuntimeSettings can validate the keys in this process.
Enforcement lives in ``dispatch()`` (worker/MCP); this surface only reads and
writes the flag.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import JSONResponse

from se_engine.actions import REGISTRY, action_setting_key, action_verb
from se_engine.runtime_settings import RuntimeSettings

from ..route_helpers import write_audit

router = APIRouter(prefix="/api/actions", tags=["actions"])


def _store(request: Request) -> RuntimeSettings:
    # Per-request construction, matching routes/settings.py: the admin process
    # is a writer — no cache/listener needed; set()/reset() publish
    # invalidations for the reader processes.
    return RuntimeSettings(
        request.app.state.session_factory, redis=request.app.state.redis
    )


class ToggleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@router.get("")
async def list_actions(request: Request) -> JSONResponse:
    # One DB round trip for every override; enabled defaults true (fail open,
    # same semantics as dispatch()'s action_enabled).
    settings_rows = await _store(request).list_all()
    values: dict[str, Any] = {r["key"]: r["value"] for r in settings_rows}

    actions = []
    for name in sorted(REGISTRY):
        meta = REGISTRY[name].meta
        actions.append({
            "name": name,
            "description": meta.description,
            "verb": action_verb(name),
            "permission_template": meta.permission_template,
            "side_effects": meta.side_effects or [],
            "enabled": bool(values.get(action_setting_key(name), True)),
            "input_schema": meta.input_model.model_json_schema(),
        })
    return JSONResponse({"actions": actions})


@router.put("/{name}")
async def toggle_action(name: str, body: ToggleBody, request: Request) -> JSONResponse:
    if name not in REGISTRY:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": f"unknown action: {name}"},
        )
    store = _store(request)
    key = action_setting_key(name)
    if body.enabled:
        # Back to the baseline (true) — drop the override instead of storing
        # a redundant row.
        await store.reset(key, updated_by=request.state.actor_email)
    else:
        await store.set(key, False, updated_by=request.state.actor_email)

    await write_audit(
        request, action="action_toggle", result="ok",
        resource=f"action:{name}", payload={"enabled": body.enabled},
    )
    return JSONResponse({"name": name, "enabled": body.enabled})
