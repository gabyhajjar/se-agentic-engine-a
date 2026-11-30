"""Workflows overview (W2): the operational control room's data feed.

``GET /api/workflows`` → ``{"jobs": [{key, title, kind, last_run}]}``

- ``kind="background"`` — the worker's long-running roles.
- ``kind="trigger"``    — runnable jobs the portal can fire (rules scan,
  import runs per map, poll-all, prompts reload, taxonomy propagate).

``last_run`` is derived from the latest ``audit.events`` row per action key
(``sync_ingested``, ``nudges_sent``, ``import_completed`` / ``import_dry_run``,
``prompt_reload``, ``sync_poll_now``, ``taxonomy_propagate``) via ONE grouped
SQL query. Import triggers are per map; their last_run matches on the map's
target table (the importer stamps ``resource='table:<target>'``).

Read-only — no audit row (unprivileged inspection, like GET /api/tables).
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import bindparam, text
from starlette.responses import JSONResponse

router = APIRouter(prefix="/api/workflows", tags=["workflows"])

_LAST_RUN_ACTIONS = (
    "sync_ingested",
    "nudges_sent",
    "import_completed",
    "import_dry_run",
    "prompt_reload",
    "sync_poll_now",
    "taxonomy_propagate",
    "mbr_digest",
)

# Background worker roles: (key, title, last-run audit action or None).
_BACKGROUND_ROLES: tuple[tuple[str, str, str | None], ...] = (
    ("orchestrator", "Chat orchestrator (queue:incoming)", None),
    ("sync_detector", "Sync detector — SharePoint change polling", "sync_poll_now"),
    ("sync_ingester", "Sync ingester — workbook → Postgres", "sync_ingested"),
    ("sync_writeback", "Sync writeback — Postgres → SharePoint", None),
    ("rules_engine", "Rules engine — nudges & escalations", "nudges_sent"),
    ("dashboard_sweep", "Dashboard sweep — expired ephemerals", None),
)

# Global triggers: (key, title, last-run audit action).
_GLOBAL_TRIGGERS: tuple[tuple[str, str, str | None], ...] = (
    ("rules_scan", "Rules scan now", "nudges_sent"),
    ("poll_all", "Poll all tables now", "sync_poll_now"),
    ("prompts_reload", "Reload system prompt", "prompt_reload"),
    ("taxonomy_propagate", "Propagate taxonomy dropdowns", "taxonomy_propagate"),
    ("mbr", "MBR exception ledger", "mbr_digest"),
)


def _summary(payload: Any) -> str | None:
    """Compact human-scannable summary of an audit payload."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return payload[:200] or None
    if not isinstance(payload, dict) or not payload:
        return None
    parts = [f"{k}={payload[k]}" for k in sorted(payload)
             if isinstance(payload[k], (str, int, float, bool))]
    out = ", ".join(parts)
    return out[:200] or None


def _last_run(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    ts = row["ts"]
    return {
        "ts": ts.isoformat() if hasattr(ts, "isoformat") else ts,
        "result": row["result"],
        "summary": _summary(row["payload"]),
    }


@router.get("")
async def list_workflows(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        # ONE grouped query: newest audit row per (action, resource) for the
        # keys above; Python folds them per job below.
        audit_rows = (
            await db.execute(
                text(
                    "SELECT DISTINCT ON (action, resource) "
                    "       action, resource, ts, result, payload "
                    "  FROM audit.events "
                    " WHERE action IN :actions "
                    " ORDER BY action, resource, ts DESC"
                ).bindparams(bindparam("actions", expanding=True)),
                {"actions": list(_LAST_RUN_ACTIONS)},
            )
        ).mappings().all()
        maps = (
            await db.execute(
                text("SELECT name, enabled, spec FROM app.import_maps ORDER BY name")
            )
        ).mappings().all()

    def _newer(row: Any, cur: Any) -> bool:
        if cur is None or cur["ts"] is None:
            return True
        if row["ts"] is None:
            return False
        return row["ts"] > cur["ts"]

    # Newest row per action (across resources) for the global jobs…
    newest_by_action: dict[str, Any] = {}
    for r in audit_rows:
        if _newer(r, newest_by_action.get(r["action"])):
            newest_by_action[r["action"]] = r
    # …and newest import row per resource for the per-map triggers.
    import_by_resource: dict[str, Any] = {}
    for r in audit_rows:
        if r["action"] not in ("import_completed", "import_dry_run"):
            continue
        if _newer(r, import_by_resource.get(r["resource"])):
            import_by_resource[r["resource"]] = r

    jobs: list[dict[str, Any]] = []
    for key, title, action in _BACKGROUND_ROLES:
        jobs.append({
            "key": key, "title": title, "kind": "background",
            "last_run": _last_run(newest_by_action.get(action)
                                  if action else None),
        })
    for key, title, action in _GLOBAL_TRIGGERS:
        jobs.append({
            "key": key, "title": title, "kind": "trigger",
            "last_run": _last_run(newest_by_action.get(action)
                                  if action else None),
        })
    for m in maps:
        spec = m["spec"]
        if isinstance(spec, str):
            try:
                spec = json.loads(spec)
            except ValueError:
                spec = {}
        target = (spec or {}).get("target_table")
        jobs.append({
            "key": f"import:{m['name']}",
            "title": f"Import: {m['name']}"
                     + ("" if m["enabled"] else " (disabled)"),
            "kind": "trigger",
            "last_run": _last_run(import_by_resource.get(f"table:{target}")),
        })

    return JSONResponse({"jobs": jobs})
