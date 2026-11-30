"""Read-only database browser (app_admin role).

Three GET endpoints over the ``app`` / ``audit`` / ``data`` schemas:

  - ``GET /api/database/tree``
        schema → table listing (+ column count + estimated row count)
  - ``GET /api/database/schemas/{schema}/tables/{table}/columns``
        column metadata (type, nullable, primary-key flag)
  - ``GET /api/database/schemas/{schema}/tables/{table}/rows``
        paginated rows (audited — returns row content)

Security posture (mirrors ``routes/tables.py::sample_rows`` +
``tests/admin/test_identifier_guard.py``):

* ``app_admin`` holds SELECT — never DML — on app/audit/data (see
  ``ops/db-init/03_roles.sh``), so the blast radius is read-only.
* Identifiers are never trusted from the client. ``schema`` is a closed set;
  ``table`` and ``order_by`` are resolved against the LIVE catalog with bound
  params AND re-asserted with a strict identifier regex at the point of
  interpolation. Values (``limit`` / ``offset``) are always bound. The
  projection is ``SELECT *`` — no client-controlled column list is ever built.
* Secret columns (``token_hash`` / ``secret`` / ``password`` / ``api_key``) are
  redacted: ``app_admin`` can read ``app.api_tokens.token_hash``, which the
  codebase treats as never-list (see ``routes/api_keys.py``, migration 006).

Audit policy (matches the existing invariant in
``tests/admin/test_audit_invariant.py``): ``/rows`` returns row content →
audited (like ``audit_search`` / ``chat_view`` / ``sample_rows``); ``/tree`` and
``/columns`` are metadata reads → not audited (like ``list_tables``).
"""

from __future__ import annotations

import datetime as _dt
import re
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from ..route_helpers import write_audit
from .database_openapi import DATABASE_OPENAPI

router = APIRouter(prefix="/api/database")

# The only schemas the browser will ever touch. app_admin has SELECT on all
# three; everything else (pg_catalog, information_schema, …) is refused.
_ALLOWED_SCHEMAS = ("app", "audit", "data")

# A Postgres identifier we are willing to interpolate (double-quoted) into SQL.
# Same rule as schemas._INTERNAL_NAME_RE / schema_writer._IDENT_RE — kept local
# so this module has no cross-import coupling. Covers the generated ``_id`` /
# ``_row_hash`` internal columns (leading underscore allowed).
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

_ALLOWED_DIRS = ("asc", "desc")

# Limit bounds for the /rows page. Default is small; the hard cap keeps a single
# page cheap regardless of what the client asks for.
_DEFAULT_LIMIT = 50
_MAX_LIMIT = 200

# Row cells whose column name matches any of these (case-insensitive substring)
# are redacted. ``token_hash`` is the one real never-list column today; the rest
# are future-proofing. Deliberately does NOT match ``_row_hash`` (a non-secret
# dedup hash), which stays visible.
_SECRET_COL_SUBSTRINGS = ("token_hash", "secret", "password", "api_key")
_REDACTED = "••••••"  # ••••••


def _is_secret_col(name: str) -> bool:
    low = name.lower()
    return any(s in low for s in _SECRET_COL_SUBSTRINGS)


def _json_safe(value: Any) -> Any:
    """Coerce a DB cell to something json.dumps can serialize."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        # float is fine for a display grid; avoids Decimal-not-serializable.
        return float(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    return str(value)


def _require_schema(schema: str) -> None:
    if schema not in _ALLOWED_SCHEMAS:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": f"schema must be one of {list(_ALLOWED_SCHEMAS)}"},
        )


def _require_identifier(name: str, *, what: str) -> None:
    if not _IDENT_RE.match(name):
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": f"invalid {what} identifier: {name!r}"},
        )


# ────────── GET /api/database/openapi.json ──────────


@router.get("/openapi.json")
async def openapi_spec(request: Request) -> JSONResponse:
    """The OpenAPI 3.1 description of this API. Metadata — NOT audited."""
    return JSONResponse(DATABASE_OPENAPI)


# ────────── GET /api/database/tree ──────────


@router.get("/tree")
async def tree(request: Request) -> JSONResponse:
    """List the tables of every browsable schema, with a column count and a
    cheap estimated row count (pg_class.reltuples — no per-table COUNT).
    Metadata only — NOT audited."""
    factory = request.app.state.session_factory
    sql = """
        SELECT t.table_schema AS schema,
               t.table_name   AS name,
               (SELECT count(*) FROM information_schema.columns c
                 WHERE c.table_schema = t.table_schema
                   AND c.table_name = t.table_name) AS columns,
               GREATEST(COALESCE(pc.reltuples, 0), 0)::bigint AS est_rows
          FROM information_schema.tables t
          LEFT JOIN pg_catalog.pg_namespace pn ON pn.nspname = t.table_schema
          LEFT JOIN pg_catalog.pg_class pc
                 ON pc.relname = t.table_name AND pc.relnamespace = pn.oid
         WHERE t.table_schema = ANY(:allowed)
           AND t.table_type = 'BASE TABLE'
         ORDER BY t.table_schema, t.table_name
    """
    async with factory() as db:
        rows = (
            await db.execute(text(sql), {"allowed": list(_ALLOWED_SCHEMAS)})
        ).mappings().all()

    by_schema: dict[str, list[dict[str, Any]]] = {s: [] for s in _ALLOWED_SCHEMAS}
    for r in rows:
        by_schema.setdefault(r["schema"], []).append(
            {"name": r["name"],
             "columns": int(r["columns"] or 0),
             "est_rows": int(r["est_rows"] or 0)}
        )
    schemas = [
        {"schema": s, "tables": by_schema.get(s, [])} for s in _ALLOWED_SCHEMAS
    ]
    return JSONResponse({"schemas": schemas})


# ────────── GET /api/database/schemas/{schema}/tables/{table}/columns ──────────


@router.get("/schemas/{schema}/tables/{table}/columns")
async def columns(schema: str, table: str, request: Request) -> JSONResponse:
    """Column metadata for one table. Metadata only — NOT audited."""
    _require_schema(schema)
    _require_identifier(table, what="table")

    factory = request.app.state.session_factory
    async with factory() as db:
        cols = (
            await db.execute(
                text(
                    """
                    SELECT column_name AS name, data_type, is_nullable,
                           ordinal_position
                      FROM information_schema.columns
                     WHERE table_schema = :s AND table_name = :t
                     ORDER BY ordinal_position
                    """
                ),
                {"s": schema, "t": table},
            )
        ).mappings().all()
        if not cols:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found",
                        "message": f"no table {schema}.{table}"},
            )
        # Primary-key columns via the catalog. to_regclass takes a bound text
        # arg (no interpolation); schema is a closed-set literal and table is
        # regex-validated, so the quoted name is safe to build.
        pk_rows = (
            await db.execute(
                text(
                    """
                    SELECT a.attname AS name
                      FROM pg_index i
                      JOIN pg_attribute a
                        ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
                     WHERE i.indrelid = to_regclass(:q) AND i.indisprimary
                    """
                ),
                {"q": f'"{schema}"."{table}"'},
            )
        ).mappings().all()
    pk = {r["name"] for r in pk_rows}

    out = [
        {"name": c["name"],
         "data_type": c["data_type"],
         "nullable": c["is_nullable"] == "YES",
         "is_pk": c["name"] in pk,
         "ordinal": int(c["ordinal_position"])}
        for c in cols
    ]
    return JSONResponse({"schema": schema, "table": table, "columns": out})


# ────────── GET /api/database/schemas/{schema}/tables/{table}/rows ──────────


@router.get("/schemas/{schema}/tables/{table}/rows")
async def rows(
    schema: str,
    table: str,
    request: Request,
    limit: int = Query(_DEFAULT_LIMIT),
    offset: int = Query(0),
    order_by: str | None = Query(None),
    direction: str = Query("asc", alias="dir"),
) -> JSONResponse:
    """Paginated rows from one table. AUDITED (returns row content).

    ``SELECT *`` projection only. limit/offset bound; order_by resolved against
    this table's live column set + regex-guarded; dir a closed set. Secret
    columns are redacted."""
    _require_schema(schema)
    _require_identifier(table, what="table")

    limit = max(1, min(int(limit), _MAX_LIMIT))
    offset = max(0, int(offset))
    if direction not in _ALLOWED_DIRS:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": f"dir must be one of {list(_ALLOWED_DIRS)}"},
        )

    factory = request.app.state.session_factory
    async with factory() as db:
        # 1) Resolve the table's real column set (existence + order_by domain).
        col_rows = (
            await db.execute(
                text(
                    """
                    SELECT column_name
                      FROM information_schema.columns
                     WHERE table_schema = :s AND table_name = :t
                     ORDER BY ordinal_position
                    """
                ),
                {"s": schema, "t": table},
            )
        ).mappings().all()
        if not col_rows:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found",
                        "message": f"no table {schema}.{table}"},
            )
        col_names = [r["column_name"] for r in col_rows]

        # order_by must be an actual column of THIS table (closed set) and a
        # plain identifier. Default: newest-first on _id/PK-ish if present.
        if order_by is not None:
            if order_by not in col_names:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "validation",
                            "message": f"unknown column {order_by!r} on "
                                       f"{schema}.{table}"},
                )
            _require_identifier(order_by, what="order_by")
            eff_order_by: str | None = order_by
            eff_dir = direction
        elif "_id" in col_names:
            eff_order_by, eff_dir = "_id", "desc"
        else:
            eff_order_by, eff_dir = None, direction

        # Belt-and-suspenders: re-assert every identifier that will be
        # interpolated (schema is a closed-set literal; table + order_by are
        # already validated) right before the f-string.
        _require_identifier(table, what="table")
        qualified = f'"{schema}"."{table}"'

        # 2) Total row count (single table; admin-only, low-concurrency page).
        try:
            total = int(
                (await db.execute(text(f"SELECT count(*) FROM {qualified}")))
                .scalar_one()
                or 0
            )
        except Exception as e:  # noqa: BLE001 — mapped to 403/500 below
            raise _map_db_error(e)

        # 3) The row page. SELECT * — never a client column list.
        order_clause = ""
        if eff_order_by is not None:
            order_clause = f' ORDER BY "{eff_order_by}" {eff_dir.upper()}'
        row_sql = f"SELECT * FROM {qualified}{order_clause} LIMIT :limit OFFSET :offset"
        try:
            data_rows = (
                await db.execute(text(row_sql), {"limit": limit, "offset": offset})
            ).mappings().all()
        except Exception as e:  # noqa: BLE001
            raise _map_db_error(e)

    redacted_cols: set[str] = set()
    out_rows: list[dict[str, Any]] = []
    for r in data_rows:
        obj: dict[str, Any] = {}
        for k, v in r.items():
            if _is_secret_col(k):
                obj[k] = _REDACTED
                redacted_cols.add(k)
            else:
                obj[k] = _json_safe(v)
        out_rows.append(obj)

    await write_audit(
        request, action="db_browse", result="ok",
        resource=f"db:{schema}.{table}",
        payload={"row_count": len(out_rows), "limit": limit, "offset": offset,
                 "order_by": eff_order_by, "dir": eff_dir},
    )
    return JSONResponse({
        "schema": schema,
        "table": table,
        "columns": col_names,
        "rows": out_rows,
        "total": total,
        "limit": limit,
        "offset": offset,
        "order_by": eff_order_by,
        "dir": eff_dir,
        "redacted": sorted(redacted_cols),
    })


def _map_db_error(exc: Exception) -> HTTPException:
    """Map a Postgres error from a browse SELECT to a clean HTTP status.
    Permission-denied → 403; anything else → 500 (message truncated)."""
    msg = str(exc)
    if "permission denied" in msg.lower():
        return HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "not permitted"},
        )
    return HTTPException(
        status_code=500,
        detail={"code": "internal", "message": f"query failed: {msg[:120]}"},
    )
