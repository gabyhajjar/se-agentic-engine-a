"""Data-fabric view: where each canonical key is minted and used.

- ``GET /api/dictionary/fabric`` — read-only, no audit. One entry per
  ``app.dictionary_keys`` row, cross-referenced against the LIVE
  ``app.table_registry`` rows in a single scan:

  - ``usages``    — every live registry column whose ``columns`` JSONB entry
    declares ``key: <name>`` (engine-less tables appear under engine
    ``"other"``);
  - ``minted_in`` — the live table whose *natural* pk_column is a usage of the
    key (the minting registry, e.g. ``partners`` for ``partner_id``); ``null``
    for external/platform minters (sfdc, tac, platform);
  - ``engines``   — sorted distinct non-null engine tags across all live
    registry rows, so the SPA can lay out the fabric grid.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import text
from starlette.responses import JSONResponse

router = APIRouter(prefix="/api/dictionary", tags=["dictionary"])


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


@router.get("/fabric")
async def get_fabric(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        key_rows = (
            await db.execute(
                text(
                    "SELECT name, pattern, sql_type, minted_by, description "
                    "FROM app.dictionary_keys ORDER BY name"
                )
            )
        ).mappings().all()
        reg_rows = (
            await db.execute(
                text(
                    "SELECT internal_name, engine, pk_column, pk_strategy, columns "
                    "FROM app.table_registry WHERE status = 'live' "
                    "ORDER BY internal_name"
                )
            )
        ).mappings().all()

    # ONE registry scan: engines, per-key usages, and the minting table.
    engines: set[str] = set()
    usages: dict[str, list[dict[str, Any]]] = {}
    minted_in: dict[str, dict[str, Any]] = {}
    for r in reg_rows:
        if r["engine"] is not None:
            engines.add(r["engine"])
        for c in _decode_columns(r["columns"]):
            key = c.get("key")
            if not key:
                continue
            is_pk = c.get("name") == r["pk_column"]
            usages.setdefault(key, []).append(
                {
                    "engine": r["engine"] if r["engine"] is not None else "other",
                    "table": r["internal_name"],
                    "column": c.get("name"),
                    "multi_value": bool(c.get("multi_value")),
                    "is_pk": is_pk,
                }
            )
            if is_pk and r["pk_strategy"] == "natural" and key not in minted_in:
                minted_in[key] = {
                    "table": r["internal_name"],
                    "engine": r["engine"] if r["engine"] is not None else "other",
                }

    keys = [
        {
            "name": k["name"],
            "pattern": k["pattern"],
            "sql_type": k["sql_type"],
            "minted_by": k["minted_by"],
            "description": k["description"],
            "minted_in": minted_in.get(k["name"]),
            "usages": usages.get(k["name"], []),
        }
        for k in key_rows
    ]
    return JSONResponse({"keys": keys, "engines": sorted(engines)})
