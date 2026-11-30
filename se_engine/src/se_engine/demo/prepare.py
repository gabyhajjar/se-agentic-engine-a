""""Prepare for the demo" — one idempotent reset that makes the Daily Brief
story true at the current wall clock.

Steps (each independent; failures are collected as warnings where safe):
  1. Regenerate every pilot workbook with the anchor = TODAY (sample_data's
     offset dates + hour-scale T() stamps recompute at this call).
  2. Upload each workbook onto its known Graph item id (same ids from
     SHAREPOINT_FILE_IDS — registered sheets keep working; the new
     eTag triggers re-ingest). Restore the SFDC import drop if it was
     archived by a previous import run.
  3. Force a detector poll so re-ingest starts immediately.
  4. DELETE all app.nudge_log rows (re-arms every nudge/digest cooldown;
     audit row in the same transaction).
  5. Delete the Webex spaces the bot created in previous demo runs (tracked
     in the Redis set ``demo:webex_spaces``) via the adapter. Pilot-scope
     note: ALL spaces on this stack are demo spaces (the whole dataset is
     fictional); before any multi-tenant use the sweep must be scoped to
     demo-provenance rooms.
  6. Ensure the public "Daily Brief" dashboard exists (seeded through the
     create_dashboard action as the se_manager persona).
  7. Write one audit row with the full report.

The pilots tree (generator + sample data) is baked into the image at
/app/pilots (override with PILOTS_DIR). The Graph item ids are NOT in the
source: they come from the secret SHAREPOINT_FILE_IDS, one line of JSON
{"Workbook.xlsx": "item id", ...}.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import structlog
from sqlalchemy import text

from se_engine import sharepoint as sp
from se_engine.actions import ActionContext
from se_engine.actions._shared import setting_or_default
from se_engine.actions.create_case_space import SPACES_TRACKING_KEY
from se_engine.audit import write_audit_event
from se_engine.config import get_settings
from se_engine.internal_auth import internal_headers
from .dashboard_seed import ensure_daily_brief_dashboard

log = structlog.get_logger(__name__)

DEFAULT_PILOTS_DIR = "/app/pilots"
# NOTE: must match the importer's DB-backed import-map drop_folder (portal-
# editable); the preflight below warns when they diverge is a post-demo item.
IMPORT_DROP = "Imports/SFDC"

# Registry columns the Daily Brief contract requires on a live stack (added at
# deploy via the portal structure editor / pilots/seeds/daily-brief-demo.sql).
CONTRACT_COLUMNS: dict[str, list[str]] = {
    "funnel": ["risk_flag", "risk_reason"],
    "activities": ["source_capture_id"],
    "tac_cases": ["cc_emails", "severity_since", "status_since"],
    "publications": ["url"],
}


@dataclass
class PrepareReport:
    contract_ok: bool = True
    aborted: bool = False
    anchor: str = ""
    workbooks_uploaded: list[str] = field(default_factory=list)
    import_drop_restored: bool = False
    poll: dict[str, Any] = field(default_factory=dict)
    nudge_log_truncated: bool = False
    spaces_deleted: list[str] = field(default_factory=list)
    dashboard: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    duration_ms: int = 0


def _pilots_dir() -> Path:
    return Path(os.getenv("PILOTS_DIR", DEFAULT_PILOTS_DIR))


def _load_generator() -> Any:
    """Import pilots/generate_workbooks.py from the baked-in pilots tree."""
    pilots = _pilots_dir()
    for p in (str(pilots), str(pilots.parent)):
        if p not in sys.path:
            sys.path.insert(0, p)
    import generate_workbooks  # noqa: PLC0415 — script module, path-injected
    return importlib.reload(generate_workbooks)


async def prepare_demo(
    *,
    session_factory: Any,
    redis: Any,
    audit: Any,
    authz: Any,
    table_registry: Any,
    runtime: Any,
    supervisor: Any,
    request_id: str,
    actor_email: str,
    recreate_dashboard: bool = False,
) -> PrepareReport:
    started = time.perf_counter()
    report = PrepareReport()
    settings = get_settings()

    # ── 0. contract preflight: the demo story quarantines at ingest unless
    # the LIVE dictionary/registry carry the Daily Brief contract. Fail FAST
    # and loudly instead of uploading rows that will silently vanish. ────────
    try:
        async with session_factory() as db:
            key_row = (
                await db.execute(
                    text("SELECT pattern FROM app.dictionary_keys WHERE name = 'case_id'")
                )
            ).first()
            if key_row is not None and "7,9" not in (key_row.pattern or ""):
                report.warnings.append(
                    "contract: app.dictionary_keys case_id pattern is "
                    f"{key_row.pattern!r} — 7-digit demo SRs will quarantine; "
                    "apply pilots/seeds/daily-brief-demo.sql"
                )
            tax_row = (
                await db.execute(
                    text(
                        "SELECT active FROM app.taxonomy_values "
                        "WHERE taxonomy = 'feedback_category' AND value = 'positive'"
                    )
                )
            ).first()
            if tax_row is None or not tax_row.active:
                report.warnings.append(
                    "contract: taxonomy feedback_category lacks an active "
                    "'positive' value — PartnerX feedback rows will quarantine; "
                    "apply pilots/seeds/daily-brief-demo.sql"
                )
            for table_name, needed in CONTRACT_COLUMNS.items():
                reg = (
                    await db.execute(
                        text(
                            "SELECT columns FROM app.table_registry "
                            "WHERE internal_name = :n"
                        ),
                        {"n": table_name},
                    )
                ).first()
                have = {
                    c.get("name")
                    for c in (
                        json.loads(reg.columns)
                        if reg is not None and isinstance(reg.columns, str)
                        else (reg.columns if reg is not None else [])
                    )
                }
                missing = [c for c in needed if c not in have]
                if missing:
                    report.warnings.append(
                        f"contract: registry {table_name} missing columns "
                        f"{missing} — add via the portal structure editor or "
                        "pilots/seeds/daily-brief-demo.sql"
                    )
    except Exception as e:  # noqa: BLE001 — preflight must never crash prepare
        report.warnings.append(f"contract preflight failed: {e}")
    if report.warnings:
        report.contract_ok = False
        report.aborted = True
        report.duration_ms = int((time.perf_counter() - started) * 1000)
        await audit.write(
            request_id=request_id, action="demo_prepare", result="error",
            actor_email=actor_email, resource="demo:daily-brief",
            payload={"aborted": True, "warnings": report.warnings},
            error="; ".join(report.warnings)[:500],
        )
        return report

    # ── 1. regenerate with anchor = now ─────────────────────────────────────
    gen = _load_generator()
    out_root = Path(tempfile.mkdtemp(prefix="demo-prep-", dir="/tmp"))
    generated: dict[str, Path] = gen.generate_all(out_root=out_root)
    report.anchor = str(gen.sample_data.ANCHOR)

    # ── 2. upload onto the known Graph item ids ─────────────────────────────
    known_files: dict[str, str] = {}
    try:
        known_files = json.loads(os.getenv("SHAREPOINT_FILE_IDS", "").strip() or "{}")
    except ValueError:
        report.warnings.append("SHAREPOINT_FILE_IDS is not valid JSON")
    if not known_files:
        report.warnings.append("SHAREPOINT_FILE_IDS is empty: no workbook can be uploaded")

    async def _upload_one(name: str, path: Path) -> None:
        entry = known_files.get(name)
        if name.startswith("sfdc_"):
            # Import drop: only restore when absent (an archived export must
            # not resurrect over a live one — same rule as upload_workbooks).
            try:
                children = await sp.list_folder(IMPORT_DROP, request_id=request_id)
                if not any(c["name"] == name for c in children):
                    await sp.upload_to_path(
                        f"{IMPORT_DROP}/{name}", path.read_bytes(),
                        request_id=request_id,
                    )
                    report.import_drop_restored = True
            except Exception as e:  # noqa: BLE001 — non-fatal for the demo
                report.warnings.append(f"import drop restore failed: {e}")
            return
        if entry is None:
            report.warnings.append(
                f"{name}: no Graph item id in SHAREPOINT_FILE_IDS"
            )
            return
        try:
            await sp.put_content(
                entry, path.read_bytes(), request_id=request_id
            )
            report.workbooks_uploaded.append(name)
        except Exception as e:  # noqa: BLE001 — keep going, report at the end
            report.warnings.append(f"{name}: upload failed: {e}")

    # Concurrent uploads — the sharepoint facade's limiter/pool governs the
    # actual Graph rate, so gathering here is safe and cuts ~9 serial round
    # trips down to the slowest one.
    import asyncio
    await asyncio.gather(
        *(
            _upload_one(name, path)
            for name, path in generated.items()
            if name.endswith(".xlsx")
        )
    )

    # ── 3. force a detector poll (re-ingest starts now) ─────────────────────
    try:
        poll_report = await supervisor.sync_detector.run_once(None)
        report.poll = {
            "tables_polled": poll_report.tables_polled,
            "changes_emitted": poll_report.changes_emitted,
        }
    except Exception as e:  # noqa: BLE001
        report.warnings.append(f"poll-now failed: {e}")

    # ── 4. re-arm nudges. DELETE, not TRUNCATE (app_rw holds DELETE but not
    # the separate TRUNCATE privilege), and the audit row commits in the SAME
    # transaction as the wipe (hard rule). ──────────────────────────────────
    try:
        async with session_factory() as db:
            await db.execute(text("DELETE FROM app.nudge_log"))
            await write_audit_event(
                db,
                request_id=request_id,
                service="worker",
                action="demo_prepare_nudge_reset",
                result="ok",
                actor_email=actor_email,
                resource="app.nudge_log",
                payload={"op": "delete_all"},
            )
            await db.commit()
        report.nudge_log_truncated = True
    except Exception as e:  # noqa: BLE001
        report.warnings.append(f"nudge_log reset failed: {e}")

    # ── 5. clean up demo-created Webex spaces ───────────────────────────────
    try:
        room_ids = [
            r.decode() if isinstance(r, bytes) else r
            for r in await redis.smembers(SPACES_TRACKING_KEY)
        ]
    except Exception as e:  # noqa: BLE001
        room_ids = []
        report.warnings.append(f"space tracking read failed: {e}")
    if room_ids:
        adapter_url = settings.ADAPTER_INTERNAL_URL.rstrip("/")
        async with httpx.AsyncClient(timeout=20.0) as http:
            for room_id in room_ids:
                try:
                    resp = await http.delete(
                        f"{adapter_url}/internal/webex/rooms/{room_id}",
                        headers=internal_headers(),
                    )
                    resp.raise_for_status()
                    report.spaces_deleted.append(room_id)
                    await redis.srem(SPACES_TRACKING_KEY, room_id)
                except Exception as e:  # noqa: BLE001
                    report.warnings.append(f"space {room_id}: delete failed: {e}")

    # ── 6. ensure the Daily Brief dashboard ─────────────────────────────────
    try:
        async with session_factory() as db:
            owner = (
                await db.execute(
                    text(
                        """
                        SELECT u.id, u.webex_email
                        FROM app.users u
                        JOIN app.user_roles ur ON ur.user_id = u.id
                        WHERE ur.role_name = 'se_manager' AND u.active
                        ORDER BY u.id LIMIT 1
                        """
                    )
                )
            ).first()
        if owner is None:
            report.warnings.append(
                "no active se_manager user — dashboard seeding skipped"
            )
        else:
            quarter = str(await setting_or_default(runtime, "brief.quarter", "FY26Q4"))
            se_email = str(
                await setting_or_default(runtime, "brief.se_email", "ghajjar@cisco.com")
            )
            title = str(
                await setting_or_default(runtime, "brief.dashboard_title", "Daily Brief")
            )
            ctx = ActionContext(
                actor_email=owner.webex_email,
                actor_user_id=owner.id,
                request_id=request_id,
                session_id="demo-prepare",
                prompt_id=None,
                session_factory=session_factory,
                redis=redis,
                audit=audit,
                authz=authz,
                table_registry=table_registry,
                writeback_maxlen=settings.REDIS_STREAM_WRITEBACK_MAXLEN,
                audit_service="worker",
                runtime=runtime,
            )
            report.dashboard = await ensure_daily_brief_dashboard(
                ctx,
                title=title,
                quarter=quarter,
                se_email=se_email,
                recreate=recreate_dashboard,
            )
    except Exception as e:  # noqa: BLE001
        report.warnings.append(f"dashboard seeding failed: {e}")

    report.duration_ms = int((time.perf_counter() - started) * 1000)

    # ── 7. audit ────────────────────────────────────────────────────────────
    await audit.write(
        request_id=request_id,
        action="demo_prepare",
        result="ok" if not report.warnings else "error",
        actor_email=actor_email,
        resource="demo:daily-brief",
        payload={
            "contract_ok": report.contract_ok,
            "anchor": report.anchor,
            "workbooks_uploaded": report.workbooks_uploaded,
            "import_drop_restored": report.import_drop_restored,
            "poll": report.poll,
            "nudge_log_truncated": report.nudge_log_truncated,
            "spaces_deleted": report.spaces_deleted,
            "dashboard": report.dashboard,
            "warnings": report.warnings,
            "duration_ms": report.duration_ms,
        },
        error="; ".join(report.warnings)[:500] if report.warnings else None,
    )
    log.info(
        "demo_prepare_done",
        request_id=request_id,
        anchor=report.anchor,
        uploaded=len(report.workbooks_uploaded),
        warnings=len(report.warnings),
        duration_ms=report.duration_ms,
    )
    return report
