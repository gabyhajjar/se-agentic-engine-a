"""OpenAPI 3.1 description of the read-only Database browser API.

Single source of truth for the ``/api/database/*`` contract. Served live at
``GET /api/database/openapi.json`` (see ``routes/database.py``) and exported to
the committed artifact ``docs/openapi-admin-database.json`` — the same
"runtime is truth, file is export" split the ``/v1`` API uses
(``ops/export-openapi``). Regenerate the file after any change here:

    docker compose exec -T admin python -c "import json; \\
      from se_engine.admin.routes.database_openapi import DATABASE_OPENAPI; \\
      print(json.dumps(DATABASE_OPENAPI, indent=2, sort_keys=True))" \\
      > docs/openapi-admin-database.json
"""

from __future__ import annotations

from typing import Any

_SCHEMA_ENUM = ["app", "audit", "data"]

_DESCRIPTION = (
    "Read-only browser over the SE Engine Postgres database (schemas `app`, "
    "`audit`, `data`), served by the admin portal (`se_engine.admin`).\n\n"
    "**Read-only by construction.** Every query runs under the `app_admin` "
    "database role, which holds `SELECT` — and no `INSERT`/`UPDATE`/`DELETE` — "
    "on these schemas. There is no write endpoint.\n\n"
    "**Identifier safety.** `schema` is a closed set (`app`/`audit`/`data`); "
    "`table` and `order_by` are resolved against the live catalog and "
    "re-asserted against a strict identifier regex before being quoted into "
    "SQL. Row projection is always `SELECT *` — no client-controlled column "
    "list is ever built. `limit`/`offset` are bound parameters.\n\n"
    "**Secret redaction.** Columns whose name looks like a secret "
    "(`token_hash`, `*secret*`, `*password*`, `*api_key*`) are returned as "
    "`••••••`; the affected column names are "
    "listed in each rows response's `redacted` array.\n\n"
    "**Audit.** `/rows` returns row content and therefore writes one "
    "`audit.events` row per call (`action=db_browse`); `/tree` and `/columns` "
    "are metadata reads and are not audited.\n\n"
    "**Auth.** All `/api/*` routes require the portal session cookie issued by "
    "`POST /api/login`; the `/portal` surface is additionally gated by HTTP "
    "basic auth at the edge proxy. This is an internal admin API — not a "
    "keyed public surface (for that, see the `/v1` API and its API Keys)."
)


def _error_response(desc: str) -> dict[str, Any]:
    return {
        "description": desc,
        "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/Error"}}
        },
    }


DATABASE_OPENAPI: dict[str, Any] = {
    "openapi": "3.1.0",
    "info": {
        "title": "SE Engine — Admin Database API",
        "version": "1.0.0",
        "description": _DESCRIPTION,
    },
    "servers": [
        {
            "url": "/portal",
            "description": (
                "Admin portal, reverse-proxied by edge-proxy (which strips the "
                "`/portal` prefix and enforces basic auth)."
            ),
        }
    ],
    "security": [{"sessionCookie": []}],
    "tags": [
        {"name": "database", "description": "Read-only Postgres browser."}
    ],
    "paths": {
        "/api/database/tree": {
            "get": {
                "tags": ["database"],
                "operationId": "databaseTree",
                "summary": "List schemas and their tables",
                "description": (
                    "Returns the `app`, `audit` and `data` schemas, each with "
                    "its tables, a column count, and an estimated row count "
                    "(`pg_class.reltuples` — cheap, no per-table `COUNT`). "
                    "Metadata only; not audited."
                ),
                "responses": {
                    "200": {
                        "description": "The schema/table tree.",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "$ref": "#/components/schemas/TreeResponse"
                                },
                                "example": {
                                    "schemas": [
                                        {
                                            "schema": "app",
                                            "tables": [
                                                {"name": "users", "columns": 6,
                                                 "est_rows": 15},
                                                {"name": "api_tokens",
                                                 "columns": 9, "est_rows": 0},
                                            ],
                                        },
                                        {
                                            "schema": "audit",
                                            "tables": [
                                                {"name": "events",
                                                 "columns": 10,
                                                 "est_rows": 44443}
                                            ],
                                        },
                                        {
                                            "schema": "data",
                                            "tables": [
                                                {"name": "funnel",
                                                 "columns": 23, "est_rows": 22}
                                            ],
                                        },
                                    ]
                                },
                            }
                        },
                    },
                    "401": _error_response("Missing or invalid session cookie."),
                },
            }
        },
        "/api/database/schemas/{schema}/tables/{table}/columns": {
            "get": {
                "tags": ["database"],
                "operationId": "databaseColumns",
                "summary": "Column metadata for one table",
                "description": (
                    "Returns each column's name, SQL data type, nullability "
                    "and primary-key flag, ordered by ordinal position. "
                    "Metadata only; not audited."
                ),
                "parameters": [
                    {"$ref": "#/components/parameters/Schema"},
                    {"$ref": "#/components/parameters/Table"},
                ],
                "responses": {
                    "200": {
                        "description": "The table's columns.",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "$ref": "#/components/schemas/ColumnsResponse"
                                },
                                "example": {
                                    "schema": "data",
                                    "table": "funnel",
                                    "columns": [
                                        {"name": "_id", "data_type": "bigint",
                                         "nullable": False, "is_pk": True,
                                         "ordinal": 1},
                                        {"name": "deal_id", "data_type": "text",
                                         "nullable": False, "is_pk": False,
                                         "ordinal": 5},
                                    ],
                                },
                            }
                        },
                    },
                    "400": _error_response(
                        "Invalid schema (not app/audit/data) or malformed "
                        "table identifier."
                    ),
                    "401": _error_response("Missing or invalid session cookie."),
                    "404": _error_response("No such table in the schema."),
                },
            }
        },
        "/api/database/schemas/{schema}/tables/{table}/rows": {
            "get": {
                "tags": ["database"],
                "operationId": "databaseRows",
                "summary": "Paginated rows from one table",
                "description": (
                    "Returns a page of rows (`SELECT *`). When `order_by` is "
                    "omitted the server sorts by `_id` descending (newest "
                    "first) if that column exists. Secret columns are redacted "
                    "(see `redacted`). **Audited** — writes one `audit.events` "
                    "row (`action=db_browse`)."
                ),
                "parameters": [
                    {"$ref": "#/components/parameters/Schema"},
                    {"$ref": "#/components/parameters/Table"},
                    {
                        "name": "limit",
                        "in": "query",
                        "required": False,
                        "description": "Page size. Clamped to 1..200.",
                        "schema": {"type": "integer", "default": 50,
                                   "minimum": 1, "maximum": 200},
                    },
                    {
                        "name": "offset",
                        "in": "query",
                        "required": False,
                        "description": "Row offset (>= 0).",
                        "schema": {"type": "integer", "default": 0,
                                   "minimum": 0},
                    },
                    {
                        "name": "order_by",
                        "in": "query",
                        "required": False,
                        "description": (
                            "Column to sort by. Must be an existing column of "
                            "the table (rejected with 400 otherwise). Defaults "
                            "to `_id` when present."
                        ),
                        "schema": {"type": "string"},
                    },
                    {
                        "name": "dir",
                        "in": "query",
                        "required": False,
                        "description": "Sort direction.",
                        "schema": {"type": "string", "enum": ["asc", "desc"],
                                   "default": "asc"},
                    },
                ],
                "responses": {
                    "200": {
                        "description": "A page of rows.",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "$ref": "#/components/schemas/RowsResponse"
                                },
                                "example": {
                                    "schema": "data",
                                    "table": "funnel",
                                    "columns": ["_id", "deal_id", "stage"],
                                    "rows": [
                                        {"_id": 29, "deal_id": "D-1042",
                                         "stage": "Qualify"},
                                        {"_id": 28, "deal_id": "D-1041",
                                         "stage": "Propose"},
                                    ],
                                    "total": 22,
                                    "limit": 50,
                                    "offset": 0,
                                    "order_by": "_id",
                                    "dir": "desc",
                                    "redacted": [],
                                },
                            }
                        },
                    },
                    "400": _error_response(
                        "Invalid schema, malformed table identifier, unknown "
                        "`order_by` column, or bad `dir`."
                    ),
                    "401": _error_response("Missing or invalid session cookie."),
                    "403": _error_response(
                        "The database refused the read (permission denied)."
                    ),
                    "404": _error_response("No such table in the schema."),
                },
            }
        },
        "/api/database/openapi.json": {
            "get": {
                "tags": ["database"],
                "operationId": "databaseOpenapi",
                "summary": "This OpenAPI document",
                "description": "Returns this specification as JSON.",
                "responses": {
                    "200": {
                        "description": "The OpenAPI 3.1 document.",
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    }
                },
            }
        },
    },
    "components": {
        "securitySchemes": {
            "sessionCookie": {
                "type": "apiKey",
                "in": "cookie",
                "name": "se_admin_session",
                "description": (
                    "HMAC-signed session cookie issued by `POST /api/login`. "
                    "The `/portal` surface is additionally protected by HTTP "
                    "basic auth at the edge proxy."
                ),
            }
        },
        "parameters": {
            "Schema": {
                "name": "schema",
                "in": "path",
                "required": True,
                "description": "Database schema. One of app, audit, data.",
                "schema": {"type": "string", "enum": _SCHEMA_ENUM},
            },
            "Table": {
                "name": "table",
                "in": "path",
                "required": True,
                "description": (
                    "Table name. Must be a plain SQL identifier "
                    "(`^[A-Za-z_][A-Za-z0-9_]*$`) that exists in the schema."
                ),
                "schema": {"type": "string",
                           "pattern": "^[A-Za-z_][A-Za-z0-9_]*$"},
            },
        },
        "schemas": {
            "Error": {
                "type": "object",
                "description": "Uniform error envelope for the portal API.",
                "required": ["code", "message"],
                "properties": {
                    "code": {"type": "string",
                             "description": "Stable machine code, e.g. "
                                            "`validation`, `not_found`, "
                                            "`forbidden`, `unauthorized`, "
                                            "`internal`."},
                    "message": {"type": "string"},
                    "details": {"type": "object",
                                "additionalProperties": True},
                },
                "example": {"code": "not_found", "message": "no table data.nope"},
            },
            "TreeTable": {
                "type": "object",
                "required": ["name", "columns", "est_rows"],
                "properties": {
                    "name": {"type": "string"},
                    "columns": {"type": "integer",
                                "description": "Number of columns."},
                    "est_rows": {"type": "integer",
                                 "description": "Estimated row count "
                                                "(pg_class.reltuples)."},
                },
            },
            "SchemaGroup": {
                "type": "object",
                "required": ["schema", "tables"],
                "properties": {
                    "schema": {"type": "string", "enum": _SCHEMA_ENUM},
                    "tables": {"type": "array",
                               "items": {"$ref": "#/components/schemas/TreeTable"}},
                },
            },
            "TreeResponse": {
                "type": "object",
                "required": ["schemas"],
                "properties": {
                    "schemas": {"type": "array",
                                "items": {"$ref": "#/components/schemas/SchemaGroup"}}
                },
            },
            "ColumnMeta": {
                "type": "object",
                "required": ["name", "data_type", "nullable", "is_pk", "ordinal"],
                "properties": {
                    "name": {"type": "string"},
                    "data_type": {"type": "string",
                                  "description": "SQL type (information_schema)."},
                    "nullable": {"type": "boolean"},
                    "is_pk": {"type": "boolean",
                              "description": "Part of the primary key."},
                    "ordinal": {"type": "integer"},
                },
            },
            "ColumnsResponse": {
                "type": "object",
                "required": ["schema", "table", "columns"],
                "properties": {
                    "schema": {"type": "string", "enum": _SCHEMA_ENUM},
                    "table": {"type": "string"},
                    "columns": {"type": "array",
                                "items": {"$ref": "#/components/schemas/ColumnMeta"}},
                },
            },
            "RowsResponse": {
                "type": "object",
                "required": ["schema", "table", "columns", "rows", "total",
                             "limit", "offset", "order_by", "dir", "redacted"],
                "properties": {
                    "schema": {"type": "string", "enum": _SCHEMA_ENUM},
                    "table": {"type": "string"},
                    "columns": {"type": "array", "items": {"type": "string"},
                                "description": "Ordered column names for the "
                                               "page (render order)."},
                    "rows": {"type": "array",
                             "items": {"type": "object",
                                       "additionalProperties": True},
                             "description": "Row objects keyed by column name. "
                                            "Redacted cells are the string "
                                            "••••••."},
                    "total": {"type": "integer",
                              "description": "Total row count of the table."},
                    "limit": {"type": "integer"},
                    "offset": {"type": "integer"},
                    "order_by": {"type": ["string", "null"]},
                    "dir": {"type": "string", "enum": ["asc", "desc"]},
                    "redacted": {"type": "array", "items": {"type": "string"},
                                 "description": "Columns masked in this page."},
                },
            },
        },
    },
}
