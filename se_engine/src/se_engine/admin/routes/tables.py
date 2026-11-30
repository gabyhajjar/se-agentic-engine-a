"""Table registry CRUD + sync controls.

Reads/writes app.table_registry via the app_admin DB role. Proxies
poll-now/reingest to sync-detector / sync-ingester. SELECT-only on
data.<internal_name> for the sample-row screen.

Audit rules per architecture/07-admin-portal.md: mutating routes write one
audit.events row before returning the response. Reads do not audit
(unprivileged inspection).
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from ..downstream import DownstreamError
from ..inference import InferenceError, infer_workbook
from ..route_helpers import request_id as get_request_id, write_audit
from ..schemas import (
    _INTERNAL_NAME_RE,
    AddColumnApiBody,
    CreateSheetBody,
    EditColumnApiBody,
    EditTableBody,
    PatchTableBody,
    RegisterTableBody,
)

router = APIRouter(prefix="/api/tables")

# Columns the schema generator adds to every data.<name> table; referenced by
# the structure editor to refuse shadowing them.
_GENERATED_COLUMNS = {"_id", "_source_row", "_ingested_at", "_row_hash"}


# ────────── GET /api/tables ──────────


@router.get("")
async def list_tables(request: Request) -> JSONResponse:
    status = request.query_params.get("status")
    factory = request.app.state.session_factory
    sql = """
        SELECT internal_name, sharepoint_file_id, sharepoint_path, sheet_name,
               pk_column, pk_strategy, columns, last_seen_etag, last_synced_at,
               status, engine, created_at, confirmed_at
          FROM app.table_registry
    """
    params: dict[str, Any] = {}
    if status in ("pending", "live", "disabled"):
        sql += " WHERE status = :status"
        params["status"] = status
    sql += " ORDER BY internal_name"

    async with factory() as db:
        rows = (await db.execute(text(sql), params)).mappings().all()
    return JSONResponse({"tables": [_row_to_json(r) for r in rows]})


# ────────── POST /api/tables (register) ──────────


@router.post("", status_code=201)
async def register_table(body: RegisterTableBody, request: Request) -> JSONResponse:
    # PK must be a registered column.
    column_names = {c.name for c in body.columns}
    if body.pk_column not in column_names:
        await write_audit(
            request, action="register_table", result="error",
            resource=f"table:{body.internal_name}",
            payload={"input": body.model_dump()},
            error=f"pk_column {body.pk_column!r} not in columns",
        )
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": f"pk_column {body.pk_column!r} not in columns"},
        )

    # If the admin opted in, create the PK column in SharePoint first.
    # The SP write must succeed before we record the registry row, so a
    # later sync sees a real header on the worksheet.
    if body.create_pk_in_sharepoint:
        downstream = request.app.state.downstream
        try:
            sp_result = await downstream.sharepoint_add_column(
                body.sharepoint_file_id,
                sheet=body.sheet_name,
                column_name=body.pk_column,
                fill=body.pk_fill,
                request_id=get_request_id(request),
                actor_email=request.state.actor_email,
            )
        except DownstreamError as e:
            await write_audit(
                request, action="register_table", result="error",
                resource=f"table:{body.internal_name}",
                payload={"sharepoint_file_id": body.sharepoint_file_id,
                         "pk_column": body.pk_column,
                         "stage": "sharepoint_add_column"},
                error=str(e),
            )
            raise HTTPException(
                status_code=502,
                detail={"code": "downstream",
                        "message": f"sharepoint-gateway: {e.message}"},
            )
        await write_audit(
            request, action="register_pk_added_in_sharepoint", result="ok",
            resource=f"table:{body.internal_name}",
            payload={"sharepoint_file_id": body.sharepoint_file_id,
                     "pk_column": body.pk_column,
                     "fill": body.pk_fill,
                     "rows_filled": sp_result.get("rows_filled")},
        )

    columns_json = [c.model_dump() for c in body.columns]
    factory = request.app.state.session_factory
    async with factory() as db:
        # Conflict check before insert for a nicer 409 message. Multi-sheet
        # workbooks (P8-2): the same file may back several tables — a clash is
        # a duplicate internal_name OR the same (file, sheet) pair, matching
        # the table_registry_file_sheet_uidx uniqueness.
        existing = (
            await db.execute(
                text("SELECT internal_name FROM app.table_registry "
                     "WHERE internal_name = :n "
                     "OR (sharepoint_file_id = :f AND sheet_name = :s)"),
                {"n": body.internal_name, "f": body.sharepoint_file_id,
                 "s": body.sheet_name},
            )
        ).scalar_one_or_none()
        if existing is not None:
            await write_audit(
                request, action="register_table", result="error",
                resource=f"table:{body.internal_name}",
                payload={"input": body.model_dump()},
                error=f"already registered as {existing!r}",
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"already registered: {existing}"},
            )

        # A PK column we create + backfill in SharePoint is a server-managed
        # surrogate: ai-engine assigns the next id on each insert. A PK that
        # already exists in the file is a caller-supplied natural key.
        pk_strategy = "surrogate_seq" if body.create_pk_in_sharepoint else "natural"
        await db.execute(
            text(
                """
                INSERT INTO app.table_registry
                  (internal_name, sharepoint_file_id, sharepoint_path, sheet_name,
                   pk_column, pk_strategy, columns, status, engine)
                VALUES
                  (:n, :f, :p, :sh, :pk, :pks, CAST(:cols AS JSONB), 'pending', :eng)
                """
            ),
            {
                "n": body.internal_name,
                "f": body.sharepoint_file_id,
                "p": body.sharepoint_path,
                "sh": body.sheet_name,
                "pk": body.pk_column,
                "pks": pk_strategy,
                "cols": _columns_json(columns_json),
                "eng": body.engine,
            },
        )
        await db.commit()
        row = (
            await db.execute(
                text(
                    """
                    SELECT internal_name, sharepoint_file_id, sharepoint_path,
                           sheet_name, pk_column, pk_strategy, columns,
                           last_seen_etag, last_synced_at, status, engine,
                           created_at, confirmed_at
                      FROM app.table_registry WHERE internal_name = :n
                    """
                ),
                {"n": body.internal_name},
            )
        ).mappings().one()

    await write_audit(
        request, action="register_table", result="ok",
        resource=f"table:{body.internal_name}",
        payload={"sharepoint_file_id": body.sharepoint_file_id,
                 "columns": len(body.columns)},
    )
    return JSONResponse(_row_to_json(row), status_code=201)


# ────────── PUT /api/tables/{name} (edit while pending) ──────────


@router.put("/{internal_name}")
async def edit_table(
    internal_name: str, body: EditTableBody, request: Request
) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        row = (
            await db.execute(
                text("SELECT status, pk_column FROM app.table_registry "
                     "WHERE internal_name = :n"),
                {"n": internal_name},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": internal_name},
            )
        if row["status"] != "pending":
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"cannot edit {row['status']} table"},
            )

        # Validate the requested edit before persisting.
        new_pk = body.pk_column or row["pk_column"]
        if body.columns is not None:
            names = {c.name for c in body.columns}
            if new_pk not in names:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "validation",
                            "message": f"pk_column {new_pk!r} not in columns"},
                )

        sets: list[str] = []
        params: dict[str, Any] = {"n": internal_name}
        if body.pk_column is not None:
            sets.append("pk_column = :pk")
            params["pk"] = body.pk_column
        if body.sheet_name is not None:
            sets.append("sheet_name = :sh")
            params["sh"] = body.sheet_name
        if body.columns is not None:
            sets.append("columns = CAST(:cols AS JSONB)")
            params["cols"] = _columns_json([c.model_dump() for c in body.columns])

        if not sets:
            raise HTTPException(
                status_code=400,
                detail={"code": "validation",
                        "message": "no fields to update"},
            )

        await db.execute(
            text(
                f"UPDATE app.table_registry SET {', '.join(sets)} "
                "WHERE internal_name = :n"
            ),
            params,
        )
        await db.commit()
        result_row = (
            await db.execute(
                text(
                    """
                    SELECT internal_name, sharepoint_file_id, sharepoint_path,
                           sheet_name, pk_column, pk_strategy, columns,
                           last_seen_etag, last_synced_at, status, engine,
                           created_at, confirmed_at
                      FROM app.table_registry WHERE internal_name = :n
                    """
                ),
                {"n": internal_name},
            )
        ).mappings().one()

    await write_audit(
        request, action="edit_table", result="ok",
        resource=f"table:{internal_name}",
        payload={"fields": [k for k in ("pk_column", "sheet_name", "columns")
                            if getattr(body, k) is not None]},
    )
    return JSONResponse(_row_to_json(result_row))


# ────────── POST /api/tables/{name}/confirm ──────────


@router.post("/{internal_name}/confirm")
async def confirm_table(internal_name: str, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        row = (
            await db.execute(
                text("SELECT status FROM app.table_registry "
                     "WHERE internal_name = :n"),
                {"n": internal_name},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": internal_name},
            )
        if row["status"] == "live":
            return JSONResponse({"status": "live", "noop": True})
        if row["status"] == "disabled":
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": "cannot confirm a disabled table"},
            )
        await db.execute(
            text(
                "UPDATE app.table_registry "
                "SET status='live', confirmed_at=now() WHERE internal_name=:n"
            ),
            {"n": internal_name},
        )
        await db.commit()

    await write_audit(
        request, action="confirm_table", result="ok",
        resource=f"table:{internal_name}",
    )
    return JSONResponse({"status": "live", "internal_name": internal_name})


# ────────── POST /api/tables/{name}/disable ──────────


@router.post("/{internal_name}/disable")
async def disable_table(internal_name: str, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        result = await db.execute(
            text(
                "UPDATE app.table_registry SET status='disabled' "
                "WHERE internal_name = :n RETURNING internal_name"
            ),
            {"n": internal_name},
        )
        if result.first() is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": internal_name},
            )
        await db.commit()

    await write_audit(
        request, action="disable_table", result="ok",
        resource=f"table:{internal_name}",
    )
    return JSONResponse({"status": "disabled", "internal_name": internal_name})


# ────────── POST /api/tables/{name}/enable ──────────


@router.post("/{internal_name}/enable")
async def enable_table(internal_name: str, request: Request) -> JSONResponse:
    """Re-enable a disabled table. A table that was confirmed before going
    disabled (its data.<name> table exists) resumes directly at 'live';
    one disabled before it was ever confirmed returns to 'pending' so the
    admin re-confirms the schema before the first ingest."""
    factory = request.app.state.session_factory
    async with factory() as db:
        row = (
            await db.execute(
                text("SELECT status, confirmed_at FROM app.table_registry "
                     "WHERE internal_name = :n"),
                {"n": internal_name},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": internal_name},
            )
        if row["status"] != "disabled":
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": "only disabled tables can be re-enabled"},
            )
        new_status = "live" if row["confirmed_at"] is not None else "pending"
        await db.execute(
            text(
                "UPDATE app.table_registry SET status = :s "
                "WHERE internal_name = :n"
            ),
            {"s": new_status, "n": internal_name},
        )
        await db.commit()

    await write_audit(
        request, action="enable_table", result="ok",
        resource=f"table:{internal_name}",
        payload={"new_status": new_status},
    )
    return JSONResponse({"status": new_status, "internal_name": internal_name})


# ────────── POST /api/tables/{name}/poll-now ──────────


@router.post("/{internal_name}/poll-now")
async def poll_now(internal_name: str, request: Request) -> JSONResponse:
    downstream = request.app.state.downstream
    try:
        result = await downstream.sync_detector_poll_now(
            internal_name,
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="poll_now", result="error",
            resource=f"table:{internal_name}",
            error=str(e),
        )
        raise

    await write_audit(
        request, action="poll_now", result="ok",
        resource=f"table:{internal_name}",
        payload={"downstream_response": result},
    )
    return JSONResponse(result)


# ────────── POST /api/tables/{name}/reingest ──────────


@router.post("/{internal_name}/reingest")
async def reingest(internal_name: str, request: Request) -> JSONResponse:
    downstream = request.app.state.downstream
    try:
        result = await downstream.sync_ingester_reingest(
            internal_name,
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="reingest", result="error",
            resource=f"table:{internal_name}",
            error=str(e),
        )
        raise

    await write_audit(
        request, action="reingest", result="ok",
        resource=f"table:{internal_name}",
        payload={"downstream_response": result},
    )
    return JSONResponse(result)


# ────────── GET /api/tables/{name}/sample ──────────


@router.get("/{internal_name}/sample")
async def sample_rows(internal_name: str, request: Request) -> JSONResponse:
    """Return up to 20 rows from data.<internal_name> for spot-checking
    after registration. Audit because it touches data."""
    # Validate the table is live (defensive — and gives the SPA a clean
    # 404 instead of a Postgres error when the data table doesn't exist).
    factory = request.app.state.session_factory
    async with factory() as db:
        row = (
            await db.execute(
                text("SELECT status FROM app.table_registry "
                     "WHERE internal_name = :n"),
                {"n": internal_name},
            )
        ).scalar_one_or_none()
        if row is None or row != "live":
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found",
                        "message": f"no live table {internal_name!r}"},
            )

        # Identifier safety: only allow registered table names. We verified
        # above that the row exists in app.table_registry with status='live',
        # so the value came from our own controlled vocabulary.
        #
        # Defense-in-depth: internal_name is charset-guarded at registration
        # (schemas.RegisterTableBody), but re-assert the plain-identifier rule
        # here — at the point of string interpolation — before it reaches the
        # data."<name>" SQL. The registry lookup above used a bound parameter
        # and was already injection-safe; this guards the one unavoidable
        # f-string below (belt-and-suspenders even with registration guarded).
        if not _INTERNAL_NAME_RE.match(internal_name):
            raise HTTPException(
                status_code=400,
                detail={"code": "validation",
                        "message": f"invalid table identifier: {internal_name!r}"},
            )
        sample_sql = f'SELECT * FROM data."{internal_name}" LIMIT 20'
        try:
            rows = (await db.execute(text(sample_sql))).mappings().all()
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail={"code": "internal",
                        "message": f"sample failed: {str(e)[:120]}"},
            )

    await write_audit(
        request, action="sample_rows", result="ok",
        resource=f"table:{internal_name}",
        payload={"row_count": len(rows)},
    )
    return JSONResponse({
        "internal_name": internal_name,
        "row_count": len(rows),
        "rows": [dict(r) for r in rows],
    })


# ────────── GET /api/tables/_infer ──────────


@router.get("/_infer")
async def infer_schema(request: Request) -> JSONResponse:
    """Stream a SharePoint workbook, infer column types from the first
    100 data rows, and suggest a primary-key column.

    Query params: file_id (required), sheet_name (optional).
    Returns: {sheet_name, sheet_names, columns: [...], detected_pk, row_count}.
    """
    file_id = request.query_params.get("file_id")
    if not file_id:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "file_id is required"},
        )
    sheet_name = request.query_params.get("sheet_name") or None

    downstream = request.app.state.downstream
    try:
        content = await downstream.sharepoint_get_content(
            file_id, request_id=get_request_id(request)
        )
    except DownstreamError as e:
        raise HTTPException(
            status_code=502,
            detail={"code": "downstream",
                    "message": f"sharepoint-gateway: {e.message}"},
        )

    try:
        result = infer_workbook(content, sheet_name)
    except InferenceError as e:
        raise HTTPException(
            status_code=422,
            detail={"code": "inference", "message": str(e)},
        )

    return JSONResponse(
        {
            "sheet_name": result.sheet_name,
            "sheet_names": result.sheet_names,
            "row_count": result.row_count,
            "detected_pk": result.detected_pk,
            "columns": [
                {
                    "name": c.name,
                    "source_header": c.source_header,
                    "sql_type": c.sql_type,
                    "nullable": c.nullable,
                    "sample_values": c.sample_values,
                }
                for c in result.columns
            ],
        }
    )


# ────────── GET /api/tables/_candidates ──────────


@router.get("/_candidates")
async def list_candidates(request: Request) -> JSONResponse:
    """List SharePoint files + tag the ones already registered."""
    downstream = request.app.state.downstream
    try:
        sp_response = await downstream.sharepoint_list_files(
            request_id=get_request_id(request),
        )
    except DownstreamError:
        raise
    files = sp_response.get("files", [])

    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text("SELECT sharepoint_file_id, internal_name "
                     "FROM app.table_registry")
            )
        ).mappings().all()
    registered = {r["sharepoint_file_id"]: r["internal_name"] for r in rows}

    out = []
    for f in files:
        fid = f.get("id", "")
        out.append({
            **f,
            "already_registered": fid in registered,
            "registered_as": registered.get(fid),
        })
    return JSONResponse({"candidates": out})


# ────────── table structure editor (W1) ──────────
#
# The registry `columns` JSONB is the runtime source of truth for ingest,
# writeback, importer, and secure_query. Entries may carry extra rule keys
# (taxonomy / multi_value / key / format / ref / description ...) — every
# rewrite below preserves keys it does not manage.


@router.get("/{internal_name}/columns")
async def get_columns(internal_name: str, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        row = (
            await db.execute(
                text("SELECT columns, pk_column, status, engine "
                     "FROM app.table_registry WHERE internal_name = :n"),
                {"n": internal_name},
            )
        ).mappings().one_or_none()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": internal_name},
        )
    return JSONResponse({
        "columns": _decode_columns(row["columns"]),
        "pk_column": row["pk_column"],
        "status": row["status"],
        "engine": row["engine"],
    })


@router.post("/{internal_name}/columns", status_code=201)
async def add_column(
    internal_name: str, body: AddColumnApiBody, request: Request
) -> JSONResponse:
    """Add a column to a LIVE table. Execution order (fixed by contract):
    (1) worker DDL (`/internal/schema/add-column`), (2) worker sheet header
    (`/internal/sharepoint/add-column`, fill=empty), (3) registry JSONB append.
    One audit row per outcome; on a mid-way downstream failure the audit row
    names the failed stage and the registry entry is NOT written."""
    factory = request.app.state.session_factory
    downstream = request.app.state.downstream
    async with factory() as db:
        row = (
            await db.execute(
                text("SELECT sharepoint_file_id, sheet_name, pk_column, status, "
                     "columns FROM app.table_registry WHERE internal_name = :n"),
                {"n": internal_name},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": internal_name},
            )
        if row["status"] != "live":
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"table is {row['status']}; column add applies "
                                   "to live tables only (edit pending tables via "
                                   "PUT /api/tables/{name})"},
            )
        columns = _decode_columns(row["columns"])

        error = _validate_new_column(body, columns)
        if error is not None:
            await write_audit(
                request, action="table_column_add", result="error",
                resource=f"table:{internal_name}",
                payload={"column": body.name}, error=error,
            )
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": error},
            )
        ref_error = await _check_rule_refs(db, taxonomy=body.taxonomy, key=body.key)
        if ref_error is not None:
            await write_audit(
                request, action="table_column_add", result="error",
                resource=f"table:{internal_name}",
                payload={"column": body.name}, error=ref_error,
            )
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": ref_error},
            )

        # Stage 1: DDL on data.<table>.
        stage = "schema_add_column"
        try:
            await downstream.schema_add_column(
                internal_name,
                name=body.name,
                sql_type=body.sql_type,
                nullable=True,
                request_id=get_request_id(request),
                actor_email=request.state.actor_email,
            )
            # Stage 2: sheet header (empty fill — no backfill).
            stage = "sharepoint_add_column"
            await downstream.sharepoint_add_column(
                row["sharepoint_file_id"],
                sheet=row["sheet_name"],
                column_name=body.source_header,
                fill="empty",
                request_id=get_request_id(request),
                actor_email=request.state.actor_email,
            )
        except DownstreamError as e:
            await write_audit(
                request, action="table_column_add", result="error",
                resource=f"table:{internal_name}",
                payload={"column": body.name, "stage": stage},
                error=str(e),
            )
            raise HTTPException(
                status_code=502,
                detail={"code": "downstream",
                        "message": f"{stage}: {e.message}"},
            )

        # Stage 3: registry JSONB append (rule keys included, None dropped).
        entry = body.model_dump(exclude_none=True)
        entry["nullable"] = True
        columns.append(entry)
        await db.execute(
            text("UPDATE app.table_registry SET columns = CAST(:cols AS JSONB) "
                 "WHERE internal_name = :n"),
            {"cols": _columns_json(columns), "n": internal_name},
        )
        await db.commit()

    await write_audit(
        request, action="table_column_add", result="ok",
        resource=f"table:{internal_name}",
        payload={"column": entry,
                 "steps": ["schema_add_column", "sharepoint_add_column",
                           "registry_append"]},
    )
    return JSONResponse(
        {"internal_name": internal_name, "column": entry, "columns": columns},
        status_code=201,
    )


@router.put("/{internal_name}/columns/{col}")
async def edit_column(
    internal_name: str, col: str, body: EditColumnApiBody, request: Request
) -> JSONResponse:
    """Edit a column's rule fields (taxonomy/key/format/multi_value/ref; null
    clears) and/or rename its source_header (sheet header renamed first via the
    worker). sql_type/nullable are immutable. Unknown JSONB keys are preserved."""
    fields = body.model_fields_set
    if not fields:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation", "message": "no fields to update"},
        )
    factory = request.app.state.session_factory
    downstream = request.app.state.downstream
    async with factory() as db:
        row = (
            await db.execute(
                text("SELECT sharepoint_file_id, sheet_name, pk_column, status, "
                     "columns FROM app.table_registry WHERE internal_name = :n"),
                {"n": internal_name},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": internal_name},
            )
        columns = _decode_columns(row["columns"])
        entry = next((c for c in columns if c.get("name") == col), None)
        if entry is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found",
                        "message": f"no column {col!r} on table {internal_name!r}"},
            )

        ref_error = await _check_rule_refs(
            db,
            taxonomy=body.taxonomy if "taxonomy" in fields else None,
            key=body.key if "key" in fields else None,
        )
        if ref_error is not None:
            await write_audit(
                request, action="table_column_edit", result="error",
                resource=f"table:{internal_name}",
                payload={"column": col}, error=ref_error,
            )
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": ref_error},
            )

        # source_header rename → worker first, then the registry rewrite.
        if "source_header" in fields:
            new_header = (body.source_header or "").strip()
            if not new_header:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "validation",
                            "message": "source_header must be a non-empty string"},
                )
            others = {c.get("source_header") for c in columns
                      if c.get("name") != col}
            if new_header in others:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "validation",
                            "message": f"source_header {new_header!r} already used "
                                       "by another column"},
                )
            if new_header != entry.get("source_header"):
                try:
                    await downstream.sheets_rename_header(
                        row["sharepoint_file_id"],
                        sheet=row["sheet_name"],
                        old=entry.get("source_header", ""),
                        new=new_header,
                        request_id=get_request_id(request),
                        actor_email=request.state.actor_email,
                    )
                except DownstreamError as e:
                    await write_audit(
                        request, action="table_column_edit", result="error",
                        resource=f"table:{internal_name}",
                        payload={"column": col, "stage": "sheets_rename_header"},
                        error=str(e),
                    )
                    raise HTTPException(
                        status_code=502,
                        detail={"code": "downstream",
                                "message": f"sheets_rename_header: {e.message}"},
                    )
                entry["source_header"] = new_header

        for rule_field in ("taxonomy", "key", "format", "multi_value", "ref"):
            if rule_field in fields:
                value = getattr(body, rule_field)
                if value is None:
                    entry.pop(rule_field, None)  # null clears the rule field
                else:
                    entry[rule_field] = value

        await db.execute(
            text("UPDATE app.table_registry SET columns = CAST(:cols AS JSONB) "
                 "WHERE internal_name = :n"),
            {"cols": _columns_json(columns), "n": internal_name},
        )
        await db.commit()

    await write_audit(
        request, action="table_column_edit", result="ok",
        resource=f"table:{internal_name}",
        payload={"column": col, "fields": sorted(fields)},
    )
    return JSONResponse({"internal_name": internal_name, "column": entry})


@router.delete("/{internal_name}/columns/{col}")
async def retire_column(
    internal_name: str, col: str, request: Request
) -> JSONResponse:
    """Retire a column: remove it from the registry JSONB so ingest/writeback
    stop touching it. The DB column and sheet column are preserved — data is
    never dropped. The pk_column cannot be retired (409)."""
    factory = request.app.state.session_factory
    async with factory() as db:
        row = (
            await db.execute(
                text("SELECT pk_column, columns FROM app.table_registry "
                     "WHERE internal_name = :n"),
                {"n": internal_name},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": internal_name},
            )
        columns = _decode_columns(row["columns"])
        if not any(c.get("name") == col for c in columns):
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found",
                        "message": f"no column {col!r} on table {internal_name!r}"},
            )
        if col == row["pk_column"]:
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": "cannot retire the pk_column"},
            )
        remaining = [c for c in columns if c.get("name") != col]
        await db.execute(
            text("UPDATE app.table_registry SET columns = CAST(:cols AS JSONB) "
                 "WHERE internal_name = :n"),
            {"cols": _columns_json(remaining), "n": internal_name},
        )
        await db.commit()

    await write_audit(
        request, action="table_column_retire", result="ok",
        resource=f"table:{internal_name}",
        payload={"column": col},
    )
    return JSONResponse(
        {"internal_name": internal_name, "column": col, "columns": remaining}
    )


# ────────── PATCH /api/tables/{name} (engine tag) ──────────


@router.patch("/{internal_name}")
async def patch_table(
    internal_name: str, body: PatchTableBody, request: Request
) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        result = await db.execute(
            text("UPDATE app.table_registry SET engine = :e "
                 "WHERE internal_name = :n RETURNING internal_name"),
            {"e": body.engine, "n": internal_name},
        )
        if result.first() is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": internal_name},
            )
        await db.commit()

    await write_audit(
        request, action="table_engine_set", result="ok",
        resource=f"table:{internal_name}",
        payload={"engine": body.engine},
    )
    return JSONResponse({"internal_name": internal_name, "engine": body.engine})


# ────────── POST /api/tables/sheets (new sheet + pending registration) ──────────


@router.post("/sheets", status_code=201)
async def create_sheet(body: CreateSheetBody, request: Request) -> JSONResponse:
    """Create a brand-new data sheet in an existing workbook (headers + taxonomy
    dropdowns, via the worker) and register it status='pending'. The normal
    confirm flow applies afterwards."""
    column_names = {c.name for c in body.columns}
    if body.pk_column not in column_names:
        await write_audit(
            request, action="sheet_create", result="error",
            resource=f"table:{body.internal_name}",
            payload={"sheet": body.sheet_name},
            error=f"pk_column {body.pk_column!r} not in columns",
        )
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": f"pk_column {body.pk_column!r} not in columns"},
        )

    factory = request.app.state.session_factory
    downstream = request.app.state.downstream
    async with factory() as db:
        existing = (
            await db.execute(
                text("SELECT internal_name FROM app.table_registry "
                     "WHERE internal_name = :n "
                     "OR (sharepoint_file_id = :f AND sheet_name = :s)"),
                {"n": body.internal_name, "f": body.sharepoint_file_id,
                 "s": body.sheet_name},
            )
        ).scalar_one_or_none()
        if existing is not None:
            await write_audit(
                request, action="sheet_create", result="error",
                resource=f"table:{body.internal_name}",
                payload={"sheet": body.sheet_name},
                error=f"already registered as {existing!r}",
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"already registered: {existing}"},
            )

        # Step 1: create the sheet (worker resolves taxonomy values from DB).
        dropdowns = {c.source_header: c.taxonomy for c in body.columns if c.taxonomy}
        try:
            await downstream.sheets_create(
                body.sharepoint_file_id,
                sheet_name=body.sheet_name,
                headers=[c.source_header for c in body.columns],
                dropdowns=dropdowns or None,
                request_id=get_request_id(request),
                actor_email=request.state.actor_email,
            )
        except DownstreamError as e:
            await write_audit(
                request, action="sheet_create", result="error",
                resource=f"table:{body.internal_name}",
                payload={"sheet": body.sheet_name, "stage": "sheets_create"},
                error=str(e),
            )
            raise HTTPException(
                status_code=502,
                detail={"code": "downstream",
                        "message": f"sheets_create: {e.message}"},
            )

        # Step 2: registry row, status='pending' — the confirm flow follows.
        columns_json = [c.model_dump(exclude_none=True) for c in body.columns]
        await db.execute(
            text(
                """
                INSERT INTO app.table_registry
                  (internal_name, sharepoint_file_id, sharepoint_path, sheet_name,
                   pk_column, pk_strategy, columns, status, engine)
                VALUES
                  (:n, :f, :p, :sh, :pk, :pks, CAST(:cols AS JSONB), 'pending', :eng)
                """
            ),
            {
                "n": body.internal_name,
                "f": body.sharepoint_file_id,
                "p": body.sharepoint_path,
                "sh": body.sheet_name,
                "pk": body.pk_column,
                "pks": body.pk_strategy,
                "cols": _columns_json(columns_json),
                "eng": body.engine,
            },
        )
        await db.commit()
        row = (
            await db.execute(
                text(
                    """
                    SELECT internal_name, sharepoint_file_id, sharepoint_path,
                           sheet_name, pk_column, pk_strategy, columns,
                           last_seen_etag, last_synced_at, status, engine,
                           created_at, confirmed_at
                      FROM app.table_registry WHERE internal_name = :n
                    """
                ),
                {"n": body.internal_name},
            )
        ).mappings().one()

    await write_audit(
        request, action="sheet_create", result="ok",
        resource=f"table:{body.internal_name}",
        payload={"sheet": body.sheet_name, "columns": len(body.columns),
                 "dropdowns": dropdowns},
    )
    return JSONResponse(_row_to_json(row), status_code=201)


# ────────── helpers ──────────


_COLUMN_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,62}$")


def _decode_columns(raw: Any) -> list[dict[str, Any]]:
    """Registry columns JSONB → list of dicts (asyncpg may hand back a str)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    return [dict(c) for c in raw or [] if isinstance(c, dict)]


def _validate_new_column(
    body: AddColumnApiBody, columns: list[dict[str, Any]]
) -> str | None:
    """Contract checks for POST columns; returns an error message or None."""
    if not _COLUMN_NAME_RE.match(body.name):
        return "column name must be a lowercase slug ([a-z0-9_], max 63)"
    if body.nullable is not True:
        return "columns added to live tables must be nullable"
    if not body.source_header.strip():
        return "source_header must be a non-empty string"
    names = {c.get("name") for c in columns} | _GENERATED_COLUMNS
    if body.name in names:
        return f"column {body.name!r} already exists on this table"
    headers = {c.get("source_header") for c in columns}
    if body.source_header in headers:
        return f"source_header {body.source_header!r} already used"
    return None


async def _check_rule_refs(
    db: Any, *, taxonomy: str | None, key: str | None
) -> str | None:
    """Non-null taxonomy/key values must exist in their runtime stores."""
    if taxonomy is not None:
        known = (
            await db.execute(
                text("SELECT count(*) FROM app.taxonomy_values WHERE taxonomy = :t"),
                {"t": taxonomy},
            )
        ).scalar_one()
        if not known:
            return f"unknown taxonomy: {taxonomy}"
    if key is not None:
        known = (
            await db.execute(
                text("SELECT count(*) FROM app.dictionary_keys WHERE name = :k"),
                {"k": key},
            )
        ).scalar_one()
        if not known:
            return f"unknown dictionary key: {key}"
    return None


def _row_to_json(row) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    """Convert a RowMapping from app.table_registry to JSON-safe shape."""
    out: dict[str, Any] = dict(row)
    for k, v in list(out.items()):
        if hasattr(v, "isoformat"):
            out[k] = v.isoformat()
    return out


def _columns_json(cols: list[dict[str, Any]]) -> str:
    """Serialize the columns list as JSON for JSONB insert."""
    return json.dumps(cols)
