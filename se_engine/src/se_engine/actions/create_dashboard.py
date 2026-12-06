"""create_dashboard: validate every embedded query, persist, mint URL token."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from se_engine.config import Settings
from se_engine.audit import write_audit_event
from se_engine.dashboards import (
    ALLOWED_LAYOUT_KEYS,
    CreateDashboardInput,
    DashboardBlock,
    DashboardParam,
    VegaSpecError,
    validate_vega_lite,
)
from se_engine.secure_query import (
    AggregateInput,
    InputError,
    QueryTableInput,
    build_aggregate,
    build_select,
)
from se_engine.secure_query.schemas import ALLOWED_OPS
from se_engine.secure_query.validators import coerce_value, validate_column
from se_engine.tokens import make_token
from .registry import ActionContext, ActionMeta, PermissionDenied, register_action

log = structlog.get_logger(__name__)


class CreateDashboardOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    url: str
    visibility: str
    persistent: bool
    expires_at: str | None
    version: int = 1
    parent_id: str | None = None


def _settings() -> Settings:
    # Lazy import so tests can patch.
    return Settings()  # type: ignore[call-arg]


def _validate_query(block_idx: int, q: Any, ctx: ActionContext) -> None:
    """Run secure_query builders to confirm the query is structurally valid.
    Raises secure_query errors which the dispatcher maps to LLM-visible errors."""
    if isinstance(q, AggregateInput):
        build_aggregate(q, ctx.table_registry)
    elif isinstance(q, QueryTableInput):
        build_select(q, ctx.table_registry)
    else:  # pragma: no cover - pydantic union already gates this
        raise InputError(f"block {block_idx}: query must be QueryTableInput or AggregateInput")


def _query_result_columns(q: Any, ctx: ActionContext) -> set[str]:
    """Return the set of column names the query will produce."""
    if isinstance(q, AggregateInput):
        cols = set(q.group_by)
        for m in q.metrics:
            cols.add(m.alias or f"{m.agg}_{m.column}")
        return cols
    if isinstance(q, QueryTableInput):
        if q.select:
            return set(q.select)
        entry = ctx.table_registry.get(q.table)
        return {c.name for c in entry.columns}
    return set()


def _require_in_result(block_idx: int, cols: set[str], col: str, label: str) -> None:
    if col not in cols:
        raise InputError(
            f"block {block_idx}: {label}={col!r} not in this query's output columns "
            f"({sorted(cols)}). For aggregates the output columns are "
            f"group_by + metric aliases (default alias is '{{agg}}_{{column}}')."
        )


def _vega_field_refs(fragment: Any) -> tuple[set[str], set[str]]:
    """Walk an authored vega_lite fragment and collect (referenced field
    names, names produced by transforms). `field` and `groupby` entries are
    references; `as` outputs (fold/calculate/window/aggregate/...) are
    produced names that references may legitimately target."""
    fields: set[str] = set()
    produced: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            f = node.get("field")
            if isinstance(f, str) and f != "*":
                fields.add(f)
            g = node.get("groupby")
            if isinstance(g, list):
                fields.update(x for x in g if isinstance(x, str))
            a = node.get("as")
            if isinstance(a, str):
                produced.add(a)
            elif isinstance(a, list):
                produced.update(x for x in a if isinstance(x, str))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(fragment)
    return fields, produced


def _validate_block(block_idx: int, block: DashboardBlock, ctx: ActionContext) -> None:
    # A spec field of the wrong type is never silently ignored: it would be
    # stored unvalidated and could shadow the real spec at render.
    present = {
        name
        for name in ("chart_spec", "vega_spec", "metric_spec", "table_spec")
        if getattr(block, name) is not None
    }
    allowed_specs = {
        "chart": {"chart_spec", "vega_spec"},
        "metric": {"metric_spec"},
        "table": {"table_spec"},
        "text": set(),
    }[block.type]
    stray = sorted(present - allowed_specs)
    if stray:
        raise InputError(
            f"block {block_idx}: {stray} not allowed when type={block.type!r}"
        )
    if block.type == "chart":
        if block.vega_spec is not None:
            if block.chart_spec is not None:
                raise InputError(
                    f"block {block_idx}: set chart_spec OR vega_spec, not both"
                )
            _validate_query(block_idx, block.vega_spec.query, ctx)
            cols = _query_result_columns(block.vega_spec.query, ctx)
            for d in block.vega_spec.derived:
                _require_in_result(block_idx, cols, d.of, "vega.derived.of")
                if d.kind == "ratio":
                    if not d.over:
                        raise InputError(
                            f"block {block_idx}: derived {d.name!r} kind='ratio' requires 'over'"
                        )
                    _require_in_result(block_idx, cols, d.over, "vega.derived.over")
                cols = cols | {d.name}
            try:
                validate_vega_lite(block.vega_spec.vega_lite)
            except VegaSpecError as e:
                raise InputError(f"block {block_idx}: {e}") from e
            # Same recovery loop the chart_spec path gets: a typo'd field name
            # fails HERE with the output columns listed, not as a blank chart.
            refs, produced_names = _vega_field_refs(block.vega_spec.vega_lite)
            unknown_fields = sorted(refs - cols - produced_names)
            if unknown_fields:
                raise InputError(
                    f"block {block_idx}: vega_lite references fields not in this "
                    f"query's output columns: {unknown_fields} (output columns: "
                    f"{sorted(cols)}; names produced by the fragment's own "
                    f"transforms may also be referenced)."
                )
            return
        if block.chart_spec is None:
            raise InputError(
                f"block {block_idx}: chart_spec or vega_spec required when type='chart'"
            )
        bad_layout = set(block.chart_spec.layout) - ALLOWED_LAYOUT_KEYS
        if bad_layout:
            raise InputError(
                f"block {block_idx}: layout keys not allowed: {sorted(bad_layout)}"
            )
        _validate_query(block_idx, block.chart_spec.query, ctx)
        # Verify x / y / color reference columns the query will actually produce.
        cols = _query_result_columns(block.chart_spec.query, ctx)
        # Derived columns are computed in Python over the fetched rows; their
        # source columns must exist in the query output, and the derived names
        # then become referenceable by x / y / color.
        for d in block.chart_spec.derived:
            _require_in_result(block_idx, cols, d.of, "chart.derived.of")
            if d.kind == "ratio":
                if not d.over:
                    raise InputError(
                        f"block {block_idx}: derived {d.name!r} kind='ratio' requires 'over'"
                    )
                _require_in_result(block_idx, cols, d.over, "chart.derived.over")
            cols = cols | {d.name}
        _require_in_result(block_idx, cols, block.chart_spec.x, "chart.x")
        y_cols = (
            [block.chart_spec.y] if isinstance(block.chart_spec.y, str)
            else list(block.chart_spec.y)
        )
        for y in y_cols:
            _require_in_result(block_idx, cols, y, "chart.y")
        if block.chart_spec.color:
            _require_in_result(block_idx, cols, block.chart_spec.color, "chart.color")
    elif block.type == "metric":
        if block.metric_spec is None:
            raise InputError(f"block {block_idx}: metric_spec required when type='metric'")
        _validate_query(block_idx, block.metric_spec.query, ctx)
        cols = _query_result_columns(block.metric_spec.query, ctx)
        _require_in_result(block_idx, cols, block.metric_spec.value_column, "metric.value_column")
    elif block.type == "table":
        if block.table_spec is None:
            raise InputError(f"block {block_idx}: table_spec required when type='table'")
        _validate_query(block_idx, block.table_spec.query, ctx)
        if block.table_spec.columns:
            cols = _query_result_columns(block.table_spec.query, ctx)
            for c in block.table_spec.columns:
                _require_in_result(block_idx, cols, c, "table.columns")
    elif block.type == "text":
        if not block.text:
            raise InputError(f"block {block_idx}: text required when type='text'")
    else:  # pragma: no cover - pydantic Literal already gates
        raise InputError(f"block {block_idx}: unknown type {block.type!r}")


def _tables_read(input: CreateDashboardInput) -> list[str]:
    """Every table the dashboard serves rows from (blocks and params)."""
    tables = {p.table for p in input.params}
    for row in input.rows:
        for block in row.blocks:
            for name in ("chart_spec", "vega_spec", "metric_spec", "table_spec"):
                query = getattr(getattr(block, name, None), "query", None)
                if query is not None:
                    tables.add(query.table)
    return sorted(tables)


async def _require_read(ctx: ActionContext, tables: list[str]) -> None:
    """The creator must be able to read every table the dashboard shows: the
    dashboard hands those rows, and full rows on drill-through, to its viewers.
    Without this, dashboard:create alone was enough to publish any table."""
    for table in tables:
        resource = f"table:{table}:read"
        if not await ctx.authz.allows(ctx.actor_email, "read", resource):
            raise PermissionDenied("create_dashboard", resource)


def _validate_param(idx: int, param: DashboardParam, ctx: ActionContext) -> None:
    """Validate a declared param's identifiers AT CREATE — exactly like an
    embedded query. Unknown table/column/op is rejected before the spec is
    stored. Only the *value* is supplied at render time."""
    entry = ctx.table_registry.get(param.table)        # IdentifierError if unknown/non-live
    col_spec = validate_column(entry, param.column)     # IdentifierError if unknown column
    if param.op not in ALLOWED_OPS:                     # defense in depth (pydantic already gates)
        raise InputError(f"param {param.name!r}: op {param.op!r} not in ALLOWED_OPS")
    # Reject a bad default early (coerce against the column's registered type).
    if param.default is not None and param.op not in ("is_null", "is_not_null"):
        if param.op == "in":
            if not isinstance(param.default, list):
                raise InputError(f"param {param.name!r}: 'in' default must be a list")
            for v in param.default:
                coerce_value(col_spec, v)               # CoercionError if bad
        else:
            coerce_value(col_spec, param.default)        # CoercionError if bad


@register_action(
    ActionMeta(
        name="create_dashboard",
        description=(
            "Create a dashboard from a spec. The spec is rows of blocks; each "
            "block is one of: chart, metric (single scalar), table (raw rows), "
            "text (markdown). Every chart/metric/table block carries a `query` "
            "field that must be a valid QueryTableInput or AggregateInput "
            "(validated by secure_query) — that query is a block's ONLY data "
            "source. Charts come in two forms: (a) `chart_spec` with a simple "
            "kind (bar/line/pie/scatter/area/histogram/stacked/stacked100/"
            "heatmap/box/combo) plus x/y/color; or (b) `vega_spec` with a raw "
            "`vega_lite` fragment for anything the Vega-Lite grammar can "
            "express — layered charts, faceted small multiples, reference "
            "lines/rules, dual encodings, annotations. In a vega_lite fragment "
            "encode fields by the query's OUTPUT column names, declare NO "
            "`data`/`datasets`/`url` (the platform injects the query rows as "
            "the sole data source and owns the theme `config`), and omit "
            "width/height unless you need fixed sizing. Blocks accept layout "
            "hints: `span` 1..4 (relative width within the row) and `tall` "
            "(double height) — use them for 'make it wide/big' requests. "
            "Rendered dashboards are interactive: viewers click chart segments "
            "and metrics to drill through to the underlying rows. DISCLOSURE "
            "you must weigh when choosing tables and visibility: drill-through "
            "returns FULL rows of the block's table (every registered column, "
            "not only the columns the chart displays), restricted only by the "
            "block query's row filters — aggregate-level shaping (having / "
            "sort / top-N limit) does NOT bind it. Anyone who can view the "
            "dashboard can read those rows; on a public dashboard that is "
            "anyone with the URL. Do not build blocks on tables whose other "
            "columns the dashboard's audience must not see. Returns a signed "
            "URL the user can open in a browser."
        ),
        permission_template="dashboard:{visibility}:create",
        input_model=CreateDashboardInput,
        output_model=CreateDashboardOutput,
        side_effects=["db_write", "dashboard_create"],
    )
)
async def create_dashboard_handler(
    ctx: ActionContext, input: CreateDashboardInput
) -> CreateDashboardOutput:
    # Make sure registry reflects current DB state for the secure_query checks.
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)

    # Validate every embedded query — defense in depth and clarity for the LLM.
    # This is the SINGLE validated creation path: an edited/cloned spec (parent_id
    # set) is held to exactly the same closed-set checks as a fresh one.
    block_idx = 0
    for row in input.rows:
        for block in row.blocks:
            _validate_block(block_idx, block, ctx)
            block_idx += 1

    # Validate declared params' identifiers + op at create time.
    for p_idx, param in enumerate(input.params):
        _validate_param(p_idx, param, ctx)

    await _require_read(ctx, _tables_read(input))

    settings = _settings()
    if not settings.DASHBOARD_URL_SECRET:
        raise RuntimeError(
            "DASHBOARD_URL_SECRET is not set; cannot mint dashboard tokens"
        )

    dashboard_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    if input.persistent:
        expires_at: datetime | None = None
    else:
        expires_at = now + timedelta(days=settings.DASHBOARD_DEFAULT_EPHEMERAL_DAYS)

    # Lineage: a clone/edit (parent_id set) links to its parent and bumps version.
    version = 1
    parent_id: str | None = None
    if input.parent_id:
        async with ctx.session_factory() as db:
            prow = (
                await db.execute(
                    text(
                        "SELECT id::text AS id, version FROM app.dashboards "
                        "WHERE id = CAST(:id AS UUID)"
                    ),
                    {"id": input.parent_id},
                )
            ).first()
        if prow is None:
            raise InputError(f"parent dashboard {input.parent_id!r} not found")
        parent_id = prow.id
        version = int(getattr(prow, "version", 1) or 1) + 1

    # parent_id is a column, not part of the stored spec — exclude it from the JSON.
    spec_json = json.dumps(
        input.model_dump(mode="json", exclude_none=True, exclude={"parent_id"}),
        default=str,
    )

    async with ctx.session_factory() as db:
        row = (
            await db.execute(
                text(
                    """
                    INSERT INTO app.dashboards
                      (id, owner_user_id, title, spec, visibility, persistent,
                       expires_at, version, parent_id, created_at, updated_at)
                    VALUES
                      (:id, :owner, :title, CAST(:spec AS JSONB), :visibility,
                       :persistent, :expires_at, :version,
                       CAST(:parent_id AS UUID), :now, :now)
                    RETURNING id::text AS id
                    """
                ),
                {
                    "id": dashboard_id,
                    "owner": ctx.actor_user_id,
                    "title": input.title,
                    "spec": spec_json,
                    "visibility": input.visibility,
                    "persistent": input.persistent,
                    "expires_at": expires_at,
                    "version": version,
                    "parent_id": parent_id,
                    "now": now,
                },
            )
        ).one()
        # R3: write the audit row in the SAME transaction as the dashboard
        # INSERT (mirrors insert_row) — both commit together below, so a
        # dashboard can never persist without its audit row. This replaces the
        # async "ok" breadcrumb dispatch() used to emit for create_dashboard.
        await write_audit_event(
            db,
            request_id=ctx.request_id,
            service=ctx.audit_service,
            action="create_dashboard",
            result="ok",
            actor_email=ctx.actor_email,
            resource=f"dashboard:{input.visibility}:create",
            payload={"id": row.id, "title": input.title},
        )
        await db.commit()

    token = make_token(
        settings.DASHBOARD_URL_SECRET,
        dashboard_id=row.id,
        owner_user_id=ctx.actor_user_id,
    )
    url = f"{settings.DASHBOARD_BASE_URL.rstrip('/')}/dash/{row.id}?t={token}"

    log.info(
        "dashboard_created",
        id=row.id, title=input.title,
        visibility=input.visibility, persistent=input.persistent,
        version=version, parent_id=parent_id,
    )

    return CreateDashboardOutput(
        id=row.id,
        url=url,
        visibility=input.visibility,
        persistent=input.persistent,
        expires_at=expires_at.isoformat() if expires_at else None,
        version=version,
        parent_id=parent_id,
    )
