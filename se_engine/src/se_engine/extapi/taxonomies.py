"""Read-only taxonomy listing for ``GET /v1/taxonomies`` (vocabulary respect).

Sibling engines integrating over /v1 must write values the dictionary's
runtime vocabulary allows (ground rule 10: vocabulary is runtime data, the DB
is the source of truth). This module serves that closed set: ACTIVE values
only — external consumers see exactly what the ingest/write validators
enforce, never the deactivated graveyard (the admin portal's
``/api/taxonomies`` shows both; that asymmetry is deliberate).

One of the two SQL-building modules in ``se_engine.extapi`` (with ``auth.py``);
``app.*``-only, allow-listed in ``ops/ci/check-import-boundaries.sh``.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

_VALUES_SQL = text(
    """
    SELECT taxonomy, value, sort
    FROM app.taxonomy_values
    WHERE active
    ORDER BY taxonomy, sort, value
    """
)

_USED_BY_SQL = text(
    "SELECT engine, columns FROM app.table_registry WHERE status = 'live'"
)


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


async def list_taxonomies(
    session_factory: async_sessionmaker, name: str | None = None
) -> dict[str, dict[str, Any]] | None:
    """All taxonomies (or one, when ``name`` is given) as
    ``{taxonomy: {"values": [str, ...], "used_by": [engine slug, ...]}}``.

    Values are ACTIVE only, in portal sort order. ``used_by`` is the engine
    tags of the live registry tables whose columns reference the taxonomy — the
    hook a per-engine consumer uses to filter to its own tenant. Returns
    ``None`` when ``name`` is given but names no active taxonomy."""
    async with session_factory() as db:
        rows = (await db.execute(_VALUES_SQL)).mappings().all()
        reg_rows = (await db.execute(_USED_BY_SQL)).mappings().all()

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
        group["values"].append(r["value"])

    if name is not None:
        if name not in out:
            return None
        return {name: out[name]}
    return out


__all__ = ["list_taxonomies"]
