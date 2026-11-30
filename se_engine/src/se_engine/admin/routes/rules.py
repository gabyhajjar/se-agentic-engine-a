"""Declarative nudge/escalation rules (W2: rules are runtime data).

- ``GET    /api/rules``                 — every ``app.rules`` row (sort, name order)
- ``POST   /api/rules``                 — create (full validation below)
- ``PUT    /api/rules/{name}``          — update (same validation)
- ``PUT    /api/rules/{name}/enabled``  — toggle only
- ``DELETE /api/rules/{name}``          — delete
- ``POST   /api/rules/{name}/preview``  — worker runs ONE rule, returns findings,
  sends nothing
- ``POST   /api/rules/scan-now``        — worker runs a full scan (cooldowns apply)

Validation (shared by POST/PUT — portal-authored rules are user input that the
generic executor will interpolate into secure_query filters, so identifiers are
checked against the live registry here, before the row is ever stored):

- ``family`` comes from the closed set (``date_threshold``/``anti_join``/
  ``join``), and each family's fields are rejected on the other families;
- ``source_table`` must be live in ``app.table_registry``;
- every referenced column must exist in that table's columns JSONB (plus the
  generated ``_id/_source_row/_ingested_at/_row_hash``);
- ``filters`` is a list of ``{column, op, value?}`` with a closed op set
  (``anti_filters``/``join_filters`` likewise, resolved against the
  anti/join table);
- ``anti_join``: ``anti_table`` live + its referenced columns exist on it,
  and an aging mode is set — ``anti_date_column`` (anti-side recency) or
  ``date_column`` (v1 source aging);
- ``join``: ``join_table`` live + its referenced columns (incl.
  ``join_display_column``) exist on it; ``date_column`` required (source
  side is exactly v1);
- exactly one of ``threshold_days`` / ``sla_ref`` (the latter must exist in
  ``app.sla_settings``) — every family;
- ``line_template`` placeholders come from the closed slot set the executor
  binds (parsed with ``string.Formatter``); ``{jdisplay}`` only for ``join``.
"""

from __future__ import annotations

import json
import re
import string
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from starlette.responses import JSONResponse

from ..downstream import DownstreamError
from ..route_helpers import request_id as get_request_id, write_audit

router = APIRouter(prefix="/api/rules", tags=["rules"])

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,62}$")

_ALLOWED_FILTER_OPS = {
    "eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "like",
    "is_null", "is_not_null",
}
_NULL_OPS = {"is_null", "is_not_null"}
_LIST_OPS = {"in", "not_in"}
_FILTER_KEYS = {"column", "op", "value"}
_GENERATED_COLUMNS = {"_id", "_source_row", "_ingested_at", "_row_hash"}
_TEMPLATE_PLACEHOLDERS = {
    "id", "display", "account", "owner", "severity", "date", "days", "limit",
    "extra",
}
_FAMILIES = {"date_threshold", "anti_join", "join"}
# Per-family fields, rejected when another family is declared: (field, required).
_ANTI_FIELDS = (
    ("anti_table", True),
    ("anti_join_source_column", True),
    ("anti_join_target_column", True),
    ("anti_filters", False),
    ("anti_date_column", False),
)
_JOIN_FIELDS = (
    ("join_table", True),
    ("join_source_column", True),
    ("join_target_column", True),
    ("join_filters", False),
    ("join_display_column", True),
)

# Column-bearing rule fields resolved against the SOURCE table: (field, required).
# date_column requiredness is family-dependent (see _column_error).
_COLUMN_FIELDS = (
    ("id_column", True),
    ("display_column", False),
    ("account_column", False),
    ("owner_column", False),
    ("date_column", True),
    ("extra_column", False),
    ("severity_column", False),
)


class RuleFields(BaseModel):
    """PUT body — everything but the name (which rides in the path)."""

    model_config = ConfigDict(extra="forbid")
    description: str | None = None
    family: str = "date_threshold"
    source_table: str
    id_column: str
    display_column: str | None = None
    account_column: str | None = None
    owner_column: str | None = None
    date_column: str | None = None
    extra_column: str | None = None
    severity_column: str | None = None
    filters: list[dict[str, Any]] = Field(default_factory=list)
    threshold_days: int | None = None
    sla_ref: str | None = None
    inclusive: bool = False
    marker: str = "⚪"
    escalate: bool = False
    escalate_values: list[str] | None = None
    entity_prefix: str | None = None
    line_template: str
    sort: int = 0
    enabled: bool = True
    anti_table: str | None = None
    anti_join_source_column: str | None = None
    anti_join_target_column: str | None = None
    anti_filters: list[dict[str, Any]] | None = None
    anti_date_column: str | None = None
    join_table: str | None = None
    join_source_column: str | None = None
    join_target_column: str | None = None
    join_filters: list[dict[str, Any]] | None = None
    join_display_column: str | None = None


class CreateRuleBody(RuleFields):
    name: str


class SetEnabledBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


# ────────── shared validation helper ──────────


def _filters_shape_error(
    filters: list[dict[str, Any]], label: str
) -> str | None:
    """Closed op set + per-op value shape, for any of the three filter lists."""
    for i, f in enumerate(filters):
        if not isinstance(f, dict):
            return f"{label}[{i}] must be an object"
        extra = set(f) - _FILTER_KEYS
        if extra:
            return f"{label}[{i}] has unknown keys: {sorted(extra)}"
        column, op = f.get("column"), f.get("op")
        if not isinstance(column, str) or not column:
            return f"{label}[{i}].column is required"
        if op not in _ALLOWED_FILTER_OPS:
            return (f"{label}[{i}].op {op!r} not in allowed set "
                    f"{sorted(_ALLOWED_FILTER_OPS)}")
        if op in _NULL_OPS:
            if f.get("value") is not None:
                return f"{label}[{i}].value must be omitted for {op}"
        elif op in _LIST_OPS:
            if not isinstance(f.get("value"), list) or not f["value"]:
                return f"{label}[{i}].value must be a non-empty list for {op}"
        elif "value" not in f or f.get("value") is None:
            return f"{label}[{i}].value is required for {op}"
    return None


def _shape_error(body: RuleFields) -> str | None:
    """Structural checks that need no DB access. Returns the first error."""
    if body.family not in _FAMILIES:
        return f"family {body.family!r} not in allowed set {sorted(_FAMILIES)}"
    for family, fields in (("anti_join", _ANTI_FIELDS), ("join", _JOIN_FIELDS)):
        for field, required in fields:
            if body.family == family:
                if required and getattr(body, field) is None:
                    return f"{field} is required for family {family!r}"
            elif getattr(body, field) is not None:
                return f"{field} is only valid for family {family!r}"
    if body.family == "anti_join":
        if body.anti_date_column is None and body.date_column is None:
            return ("family 'anti_join' needs an aging mode: anti_date_column "
                    "(anti-side recency) or date_column (source aging)")
    elif body.date_column is None:
        # date_threshold and join both age the source exactly like v1.
        return f"date_column is required for family {body.family!r}"
    if (body.threshold_days is None) == (body.sla_ref is None):
        return "exactly one of threshold_days / sla_ref is required"
    if body.threshold_days is not None and body.threshold_days < 0:
        return "threshold_days must be ≥ 0"
    for filters, label in ((body.filters, "filters"),
                           (body.anti_filters or [], "anti_filters"),
                           (body.join_filters or [], "join_filters")):
        error = _filters_shape_error(filters, label)
        if error is not None:
            return error
    placeholders = _TEMPLATE_PLACEHOLDERS | (
        {"jdisplay"} if body.family == "join" else set()
    )
    try:
        for _, field, _, _ in string.Formatter().parse(body.line_template):
            if field is None:
                continue
            if field not in placeholders:
                return (f"line_template placeholder {{{field}}} not in allowed "
                        f"set {sorted(placeholders)}")
    except ValueError as e:
        return f"line_template does not parse: {e}"
    return None


def _column_error(body: RuleFields, column_names: set[str]) -> str | None:
    """Every referenced column must exist on the source table."""
    allowed = column_names | _GENERATED_COLUMNS
    for field, required in _COLUMN_FIELDS:
        if field == "date_column" and body.family == "anti_join":
            # anti_join may keep its clock on the anti table (mode a);
            # _shape_error already enforced that ONE aging mode exists.
            required = False
        col = getattr(body, field)
        if col is None:
            if required:
                return f"{field} is required"
            continue
        if col not in allowed:
            return f"{field} {col!r} is not a column of {body.source_table!r}"
    for field in ("anti_join_source_column", "join_source_column"):
        col = getattr(body, field)
        if col is not None and col not in allowed:
            return f"{field} {col!r} is not a column of {body.source_table!r}"
    for i, f in enumerate(body.filters):
        if f.get("column") not in allowed:
            return (f"filters[{i}].column {f.get('column')!r} is not a column "
                    f"of {body.source_table!r}")
    return None


def _related_column_error(body: RuleFields, column_names: set[str]) -> str | None:
    """Every anti/join-side column must exist on the anti/join table."""
    allowed = column_names | _GENERATED_COLUMNS
    if body.family == "anti_join":
        table, filters, label = body.anti_table, body.anti_filters, "anti_filters"
        fields = ("anti_join_target_column", "anti_date_column")
    else:
        table, filters, label = body.join_table, body.join_filters, "join_filters"
        fields = ("join_target_column", "join_display_column")
    for field in fields:
        col = getattr(body, field)
        if col is not None and col not in allowed:
            return f"{field} {col!r} is not a column of {table!r}"
    for i, f in enumerate(filters or []):
        if f.get("column") not in allowed:
            return (f"{label}[{i}].column {f.get('column')!r} is not a column "
                    f"of {table!r}")
    return None


async def _lookup_columns(db: Any, table: str) -> set[str] | None:
    """Registry lookup: the table's column-name set, or None when not live."""
    row = (
        await db.execute(
            text("SELECT status, columns FROM app.table_registry "
                 "WHERE internal_name = :t"),
            {"t": table},
        )
    ).mappings().one_or_none()
    if row is None or row["status"] != "live":
        return None
    columns = row["columns"]
    if isinstance(columns, str):
        try:
            columns = json.loads(columns)
        except ValueError:
            columns = []
    return {c.get("name") for c in columns or [] if isinstance(c, dict)}


async def _validate_rule(db: Any, body: RuleFields) -> str | None:
    """Full contract validation. DB query order (stable for tests):
    (1) registry lookup for source_table, (2) registry lookup for the
    anti/join table iff family != date_threshold, (3) sla_settings lookup
    iff sla_ref."""
    error = _shape_error(body)
    if error is not None:
        return error
    column_names = await _lookup_columns(db, body.source_table)
    if column_names is None:
        return f"source_table {body.source_table!r} is not a live table"
    error = _column_error(body, column_names)
    if error is not None:
        return error
    if body.family in ("anti_join", "join"):
        label, related = (
            ("anti_table", body.anti_table) if body.family == "anti_join"
            else ("join_table", body.join_table)
        )
        related_columns = await _lookup_columns(db, str(related))
        if related_columns is None:
            return f"{label} {related!r} is not a live table"
        error = _related_column_error(body, related_columns)
        if error is not None:
            return error
    if body.sla_ref is not None:
        known = (
            await db.execute(
                text("SELECT count(*) FROM app.sla_settings WHERE name = :n"),
                {"n": body.sla_ref},
            )
        ).scalar_one()
        if not known:
            return f"sla_ref {body.sla_ref!r} does not exist in app.sla_settings"
    return None


def _rule_params(name: str, body: RuleFields, actor: str) -> dict[str, Any]:
    return {
        "name": name,
        "enabled": body.enabled,
        "description": body.description,
        "family": body.family,
        "source_table": body.source_table,
        "id_column": body.id_column,
        "display_column": body.display_column,
        "account_column": body.account_column,
        "owner_column": body.owner_column,
        "date_column": body.date_column,
        "extra_column": body.extra_column,
        "severity_column": body.severity_column,
        "filters": json.dumps(body.filters),
        "threshold_days": body.threshold_days,
        "sla_ref": body.sla_ref,
        "inclusive": body.inclusive,
        "marker": body.marker,
        "escalate": body.escalate,
        "escalate_values": (
            json.dumps(body.escalate_values)
            if body.escalate_values is not None else None
        ),
        "entity_prefix": body.entity_prefix,
        "line_template": body.line_template,
        "sort": body.sort,
        "anti_table": body.anti_table,
        "anti_join_source_column": body.anti_join_source_column,
        "anti_join_target_column": body.anti_join_target_column,
        "anti_filters": (
            json.dumps(body.anti_filters)
            if body.anti_filters is not None else None
        ),
        "anti_date_column": body.anti_date_column,
        "join_table": body.join_table,
        "join_source_column": body.join_source_column,
        "join_target_column": body.join_target_column,
        "join_filters": (
            json.dumps(body.join_filters)
            if body.join_filters is not None else None
        ),
        "join_display_column": body.join_display_column,
        "by": actor,
    }


def _row_to_json(row: Any) -> dict[str, Any]:
    out = dict(row)
    for k, v in list(out.items()):
        if hasattr(v, "isoformat"):
            out[k] = v.isoformat()
    for jsonb_field in ("filters", "escalate_values", "anti_filters",
                        "join_filters"):
        v = out.get(jsonb_field)
        if isinstance(v, str):
            try:
                out[jsonb_field] = json.loads(v)
            except ValueError:
                pass
    return out


# ────────── routes ──────────


@router.get("")
async def list_rules(request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        rows = (
            await db.execute(
                text("SELECT * FROM app.rules ORDER BY sort, name")
            )
        ).mappings().all()
    return JSONResponse({"rules": [_row_to_json(r) for r in rows]})


@router.post("", status_code=201)
async def create_rule(body: CreateRuleBody, request: Request) -> JSONResponse:
    if not _SLUG_RE.match(body.name):
        await write_audit(
            request, action="rule_create", result="error",
            resource=f"rule:{body.name}",
            error="name must be a lowercase slug ([a-z0-9_])",
        )
        raise HTTPException(
            status_code=400,
            detail={"code": "validation",
                    "message": "name must be a lowercase slug ([a-z0-9_], max 63)"},
        )
    factory = request.app.state.session_factory
    async with factory() as db:
        error = await _validate_rule(db, body)
        if error is not None:
            await write_audit(
                request, action="rule_create", result="error",
                resource=f"rule:{body.name}", error=error,
            )
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": error},
            )
        existing = (
            await db.execute(
                text("SELECT name FROM app.rules WHERE name = :n"),
                {"n": body.name},
            )
        ).scalar_one_or_none()
        if existing is not None:
            await write_audit(
                request, action="rule_create", result="error",
                resource=f"rule:{body.name}", error="rule already exists",
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "conflict",
                        "message": f"rule {body.name!r} already exists"},
            )
        await db.execute(
            text(
                """
                INSERT INTO app.rules
                  (name, enabled, description, family, source_table, id_column,
                   display_column, account_column, owner_column, date_column,
                   extra_column, severity_column, filters, threshold_days,
                   sla_ref, inclusive, marker, escalate, escalate_values,
                   entity_prefix, line_template, sort, anti_table,
                   anti_join_source_column, anti_join_target_column,
                   anti_filters, anti_date_column, join_table,
                   join_source_column, join_target_column, join_filters,
                   join_display_column, updated_by, updated_at)
                VALUES
                  (:name, :enabled, :description, :family, :source_table,
                   :id_column, :display_column, :account_column, :owner_column,
                   :date_column, :extra_column, :severity_column,
                   CAST(:filters AS JSONB), :threshold_days, :sla_ref,
                   :inclusive, :marker, :escalate,
                   CAST(:escalate_values AS JSONB), :entity_prefix,
                   :line_template, :sort, :anti_table,
                   :anti_join_source_column, :anti_join_target_column,
                   CAST(:anti_filters AS JSONB), :anti_date_column, :join_table,
                   :join_source_column, :join_target_column,
                   CAST(:join_filters AS JSONB), :join_display_column,
                   :by, now())
                """
            ),
            _rule_params(body.name, body, request.state.actor_email),
        )
        await db.commit()

    await write_audit(
        request, action="rule_create", result="ok",
        resource=f"rule:{body.name}",
        payload={"source_table": body.source_table,
                 "threshold_days": body.threshold_days, "sla_ref": body.sla_ref},
    )
    return JSONResponse({"name": body.name, "enabled": body.enabled},
                        status_code=201)


@router.put("/{name}")
async def edit_rule(name: str, body: RuleFields, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        error = await _validate_rule(db, body)
        if error is not None:
            await write_audit(
                request, action="rule_edit", result="error",
                resource=f"rule:{name}", error=error,
            )
            raise HTTPException(
                status_code=400,
                detail={"code": "validation", "message": error},
            )
        # NOTE: `enabled` is deliberately NOT updated here — the toggle route
        # owns it, so a full-shape PUT can never silently re-enable a rule.
        params = _rule_params(name, body, request.state.actor_email)
        params.pop("enabled")
        res = await db.execute(
            text(
                """
                UPDATE app.rules SET
                  description = :description, family = :family,
                  source_table = :source_table, id_column = :id_column,
                  display_column = :display_column,
                  account_column = :account_column, owner_column = :owner_column,
                  date_column = :date_column, extra_column = :extra_column,
                  severity_column = :severity_column,
                  filters = CAST(:filters AS JSONB),
                  threshold_days = :threshold_days, sla_ref = :sla_ref,
                  inclusive = :inclusive, marker = :marker, escalate = :escalate,
                  escalate_values = CAST(:escalate_values AS JSONB),
                  entity_prefix = :entity_prefix, line_template = :line_template,
                  sort = :sort,
                  anti_table = :anti_table,
                  anti_join_source_column = :anti_join_source_column,
                  anti_join_target_column = :anti_join_target_column,
                  anti_filters = CAST(:anti_filters AS JSONB),
                  anti_date_column = :anti_date_column,
                  join_table = :join_table,
                  join_source_column = :join_source_column,
                  join_target_column = :join_target_column,
                  join_filters = CAST(:join_filters AS JSONB),
                  join_display_column = :join_display_column,
                  updated_by = :by, updated_at = now()
                WHERE name = :name RETURNING name
                """
            ),
            params,
        )
        updated = res.scalar_one_or_none()
        await db.commit()
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": f"no rule {name!r}"},
        )

    await write_audit(
        request, action="rule_edit", result="ok",
        resource=f"rule:{name}",
        payload={"source_table": body.source_table,
                 "threshold_days": body.threshold_days, "sla_ref": body.sla_ref},
    )
    return JSONResponse({"name": name, "updated": True})


@router.put("/{name}/enabled")
async def set_enabled(
    name: str, body: SetEnabledBody, request: Request
) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        res = await db.execute(
            text("UPDATE app.rules SET enabled = :e, updated_by = :by, "
                 "updated_at = now() WHERE name = :n RETURNING name"),
            {"e": body.enabled, "by": request.state.actor_email, "n": name},
        )
        updated = res.scalar_one_or_none()
        await db.commit()
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": f"no rule {name!r}"},
        )

    await write_audit(
        request, action="rule_toggle", result="ok",
        resource=f"rule:{name}", payload={"enabled": body.enabled},
    )
    return JSONResponse({"name": name, "enabled": body.enabled})


@router.delete("/{name}")
async def delete_rule(name: str, request: Request) -> JSONResponse:
    factory = request.app.state.session_factory
    async with factory() as db:
        res = await db.execute(
            text("DELETE FROM app.rules WHERE name = :n RETURNING name"),
            {"n": name},
        )
        deleted = res.scalar_one_or_none()
        await db.commit()
    if deleted is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": f"no rule {name!r}"},
        )

    await write_audit(
        request, action="rule_delete", result="ok", resource=f"rule:{name}",
    )
    return JSONResponse({"name": name, "deleted": True})


@router.post("/scan-now")
async def scan_now(request: Request) -> JSONResponse:
    """Run a full rules-engine scan NOW (cooldowns/kill-switch apply — the
    worker reuses the running engine)."""
    downstream = request.app.state.downstream
    try:
        result = await downstream.rules_scan_now(
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="rules_scan_now", result="error", error=str(e),
        )
        raise

    await write_audit(
        request, action="rules_scan_now", result="ok",
        payload={"downstream_response": result},
    )
    return JSONResponse(result)


@router.post("/{name}/preview")
async def preview_rule(name: str, request: Request) -> JSONResponse:
    """Run ONE rule via the worker and return its findings — no cooldown, no
    delivery, no nudge_log."""
    downstream = request.app.state.downstream
    try:
        result = await downstream.rules_preview(
            name,
            request_id=get_request_id(request),
            actor_email=request.state.actor_email,
        )
    except DownstreamError as e:
        await write_audit(
            request, action="rule_preview", result="error",
            resource=f"rule:{name}", error=str(e),
        )
        if e.status == 404:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"no rule {name!r}"},
            )
        raise

    await write_audit(
        request, action="rule_preview", result="ok",
        resource=f"rule:{name}",
        payload={"findings": len(result.get("findings", []))},
    )
    return JSONResponse(result)
