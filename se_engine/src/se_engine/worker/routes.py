"""The worker's internal HTTP surface (binds internal ``:8000`` — never public).

Routes:

- ``GET  /healthz``  → ``200 {"status": "ok"}`` (liveness; the background loops
  self-heal, so a deep DB/Redis probe is intentionally not gated here).
- ``GET  /metrics``  → Prometheus exposition for every in-process collector
  (orchestrator + sync + circuit + sharepoint).
- ``POST /internal/sharepoint/list-files``  → ``se_engine.sharepoint.list_files``
- ``POST /internal/sharepoint/content``      → ``se_engine.sharepoint.stream_content``
- ``POST /internal/sharepoint/add-column``   → ``se_engine.sharepoint.add_column``
- ``POST /internal/prompts/reload``          → prompt-library reload
- ``POST /internal/authz/flush``             → authz Redis-cache invalidation
- ``POST /internal/sync/poll-now``           → run the detector ``Poller`` now
- ``POST /internal/sync/reingest``           → force a ``queue:sync`` re-ingest
- ``POST /internal/sync/dlq-replay``         → move ``dlq:<stream>`` → ``<stream>``
- ``POST /internal/bulk-insert``             → batch validated inserts, all-or-nothing (Lane L)
- ``POST /internal/rules/preview``           → run ONE rule, return findings, send nothing
- ``POST /internal/interactions/scan-now``   → run interaction leg(s) now, ignoring kill switches (Lane N)
- ``POST /internal/schema/add-column``       → ALTER data.<table> ADD COLUMN (W1 editor)
- ``POST /internal/sheets/create``           → new sheet w/ headers + dropdowns in a workbook
- ``POST /internal/sheets/rename-header``    → rename a header cell in a sheet
- ``POST /internal/taxonomies/propagate``    → rewrite ``_Lists`` dropdowns after a taxonomy edit

The ``/internal/sharepoint/*`` trio is the **Graph-backed registration surface**
the ``admin`` process must call: hard-rule-7 forbids ``admin`` (and everything but
``se_engine.sharepoint``) from reaching Microsoft Graph, so admin's table-register
wizard lists files, pulls workbook bytes for schema inference, and adds a
surrogate-key column **through these worker endpoints** over the docker network.

The ``/internal/sync/*`` trio is the same pattern for the **sync controls**: the
old ``sync-detector`` / ``sync-ingester`` / ``sync-writeback`` containers are
folded into this worker (P2), so admin's poll-now / reingest / DLQ-replay buttons
POST here instead of to those deleted hosts. Each handler is a THIN adapter over
the in-process ``se_engine.sync`` roles the supervisor already runs (the detector
``Poller``) plus Redis, never a second copy of that logic.

Prompt-reload and authz-flush live here because the **worker owns the orchestrator
+ prompt library** (only this process can hot-swap the in-memory prompt index) and
the ``Authz`` Redis cache the orchestrator reads. The public edge routes
``/internal/admin/prompts/reload`` and ``/internal/admin/authz/flush`` (basic-auth,
served by ``admin``) should forward to these worker endpoints over the internal
network — the F4b "portal calls other services' /admin/* endpoints" pattern.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel
from ulid import ULID

from se_engine import sharepoint as sp
from se_engine.dictionary import build_runtime_validator
from se_engine.prompt_store import get_prompt_store
from se_engine.secure_query import IdentifierError
from se_engine.sharepoint import AddColumnRequest
from se_engine.sync.bulk import MAX_BULK_ROWS, BulkInserter
from se_engine.sync.interactions import LEGS as INTERACTION_LEGS

log = structlog.get_logger(__name__)

router = APIRouter()


# ── helpers ──────────────────────────────────────────────────────────────────


def _request_id(request: Request, body: dict[str, Any] | None = None) -> str:
    if body and isinstance(body.get("request_id"), str) and body["request_id"]:
        return body["request_id"]
    return request.headers.get("X-Request-ID") or str(ULID())


def _actor_email(request: Request, body: dict[str, Any] | None) -> str:
    if body and isinstance(body.get("actor_email"), str) and body["actor_email"]:
        return body["actor_email"]
    return request.headers.get("X-Actor-Email") or "admin@local"


def _sp_http_error(e: Exception) -> HTTPException:
    """Map ``se_engine.sharepoint`` error types to the HTTP shape the old
    sharepoint-gateway exposed, so admin's repointed client sees the same codes."""
    if isinstance(e, sp.Throttled):
        return HTTPException(
            status_code=429,
            detail={"code": "throttled", "retry_after_seconds": e.retry_after_seconds},
            headers={"Retry-After": str(e.retry_after_seconds)},
        )
    if isinstance(e, sp.NotFound):
        return HTTPException(status_code=404, detail={"code": "not_found", "message": str(e)})
    if isinstance(e, sp.InputError):
        return HTTPException(status_code=400, detail={"code": "input", "message": str(e)})
    if isinstance(e, sp.AuthError):
        return HTTPException(status_code=502, detail={"code": "auth", "message": str(e)})
    if isinstance(e, sp.Upstream):
        return HTTPException(
            status_code=e.status or 502, detail={"code": "upstream", "message": str(e)}
        )
    log.exception("sharepoint_internal_error", error=str(e))
    return HTTPException(status_code=500, detail={"code": "internal"})


# ── request bodies ───────────────────────────────────────────────────────────


class ContentBody(BaseModel):
    file_id: str
    request_id: str | None = None


class AddColumnBody(BaseModel):
    file_id: str
    sheet: str = "Sheet1"
    column_name: str
    fill: str = "sequential_int"
    request_id: str | None = None


class AuthzFlushBody(BaseModel):
    actor_email: str | None = None
    email: str | None = None
    all: bool = False


# ── health / metrics ─────────────────────────────────────────────────────────


@router.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@router.get("/metrics")
async def metrics_endpoint() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


# ── /internal/sharepoint/* (the Graph-backed registration surface) ───────────


@router.post("/internal/sharepoint/list-files")
async def sharepoint_list_files(request: Request) -> JSONResponse:
    rid = _request_id(request)
    try:
        files = await sp.list_files(request_id=rid)
    except Exception as e:
        raise _sp_http_error(e) from e
    return JSONResponse(
        {"files": [f.model_dump(exclude_none=True) for f in files]},
        headers={"X-Request-ID": rid},
    )


@router.post("/internal/sharepoint/content")
async def sharepoint_content(body: ContentBody, request: Request) -> Response:
    rid = _request_id(request, body.model_dump())
    buf = bytearray()
    try:
        async for chunk in sp.stream_content(body.file_id, request_id=rid):
            buf.extend(chunk)
    except Exception as e:
        raise _sp_http_error(e) from e
    return Response(
        content=bytes(buf),
        media_type="application/octet-stream",
        headers={"X-Request-ID": rid},
    )


@router.post("/internal/sharepoint/add-column")
async def sharepoint_add_column(body: AddColumnBody, request: Request) -> JSONResponse:
    rid = _request_id(request, body.model_dump())
    try:
        resp = await sp.add_column(
            body.file_id,
            AddColumnRequest(sheet=body.sheet, column_name=body.column_name, fill=body.fill),
            request_id=rid,
        )
    except Exception as e:
        raise _sp_http_error(e) from e
    return JSONResponse(resp.model_dump(exclude_none=True), headers={"X-Request-ID": rid})


# ── /internal/prompts/reload (worker owns the prompt library) ────────────────


@router.post("/internal/prompts/reload")
async def prompts_reload(request: Request) -> JSONResponse:
    """Re-read the system prompt file and atomically swap it into the engine.

    The orchestrator reads the active prompt from the same process-wide
    :class:`~se_engine.prompt_store.PromptStore` singleton, so a successful reload
    takes effect on the very next CIRCUIT call — no restart required.
    """
    try:
        body = await request.json()
    except Exception:
        body = None
    body = body if isinstance(body, dict) else None

    rid = _request_id(request, body)
    actor_email = _actor_email(request, body)
    audit = request.app.state.audit
    settings = request.app.state.settings

    store = get_prompt_store(settings.SYSTEM_PROMPT_PATH, settings.DEFAULT_SYSTEM_PROMPT)
    status = store.reload()
    payload = {"status": "reloaded", **status}

    await audit.write(
        request_id=rid,
        action="prompt_reload",
        result="ok",
        actor_email=actor_email,
        resource=f"prompts:{status.get('path')}",
        payload=payload,
    )
    log.info(
        "prompts_reload",
        request_id=rid,
        actor_email=actor_email,
        source=status.get("source"),
        chars=status.get("chars"),
    )
    return JSONResponse(payload, headers={"X-Request-ID": rid})


# ── /internal/authz/flush (worker owns the authz Redis cache) ────────────────


@router.post("/internal/authz/flush")
async def authz_flush(request: Request) -> JSONResponse:
    """Invalidate the Redis-backed authz cache. Body ``{"email": "..."}`` for one
    user or ``{"all": true}`` for every ``authz:user:*`` key; ``?email=``/``?all=``
    query forms also accepted for ops-script use."""
    try:
        raw_body = await request.json()
    except Exception:
        raw_body = {}
    body = AuthzFlushBody.model_validate(raw_body) if raw_body else AuthzFlushBody()

    if body.email is None and not body.all:
        q_email = request.query_params.get("email")
        q_all = request.query_params.get("all")
        if q_email:
            body.email = q_email
        elif q_all and q_all.lower() in {"1", "true", "yes"}:
            body.all = True

    rid = _request_id(request, raw_body if isinstance(raw_body, dict) else None)
    actor_email = _actor_email(request, raw_body if isinstance(raw_body, dict) else None)
    authz = request.app.state.authz
    audit = request.app.state.audit

    if not body.email and not body.all:
        await audit.write(
            request_id=rid, action="authz_flush", result="error",
            actor_email=actor_email, error="must supply email or all=true",
        )
        return JSONResponse(
            {"code": "validation", "message": "supply email or all=true"},
            status_code=400, headers={"X-Request-ID": rid},
        )

    target = body.email if body.email else "*all*"
    await authz.invalidate(body.email)
    await audit.write(
        request_id=rid, action="authz_flush", result="ok", actor_email=actor_email,
        resource=f"authz:user:{target}", payload={"email": body.email, "all": body.all},
    )
    log.info("authz_flush", request_id=rid, actor_email=actor_email, target=target)
    return JSONResponse({"status": "ok", "target": target}, headers={"X-Request-ID": rid})


# ── /internal/sync/* (admin's poll-now / reingest / DLQ-replay controls) ─────
#
# HARD-RULE 7 corollary: admin never reaches SharePoint/Graph or the sync
# internals directly. It POSTs here; the worker (the sole Graph caller) runs the
# in-process se_engine.sync roles. Kept THIN: reuse the supervisor's running
# Poller and Redis rather than re-implementing detection/ingestion here.

# Default when the detector's Settings isn't reachable from the route.
_SYNC_STREAM_DEFAULT = "queue:sync"
# Parent streams a DLQ entry may be replayed onto — guards dlq-replay against
# XADDing arbitrary Redis keys supplied in the request body.
_KNOWN_PARENT_STREAMS = {
    "queue:incoming",
    "queue:outgoing",
    "queue:sync",
    "queue:writeback",
}


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = None
    return body if isinstance(body, dict) else {}


@router.post("/internal/sync/poll-now")
async def sync_poll_now(request: Request) -> JSONResponse:
    """Run the detector's change-detection cycle NOW — for one table (body
    ``{"table": "..."}``) or every live table (empty body). Reuses the
    supervisor's running ``Poller`` so it diffs the real SharePoint eTag and
    emits to ``queue:sync`` exactly like the scheduled cron would."""
    body = await _json_body(request)
    rid = _request_id(request, body)
    actor_email = _actor_email(request, body)
    table = body.get("table")
    table = table if isinstance(table, str) and table else None

    poller = request.app.state.supervisor.sync_detector
    report = await poller.run_once(table)
    result = asdict(report)

    await request.app.state.audit.write(
        request_id=rid, action="sync_poll_now", result="ok",
        actor_email=actor_email,
        resource=f"table:{table}" if table else "table:*",
        payload={
            "table": table,
            "tables_polled": report.tables_polled,
            "changes_emitted": report.changes_emitted,
        },
    )
    log.info("sync_poll_now", request_id=rid, actor_email=actor_email,
             table=table or "*", changes_emitted=report.changes_emitted)
    return JSONResponse(result, headers={"X-Request-ID": rid})


@router.post("/internal/ragaas/backfill")
async def ragaas_backfill(request: Request) -> JSONResponse:
    """Reconcile flagged table(s) against the RAGaaS collection (P8-7 R2.4):
    enqueue re-publish events for every current row and delete events for
    every stray ledger doc; an opted-out table backfills to pure deletion
    (the invariant-4 bulk path). Body ``{"table": "<name>"}`` for one table,
    empty body for all flagged tables."""
    from se_engine.ragaas import backfill as _ragaas_backfill
    from se_engine.ragaas import loaders as _ragaas_loaders
    from se_engine.ragaas.client import get_client as _ragaas_client

    body = await _json_body(request)
    rid = _request_id(request, body)
    consumer = getattr(request.app.state.supervisor, "ragaas_publisher", None)
    if consumer is None:
        raise HTTPException(status_code=503, detail={"code": "unavailable",
                                                     "message": "ragaas publisher not wired"})
    try:
        client = consumer._client or await _ragaas_client()
    except Exception as e:
        raise HTTPException(status_code=503, detail={
            "code": "unavailable", "message": f"ragaas client unavailable: {e}"})
    table = body.get("table")
    tables = ([table] if isinstance(table, str) and table
              else await _ragaas_loaders.list_flagged_tables(consumer.factory))
    results = []
    for t in tables:
        results.append(await _ragaas_backfill.backfill_table(
            consumer.factory, consumer.redis, client, t, request_id=rid))
    await consumer.audit.write(
        request_id=rid, action="ragaas_backfill", result="ok",
        resource=",".join(f"table:{t}" for t in tables) or "table:*",
        payload={"results": results},
    )
    return JSONResponse({"results": results}, headers={"X-Request-ID": rid})


@router.get("/internal/ragaas/status")
async def ragaas_status(request: Request) -> JSONResponse:
    """The tenant's ingestion ledger, verbatim (P8-7): every docid + pipeline
    state. The one instrument that distinguishes 'acked' from 'indexed'."""
    from se_engine.ragaas.client import get_client as _ragaas_client

    consumer = getattr(request.app.state.supervisor, "ragaas_publisher", None)
    if consumer is None:
        raise HTTPException(status_code=503, detail={"code": "unavailable",
                                                     "message": "ragaas publisher not wired"})
    try:
        client = consumer._client or await _ragaas_client()
        docs = await client.ingest_status()
    except Exception as e:
        raise HTTPException(status_code=503, detail={
            "code": "unavailable", "message": f"ragaas status unavailable: {e}"})
    return JSONResponse({"documents": [d.model_dump() for d in docs]})


@router.get("/internal/ragaas/verify")
async def ragaas_verify(request: Request) -> JSONResponse:
    """Drift check (P8-7 R2.7): DB pks vs ledger docids per flagged table.
    Prints a verify_matrix-style PASS/FAIL — the ops/ragaas-verify core."""
    from se_engine.ragaas import backfill as _ragaas_backfill
    from se_engine.ragaas.client import get_client as _ragaas_client

    consumer = getattr(request.app.state.supervisor, "ragaas_publisher", None)
    if consumer is None:
        raise HTTPException(status_code=503, detail={"code": "unavailable",
                                                     "message": "ragaas publisher not wired"})
    try:
        client = consumer._client or await _ragaas_client()
    except Exception as e:
        raise HTTPException(status_code=503, detail={
            "code": "unavailable", "message": f"ragaas client unavailable: {e}"})
    report = await _ragaas_backfill.verify_tables(consumer.factory, client)
    return JSONResponse(report)


@router.post("/internal/rules/scan-now")
async def rules_scan_now(request: Request) -> JSONResponse:
    """Run a rules-engine scan NOW (P8-4) — the on-stage demo trigger. Reuses
    the supervisor's running engine so cooldowns, settings, and the audit
    trail behave exactly like the scheduled scan."""
    body = await _json_body(request)
    rid = _request_id(request, body)
    engine = getattr(request.app.state.supervisor, "rules_engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail={"code": "unavailable",
                                                     "message": "rules engine not wired"})
    report = await engine.scan_once(request_id=rid)
    return JSONResponse(asdict(report), headers={"X-Request-ID": rid})


@router.post("/internal/interactions/scan-now")
async def interactions_scan_now(request: Request) -> JSONResponse:
    """Run InteractionsScanner leg(s) NOW (Lane N), ignoring the master and
    per-leg kill switches — explicit human intent. Body ``{"leg": "<name>"}``
    for one leg, empty body for all six. Returns per-leg counts
    ``{leg: {candidates, delivered, suppressed}}``. Thin adapter over the
    supervisor's running instance so cooldowns, settings, and audit behave
    exactly like the scheduled scan."""
    body = await _json_body(request)
    rid = _request_id(request, body)
    scanner = getattr(request.app.state.supervisor, "interactions_scanner", None)
    if scanner is None:
        raise HTTPException(status_code=503, detail={"code": "unavailable",
                                                     "message": "interactions scanner not wired"})
    leg = body.get("leg")
    legs: tuple[str, ...] | None = None
    if leg is not None:
        if not isinstance(leg, str) or leg not in INTERACTION_LEGS:
            raise HTTPException(status_code=400, detail={
                "code": "validation",
                "message": f"unknown leg {leg!r}; one of {list(INTERACTION_LEGS)}",
            })
        legs = (leg,)
    report = await scanner.run_legs(legs, request_id=rid)
    return JSONResponse(report, headers={"X-Request-ID": rid})


@router.post("/internal/import/run")
async def import_run(request: Request) -> JSONResponse:
    """Run an import map NOW (P8-3): body ``{"map": "sfdc_funnel"}``. Consumes
    matching files from the map's SharePoint drop folder, rewrites the target
    table's sheet in the master workbook (imported rows win, human-curated
    columns preserved, dirty rows quarantined + reported), archives the export
    to ``processed/``, then triggers an immediate poll of the target table so
    the change ingests without waiting for the cron."""
    body = await _json_body(request)
    rid = _request_id(request, body)
    actor_email = _actor_email(request, body)
    map_name = body.get("map")
    if not isinstance(map_name, str) or not map_name:
        raise HTTPException(status_code=400, detail={"code": "validation",
                                                     "message": "body.map required"})
    importer = getattr(request.app.state, "importer", None)
    if importer is None:
        raise HTTPException(status_code=503, detail={"code": "unavailable",
                                                     "message": "importer not wired"})
    dry_run = bool(body.get("dry_run"))
    summary = await importer.run(
        map_name, actor_email=actor_email, request_id=rid, dry_run=dry_run
    )

    # Ingest the rewritten sheet immediately (same in-process poller as poll-now).
    # A dry run wrote nothing, so there is nothing to ingest.
    if summary.get("result") == "ok" and not dry_run:
        target = summary.get("target") or "funnel"
        try:
            await request.app.state.supervisor.sync_detector.run_once(target)
        except Exception as e:  # the cron will catch up if this fails
            log.warning("import_post_poll_failed", table=target, error=str(e))

    log.info("import_run", request_id=rid, actor_email=actor_email,
             map=map_name, result=summary.get("result"))
    return JSONResponse(summary, headers={"X-Request-ID": rid})


class BulkInsertBody(BaseModel):
    table: str
    rows: list[Any]
    actor_email: str | None = None
    request_id: str | None = None
    dry_run: bool = False


def _dictionary_validator(app: Any) -> Any:
    """The runtime dictionary validator, built once per process and cached on
    ``app.state`` (same DB-backed instance semantics as the ingester's)."""
    v = getattr(app.state, "dictionary_validator", None)
    if v is None:
        v = build_runtime_validator(app.state.session_factory)
        app.state.dictionary_validator = v
    return v


@router.post("/internal/bulk-insert")
async def bulk_insert(body: BulkInsertBody, request: Request) -> JSONResponse:
    """Batch validated inserts (Lane L): up to MAX_BULK_ROWS rows into one live
    table, validated row-by-row (secure_query coercion + runtime dictionary —
    the ingester's combo), written ALL-OR-NOTHING in a single transaction with
    ONE batch audit row, then one ``queue:writeback`` event per row. Authz is
    re-checked here exactly like the writeback processor re-checks (verb
    ``write`` on ``table:<t>:write``). ``dry_run`` validates and writes
    nothing."""
    rid = _request_id(request, body.model_dump())
    actor_email = _actor_email(request, body.model_dump())
    audit = request.app.state.audit

    if not body.rows:
        return JSONResponse(
            {"code": "validation", "message": "rows must be a non-empty list"},
            status_code=400, headers={"X-Request-ID": rid},
        )
    if len(body.rows) > MAX_BULK_ROWS:
        return JSONResponse(
            {"code": "validation",
             "message": f"too many rows ({len(body.rows)} > {MAX_BULK_ROWS})"},
            status_code=400, headers={"X-Request-ID": rid},
        )

    # Live registry entry — refresh first so newly-registered tables are
    # visible (same pattern as the chat inserter).
    registry = request.app.state.table_registry
    async with request.app.state.session_factory() as db:
        await registry.refresh(db)
    try:
        entry = registry.get(body.table)
    except IdentifierError as e:
        return JSONResponse(
            {"code": "not_found", "message": str(e)},
            status_code=404, headers={"X-Request-ID": rid},
        )

    # Re-check authz the way the writeback processor does: verb 'write' on the
    # verb-suffixed resource. Denial is terminal — breadcrumb + 403.
    resource = f"table:{body.table}:write"
    if not await request.app.state.authz.allows(actor_email, "write", resource):
        await audit.write(
            request_id=rid, action="bulk_insert_denied", result="denied",
            actor_email=actor_email, resource=f"table:{body.table}",
            payload={"rows": len(body.rows)},
            error=f"missing write on {resource}",
        )
        return JSONResponse(
            {"code": "denied", "message": "not permitted"},
            status_code=403, headers={"X-Request-ID": rid},
        )

    inserter = BulkInserter(
        request.app.state.session_factory,
        registry,
        request.app.state.redis,
        validator=_dictionary_validator(request.app),
        writeback_maxlen=getattr(
            request.app.state.settings, "REDIS_STREAM_WRITEBACK_MAXLEN", 10_000
        ),
    )
    report = await inserter.run(
        entry, body.rows, actor_email=actor_email, request_id=rid,
        dry_run=body.dry_run,
    )

    if report.result == "dry_run":
        return JSONResponse(
            {"result": "dry_run", "rows": report.rows, "valid": report.valid,
             "errors": report.errors},
            headers={"X-Request-ID": rid},
        )
    if report.result == "error":
        # Nothing was written; fire-and-forget breadcrumb with the summary.
        await audit.write(
            request_id=rid, action="bulk_insert", result="error",
            actor_email=actor_email, resource=f"table:{body.table}",
            payload={"rows": report.rows, "valid": report.valid,
                     "error_count": len(report.errors),
                     "errors": report.errors[:25]},
            error=f"{len(report.errors)} row error(s); nothing written",
        )
        return JSONResponse(
            {"result": "error", "rows": report.rows, "valid": report.valid,
             "errors": report.errors},
            status_code=422, headers={"X-Request-ID": rid},
        )

    # ok — the batch audit row was written in the insert transaction.
    log.info("bulk_insert", request_id=rid, actor_email=actor_email,
             table=body.table, rows=report.rows)
    return JSONResponse(
        {"result": "ok", "rows": report.rows, "pks": report.pks},
        headers={"X-Request-ID": rid},
    )


@router.post("/internal/sync/reingest")
async def sync_reingest(request: Request) -> JSONResponse:
    """Force a fresh re-ingest of one live table, bypassing the eTag/last_seen
    gate. Enqueues a ``queue:sync`` event with an empty eTag — which the ingester
    never treats as "no change" — so it re-downloads the workbook and re-diffs
    against ``data.<table>`` even when SharePoint is unchanged. ``last_seen_etag``
    is reconciled to the real value on the next scheduled poll."""
    body = await _json_body(request)
    rid = _request_id(request, body)
    actor_email = _actor_email(request, body)
    audit = request.app.state.audit

    table = body.get("table")
    if not isinstance(table, str) or not table:
        return JSONResponse(
            {"code": "validation", "message": "table is required"},
            status_code=400, headers={"X-Request-ID": rid},
        )

    poller = request.app.state.supervisor.sync_detector
    # Fresh, single-table registry read (status='live' only). Reuses the
    # detector's own loader so reingest and the cron path stay in lockstep and no
    # raw app.* SQL is built in this (non-secure_query) module.
    rows = await poller._load_live(table)
    if not rows:
        await audit.write(
            request_id=rid, action="sync_reingest", result="error",
            actor_email=actor_email, resource=f"table:{table}",
            error="unknown or non-live table",
        )
        return JSONResponse(
            {"code": "not_found", "message": f"no live table {table!r}"},
            status_code=404, headers={"X-Request-ID": rid},
        )
    row = rows[0]

    stream = getattr(poller.settings, "SYNC_STREAM", _SYNC_STREAM_DEFAULT)
    maxlen = getattr(poller.settings, "REDIS_STREAM_SYNC_MAXLEN", 10_000)
    new_id = await request.app.state.redis.xadd(
        stream,
        {
            "request_id": rid,
            "file_id": row.sharepoint_file_id,
            "internal_name": table,
            "etag": "",  # force: never equals last_seen_etag → ingester re-pulls
            "last_modified": "",
            "detected_at": datetime.now(timezone.utc).isoformat(),
        },
        maxlen=maxlen,
        approximate=True,
    )
    new_id = new_id.decode() if isinstance(new_id, bytes) else new_id

    await audit.write(
        request_id=rid, action="sync_reingest", result="ok",
        actor_email=actor_email, resource=f"table:{table}",
        payload={"file_id": row.sharepoint_file_id, "stream": stream, "id": new_id},
    )
    log.info("sync_reingest", request_id=rid, actor_email=actor_email,
             table=table, stream=stream, id=new_id)
    return JSONResponse(
        {"status": "queued", "table": table, "stream": stream,
         "id": new_id, "file_id": row.sharepoint_file_id},
        headers={"X-Request-ID": rid},
    )


# ── /internal/rules/preview + W1 structure-editor surface ────────────────────
#
# Same hard-rule-7 pattern as /internal/sharepoint/*: the admin portal's
# dictionary/structure editor and rules screens POST here; the worker owns the
# app_owner DDL engine (schema_writer), the Graph write path, and the running
# rules engine.


@router.post("/internal/rules/preview")
async def rules_preview(request: Request) -> JSONResponse:
    """Run ONE rule (enabled or not) and return its findings — no cooldown,
    no delivery, no nudge_log, no audit. Body ``{"rule": "<name>"}``."""
    body = await _json_body(request)
    rid = _request_id(request, body)
    rule = body.get("rule")
    if not isinstance(rule, str) or not rule:
        raise HTTPException(status_code=400, detail={"code": "validation",
                                                     "message": "body.rule required"})
    engine = getattr(request.app.state.supervisor, "rules_engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail={"code": "unavailable",
                                                     "message": "rules engine not wired"})
    try:
        findings = await engine.preview(rule)
    except KeyError:
        raise HTTPException(status_code=404, detail={"code": "not_found",
                                                     "message": f"no rule {rule!r}"})
    except IdentifierError as e:
        raise HTTPException(status_code=400, detail={"code": "identifier",
                                                     "message": str(e)})
    return JSONResponse({"rule": rule, "findings": findings},
                        headers={"X-Request-ID": rid})


class SchemaAddColumnBody(BaseModel):
    table: str
    name: str
    sql_type: str
    nullable: bool = True
    request_id: str | None = None


@router.post("/internal/schema/add-column")
async def schema_add_column(body: SchemaAddColumnBody, request: Request) -> JSONResponse:
    """``ALTER TABLE data.<table> ADD COLUMN IF NOT EXISTS`` under the same
    app_owner engine the ingester's DDL uses. Live-table adds are nullable-only
    (enforced by SchemaWriter). The registry JSONB update stays with the caller
    (admin) so the portal's audit row covers the whole add-column operation."""
    rid = _request_id(request, body.model_dump())
    actor_email = _actor_email(request, body.model_dump())
    writer = getattr(request.app.state.supervisor, "schema_writer", None)
    if writer is None:
        raise HTTPException(status_code=503, detail={"code": "unavailable",
                                                     "message": "schema writer not wired"})
    try:
        added = await writer.add_column(body.table, body.name, body.sql_type,
                                        nullable=body.nullable)
    except ValueError as e:
        raise HTTPException(status_code=400, detail={"code": "validation",
                                                     "message": str(e)})
    await request.app.state.audit.write(
        request_id=rid, action="schema_add_column", result="ok",
        actor_email=actor_email, resource=f"table:{body.table}",
        payload={"column": body.name, "sql_type": body.sql_type, "added": added},
    )
    log.info("schema_add_column", request_id=rid, table=body.table,
             column=body.name, added=added)
    return JSONResponse({"status": "ok", "table": body.table,
                         "column": body.name, "added": added},
                        headers={"X-Request-ID": rid})


class SheetCreateBody(BaseModel):
    file_id: str
    sheet_name: str
    headers: list[str]
    dropdowns: dict[str, str] | None = None  # header -> taxonomy name
    tab_color: str | None = None
    request_id: str | None = None


class RenameHeaderBody(BaseModel):
    file_id: str
    sheet: str
    old: str
    new: str
    request_id: str | None = None


async def _active_taxonomy_values(db_factory: Any, names: set[str]) -> dict[str, list[str]]:
    """Active values per taxonomy, sorted — the write layer never reads the DB."""
    from sqlalchemy import text as _text

    out: dict[str, list[str]] = {}
    async with db_factory() as db:
        for name in sorted(names):
            res = await db.execute(
                _text("SELECT value FROM app.taxonomy_values "
                      "WHERE taxonomy = :t AND active ORDER BY sort, value"),
                {"t": name},
            )
            out[name] = [r[0] for r in res.all()]
    return out


@router.post("/internal/sheets/create")
async def sheets_create(body: SheetCreateBody, request: Request) -> JSONResponse:
    """Create a new data sheet (headers + taxonomy dropdowns backed by the
    hidden ``_Lists`` sheet) in an existing workbook — the new-table-from-portal
    path. Taxonomy values are resolved from ``app.taxonomy_values`` here."""
    rid = _request_id(request, body.model_dump())
    actor_email = _actor_email(request, body.model_dump())
    lists: dict[str, list[str]] = {}
    if body.dropdowns:
        lists = await _active_taxonomy_values(
            request.app.state.session_factory, set(body.dropdowns.values())
        )
    try:
        await sp.create_sheet(
            body.file_id, body.sheet_name, body.headers,
            dropdowns=body.dropdowns, lists=lists or None,
            tab_color=body.tab_color, request_id=rid,
        )
    except Exception as e:
        raise _sp_http_error(e) from e
    await request.app.state.audit.write(
        request_id=rid, action="sheet_create", result="ok",
        actor_email=actor_email, resource=f"file:{body.file_id}",
        payload={"sheet": body.sheet_name, "headers": len(body.headers),
                 "dropdowns": body.dropdowns or {}},
    )
    log.info("sheet_create", request_id=rid, file_id=body.file_id,
             sheet=body.sheet_name, headers=len(body.headers))
    return JSONResponse({"status": "ok", "sheet": body.sheet_name},
                        headers={"X-Request-ID": rid})


@router.post("/internal/sheets/rename-header")
async def sheets_rename_header(body: RenameHeaderBody, request: Request) -> JSONResponse:
    """Rename one header cell (row 1) in a sheet — backs the portal's
    source_header edit on live tables."""
    rid = _request_id(request, body.model_dump())
    actor_email = _actor_email(request, body.model_dump())
    try:
        await sp.rename_header(body.file_id, body.sheet, body.old, body.new,
                               request_id=rid)
    except Exception as e:
        raise _sp_http_error(e) from e
    await request.app.state.audit.write(
        request_id=rid, action="sheet_rename_header", result="ok",
        actor_email=actor_email, resource=f"file:{body.file_id}",
        payload={"sheet": body.sheet, "old": body.old, "new": body.new},
    )
    return JSONResponse({"status": "ok"}, headers={"X-Request-ID": rid})


@router.post("/internal/taxonomies/propagate")
async def taxonomies_propagate(request: Request) -> JSONResponse:
    """Rewrite the ``_Lists`` dropdown sources in every workbook that has a live
    table using the given taxonomy — closes the loop after a portal taxonomy
    edit (the deferred P8-1 re-propagation item). Body ``{"taxonomy": "..."}``."""
    body = await _json_body(request)
    rid = _request_id(request, body)
    actor_email = _actor_email(request, body)
    taxonomy = body.get("taxonomy")
    if not isinstance(taxonomy, str) or not taxonomy:
        raise HTTPException(status_code=400, detail={"code": "validation",
                                                     "message": "body.taxonomy required"})

    import json as _json

    from sqlalchemy import text as _text

    # Build, per live workbook, the AUTHORITATIVE dropdown plan:
    # sheet → {source_header: taxonomy} for every single-value taxonomy column
    # (multi_value columns carry no dropdown, matching the generator). We must
    # rebuild ALL of a file's dropdowns, not just the edited taxonomy's:
    # openpyxl drops every x14/extLst validation on load, so a partial rebuild
    # would still leave the others gone. The secure_query registry strips rule
    # fields, so read the JSONB directly.
    plan: dict[str, dict[str, dict[str, str]]] = {}  # file_id → sheet → {header: tax}
    taxes_per_file: dict[str, set[str]] = {}
    async with request.app.state.session_factory() as db:
        res = await db.execute(
            _text("SELECT sharepoint_file_id, sheet_name, columns "
                  "FROM app.table_registry WHERE status = 'live'")
        )
        for fid_row, sheet_name, cols in res.all():
            if isinstance(cols, str):
                try:
                    cols = _json.loads(cols)
                except Exception:
                    continue
            for c in cols or []:
                if not isinstance(c, dict):
                    continue
                tax = c.get("taxonomy")
                if not tax or c.get("multi_value"):
                    continue
                header = c.get("source_header") or c.get("name")
                if not header:
                    continue
                plan.setdefault(fid_row, {}).setdefault(sheet_name, {})[header] = tax
                taxes_per_file.setdefault(fid_row, set()).add(tax)

    # Only touch files that actually reference the edited taxonomy.
    file_ids = sorted(f for f, taxes in taxes_per_file.items() if taxonomy in taxes)
    n_values = len((await _active_taxonomy_values(
        request.app.state.session_factory, {taxonomy}
    )).get(taxonomy, []))

    from se_engine.sharepoint.errors import Upstream

    results = []
    any_failed = False
    for fid in file_ids:
        try:
            taxes = taxes_per_file[fid]
            values = await _active_taxonomy_values(
                request.app.state.session_factory, taxes
            )
            if await sp.dropdowns_migrated(fid, taxes, request_id=rid):
                # Lock-safe path: refresh _Lists values via the workbook API —
                # works even while the file is open in Excel (co-authoring). The
                # dynamic named-range dropdowns reflect the change with no DV edit.
                summary = await sp.update_lists_values(fid, values, request_id=rid)
                if summary.get("missing"):
                    # A taxonomy with no _Lists column yet needs a structural
                    # (file-mode) rebuild — the file must not be open for that.
                    fm = await sp.rewrite_lists(
                        fid, values, dropdowns=plan[fid], request_id=rid
                    )
                    summary = {**fm, "lock_safe_updated": summary.get("updated", [])}
            else:
                # One-time migration: install the dynamic named ranges + repoint
                # every dropdown (file-mode; requires the file to be closed once).
                summary = await sp.rewrite_lists(
                    fid, values, dropdowns=plan[fid], request_id=rid
                )
            results.append({"file_id": fid, "ok": True, **summary})
        except Upstream as e:
            any_failed = True
            locked = e.status == 423
            log.warning("taxonomy_propagate_failed", file_id=fid,
                        status=e.status, locked=locked)
            results.append({
                "file_id": fid, "ok": False, "locked": locked,
                "error": ("workbook is open in Excel — close it and re-propagate"
                          if locked else f"graph {e.status}"),
            })
        except Exception as e:  # keep going — one bad workbook must not block the rest
            any_failed = True
            log.warning("taxonomy_propagate_failed", file_id=fid, error=str(e)[:160])
            results.append({"file_id": fid, "ok": False, "error": str(e)[:160]})

    overall_ok = not any_failed
    await request.app.state.audit.write(
        request_id=rid, action="taxonomy_propagate",
        result="ok" if overall_ok else "error",
        actor_email=actor_email, resource=f"taxonomy:{taxonomy}",
        payload={"files": len(results), "values": n_values, "ok": overall_ok},
    )
    log.info("taxonomy_propagate", request_id=rid, taxonomy=taxonomy,
             files=len(results), ok=overall_ok)
    return JSONResponse({"taxonomy": taxonomy, "values": n_values,
                         "ok": overall_ok, "files": results},
                        headers={"X-Request-ID": rid})


@router.post("/internal/sync/dlq-replay")
async def sync_dlq_replay(request: Request) -> JSONResponse:
    """Move a dead-letter entry from ``dlq:<stream>`` back onto ``<stream>`` for
    reprocessing. Body ``{"stream": "queue:writeback", "id": "<entry-id>"?}``;
    with ``id`` omitted the oldest DLQ entry is replayed. DLQ-only fields
    (``error`` / ``attempts``) are stripped before the re-XADD."""
    body = await _json_body(request)
    rid = _request_id(request, body)
    actor_email = _actor_email(request, body)

    raw_stream = body.get("stream")
    if not isinstance(raw_stream, str) or not raw_stream:
        return JSONResponse(
            {"code": "validation", "message": "stream is required"},
            status_code=400, headers={"X-Request-ID": rid},
        )
    parent = raw_stream[4:] if raw_stream.startswith("dlq:") else raw_stream
    if parent not in _KNOWN_PARENT_STREAMS:
        return JSONResponse(
            {"code": "validation", "message": f"unknown stream {parent!r}"},
            status_code=400, headers={"X-Request-ID": rid},
        )
    dlq = f"dlq:{parent}"
    entry_id = body.get("id")
    entry_id = entry_id if isinstance(entry_id, str) and entry_id else None

    redis = request.app.state.redis
    if entry_id:
        raw = await redis.xrange(dlq, min=entry_id, max=entry_id, count=1)
    else:
        raw = await redis.xrange(dlq, min="-", max="+", count=1)  # oldest first
    if not raw:
        return JSONResponse(
            {"status": "empty", "dlq": dlq, "stream": parent},
            headers={"X-Request-ID": rid},
        )

    src_id, raw_fields = raw[0]
    src_id = src_id.decode() if isinstance(src_id, bytes) else src_id
    fields = {
        (k.decode() if isinstance(k, bytes) else k):
        (v.decode() if isinstance(v, bytes) else v)
        for k, v in raw_fields.items()
    }
    fields.pop("error", None)
    fields.pop("attempts", None)
    new_id = await redis.xadd(parent, fields)
    await redis.xdel(dlq, src_id)
    new_id = new_id.decode() if isinstance(new_id, bytes) else new_id

    await request.app.state.audit.write(
        request_id=rid, action="dlq_replay", result="ok",
        actor_email=actor_email, resource=f"{dlq}:{src_id}",
        payload={"stream": parent, "new_id": new_id},
    )
    log.info("dlq_replay", request_id=rid, actor_email=actor_email,
             dlq=dlq, entry_id=src_id, new_id=new_id)
    return JSONResponse(
        {"status": "replayed", "dlq": dlq, "stream": parent,
         "entry_id": src_id, "new_id": new_id},
        headers={"X-Request-ID": rid},
    )


# ── /internal/mbr/run (Lane P: MBR exception ledger, playbook #14) ────────────


@router.post("/internal/mbr/run")
async def mbr_run(request: Request) -> JSONResponse:
    """Compose the MBR exception ledger and (unless ``dry_run``) post it to
    the governance space, snapshot the baseline, and audit ``mbr_digest``.
    Body ``{"dry_run": bool?}``. Reuses the lifespan-wired ``MbrDigest`` (which
    itself reuses the supervisor's running rules engine) so exception findings
    match the day-to-day nudges exactly."""
    body = await _json_body(request)
    rid = _request_id(request, body)
    digest = getattr(request.app.state, "mbr_digest", None)
    if digest is None:
        raise HTTPException(status_code=503, detail={"code": "unavailable",
                                                     "message": "mbr digest not wired"})
    result = await digest.run(dry_run=bool(body.get("dry_run")), request_id=rid)
    log.info("mbr_run", request_id=rid, dry_run=bool(body.get("dry_run")),
             posted=result.get("posted"), findings=len(result.get("findings", [])))
    return JSONResponse(result, headers={"X-Request-ID": rid})


# ── /internal/demo/prepare ("Prepare for the demo" — Daily Brief reset) ──────


@router.post("/internal/demo/prepare")
async def demo_prepare(request: Request) -> JSONResponse:
    """One idempotent reset that makes the Daily Brief story true at the
    current wall clock: regenerate workbooks anchored to today (hour-scale TAC
    stamps included), upload onto the same Graph item ids, force a poll,
    re-arm nudge cooldowns, delete bot-created demo spaces, and ensure the
    public Daily Brief dashboard. Body ``{"recreate_dashboard": bool?}``
    (recreate after a spec change). Called by the portal's "Prepare for the
    demo" button and ops/demo-prepare."""
    from dataclasses import asdict as _asdict

    from se_engine.demo.prepare import prepare_demo

    runtime = getattr(request.app.state, "runtime_settings", None)
    if runtime is None or not await runtime.get("features.demo_prepare_enabled"):
        raise HTTPException(
            status_code=403,
            detail="Demo prepare is off: it overwrites the SharePoint workbooks. "
            "Turn on features.demo_prepare_enabled in the portal settings first.",
        )

    body = await _json_body(request)
    rid = _request_id(request, body)
    actor_email = _actor_email(request, body)
    state = request.app.state
    report = await prepare_demo(
        session_factory=state.session_factory,
        redis=state.redis,
        audit=state.audit,
        authz=state.authz,
        table_registry=state.table_registry,
        runtime=getattr(state, "runtime_settings", None),
        supervisor=state.supervisor,
        request_id=rid,
        actor_email=actor_email,
        recreate_dashboard=bool(body.get("recreate_dashboard")),
    )
    return JSONResponse(_asdict(report), headers={"X-Request-ID": rid})
