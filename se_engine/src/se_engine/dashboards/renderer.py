"""Bounded-parallel block rendering."""

from __future__ import annotations

import os
import asyncio
import time
from typing import Any
from urllib.parse import urlencode

import structlog
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import metrics
from .cache import ResultCache
from .config import Settings
from .loader import LoadedDashboard
from .plotly_builder import apply_derived, build_chart
from .schemas import DashboardBlock, DashboardParam
from .drill import drill_payload
from .vega_builder import compile_chart, finalize
from .vega_guard import validate_vega_lite
from se_engine.secure_query import (
    AggregateInput,
    Filter,
    QueryTableInput,
    SortSpec,
    build_aggregate,
    build_select,
)
from se_engine.secure_query.builders import run as run_query
from se_engine.secure_query.registry import TableRegistry
from se_engine import telemetry

log = structlog.get_logger(__name__)


async def render_dashboard(
    settings: Settings,
    factory: async_sessionmaker[Any],
    table_registry: TableRegistry,
    dashboard: LoadedDashboard,
    *,
    param_values: dict[str, str] | None = None,
    cache: ResultCache | None = None,
    renderer: str | None = None,
) -> dict[str, Any]:
    """Traced wrapper: one ``dashboard.render`` span, one child per block."""
    with telemetry.tracer.start_as_current_span(
        "dashboard.render",
        attributes={"se.dashboard.id": str(dashboard.id)},
    ) as span:
        telemetry.set_attrs(
            span,
            se__dashboard__title=getattr(dashboard.spec, "title", None),
            se__dashboard__renderer=renderer,
        )
        return await _render_dashboard(
            settings, factory, table_registry, dashboard,
            param_values=param_values, cache=cache, renderer=renderer,
        )


async def _render_dashboard(
    settings: Settings,
    factory: async_sessionmaker,
    table_registry: TableRegistry,
    dashboard: LoadedDashboard,
    *,
    param_values: dict[str, str] | None = None,
    cache: ResultCache | None = None,
    renderer: str | None = None,
) -> dict[str, Any]:
    """Returns a context dict ready for the Jinja template. `renderer` overrides
    the env default (the route passes the runtime-settings value)."""
    param_values = param_values or {}
    semaphore = asyncio.Semaphore(settings.RENDER_BLOCK_CONCURRENCY)

    # PERF (P4): refresh the registry ONCE per render. Previously each block
    # opened its own refresh session (2N sessions for N blocks); now it is one
    # refresh + one session per block (~N+1). The refresh also surfaces the
    # current last_synced_at used as the result-cache invalidation token.
    await _refresh_registry(factory, table_registry)

    active_params = _active_params(dashboard.spec.params, param_values)

    renderer_mode = renderer if renderer is not None else settings.DASHBOARDS_RENDERER

    block_count = 0
    coros = []
    block_indices: list[tuple[int, int]] = []
    for r_idx, row in enumerate(dashboard.spec.rows):
        for b_idx, block in enumerate(row.blocks):
            block_indices.append((r_idx, b_idx))
            coros.append(
                _render_block(
                    semaphore, factory, table_registry, block,
                    f"{r_idx}-{b_idx}", active_params, cache,
                    renderer_mode=renderer_mode,
                )
            )
            block_count += 1

    results = await asyncio.gather(*coros, return_exceptions=False)

    rendered_rows: list[dict[str, Any]] = [
        {"blocks": [], "cols": sum(b.span for b in row.blocks)}
        for row in dashboard.spec.rows
    ]
    for (r_idx, _b_idx), result in zip(block_indices, results):
        rendered_rows[r_idx]["blocks"].append(result)

    controls = await _build_controls(
        factory, table_registry, dashboard.spec.params, param_values
    )

    return {
        "id": dashboard.id,
        "title": dashboard.spec.title,
        "description": dashboard.spec.description,
        "rows": rendered_rows,
        "controls": controls,
        "param_query": urlencode(
            [(k, v) for k, v in param_values.items() if k.startswith("p_")]
        ),
        "plotly_cdn_url": settings.PLOTLY_CDN_URL,
        "renderer": renderer_mode,
        "static_base": os.getenv("BASE_PATH", "") + "/dash/static",
        "block_count": block_count,
    }


async def collect_dashboard_data(
    settings: Settings,
    factory: async_sessionmaker,
    table_registry: TableRegistry,
    dashboard: LoadedDashboard,
    *,
    param_values: dict[str, str] | None = None,
    cache: ResultCache | None = None,
) -> list[dict[str, Any]]:
    """Return raw per-block rows for export (CSV). Re-uses the same effective
    query + cache + param path as the renderer."""
    param_values = param_values or {}
    await _refresh_registry(factory, table_registry)
    active_params = _active_params(dashboard.spec.params, param_values)

    out: list[dict[str, Any]] = []
    for r_idx, row in enumerate(dashboard.spec.rows):
        for b_idx, block in enumerate(row.blocks):
            if block.type == "text":
                continue
            # selected_spec() honors block.type — a stray spec field of another
            # type can never hijack the block's data source.
            spec = block.selected_spec()
            if spec is None:
                continue
            block_id = f"{r_idx}-{b_idx}"
            try:
                query = _effective_query(spec.query, active_params)
                rows = await _fetch_rows(factory, table_registry, query, cache)
                if block.type == "chart":
                    derived = getattr(spec, "derived", [])
                    if derived:
                        rows = apply_derived(rows, derived)
                cols = list(rows[0].keys()) if rows else []
                if block.type == "table" and block.table_spec.columns:
                    cols = block.table_spec.columns
                out.append(
                    {
                        "block_id": block_id,
                        "title": block.title or "",
                        "type": block.type,
                        "columns": cols,
                        "rows": rows,
                    }
                )
            except Exception as e:  # noqa: BLE001 — one bad block must not kill export
                log.warning("collect_block_error", block_id=block_id, error=str(e))
                out.append(
                    {
                        "block_id": block_id,
                        "title": block.title or "",
                        "type": block.type,
                        "columns": [],
                        "rows": [],
                        "error": str(e)[:200],
                    }
                )
    return out


async def _refresh_registry(
    factory: async_sessionmaker, table_registry: TableRegistry
) -> None:
    try:
        async with factory() as db:
            await table_registry.refresh(db)
    except Exception as e:  # noqa: BLE001
        log.warning("table_registry_refresh_failed", error=str(e))


async def _render_block(
    sem: asyncio.Semaphore,
    factory: async_sessionmaker[Any],
    table_registry: TableRegistry,
    block: DashboardBlock,
    block_id: str,
    active_params: list[tuple[DashboardParam, Any]],
    cache: ResultCache | None,
    renderer_mode: str = "vega",
) -> dict[str, Any]:
    with telemetry.tracer.start_as_current_span(
        "dashboard.block",
        attributes={"se.block.id": block_id, "se.block.type": str(block.type)},
    ) as span:
        telemetry.set_attrs(span, se__block__title=block.title)
        out = await _render_block_inner(
            sem, factory, table_registry, block, block_id, active_params, cache, renderer_mode
        )
        if isinstance(out, dict) and out.get("error"):
            span.set_attribute("se.block.error", str(out.get("error"))[:200])
        return out


async def _render_block_inner(
    sem: asyncio.Semaphore,
    factory: async_sessionmaker,
    table_registry: TableRegistry,
    block: DashboardBlock,
    block_id: str,
    active_params: list[tuple[DashboardParam, Any]],
    cache: ResultCache | None,
    renderer_mode: str = "vega",
) -> dict[str, Any]:
    """Render one block. Errors don't kill the page — return an error block."""
    base: dict[str, Any] = {
        "id": block_id,
        "type": block.type,
        "title": block.title,
        "span": block.span,
        "tall": block.tall,
    }

    try:
        async with sem:
            if block.type == "text":
                metrics.blocks_rendered_total.labels(kind="text").inc()
                base["markdown"] = block.text or ""
                return base

            # selected_spec() honors block.type — a stray spec field of another
            # type can never hijack the block's data source.
            spec = block.selected_spec()
            if spec is None:
                raise ValueError(f"block {block_id}: missing spec for type={block.type}")

            # Append param-derived filters (VALUE only) before secure_query builds
            # the statement. Identifiers (table/column/op) come from the stored,
            # create-validated spec; secure_query coerces + binds the value.
            query = _effective_query(spec.query, active_params)
            rows = await _fetch_rows(factory, table_registry, query, cache)

            if block.type == "chart":
                if block.vega_spec is not None:
                    if renderer_mode != "vega":
                        # The plotly rollback can't express a raw grammar block —
                        # surface an honest error card, not a silently empty chart.
                        raise ValueError(
                            "vega_spec blocks need the vega renderer "
                            "(DASHBOARDS_RENDERER is set to the plotly rollback)"
                        )
                    # LLM-authored grammar: re-guard at render (defense in
                    # depth), apply derived, then inject data + theme.
                    validate_vega_lite(block.vega_spec.vega_lite)
                    vrows = apply_derived(rows, block.vega_spec.derived)
                    base["vega"] = finalize(dict(block.vega_spec.vega_lite), vrows)
                elif renderer_mode == "vega":
                    crows = apply_derived(rows, block.chart_spec.derived)  # type: ignore[union-attr]
                    base["vega"] = finalize(
                        compile_chart(block.chart_spec, crows), crows  # type: ignore[arg-type]
                    )
                else:
                    fig = build_chart(block.chart_spec, rows)  # type: ignore[arg-type]
                    base["figure"] = fig
                base["drill"] = _drill_payload(table_registry, block, rows)
                metrics.blocks_rendered_total.labels(kind="chart").inc()
            elif block.type == "metric":
                m = block.metric_spec
                assert m is not None
                value = rows[0].get(m.value_column) if rows else None
                base["label"] = m.label
                base["unit"] = m.unit
                base["format"] = m.format
                base["value"] = _to_jsonable(value)
                base["drill"] = _drill_payload(table_registry, block, rows)
                metrics.blocks_rendered_total.labels(kind="metric").inc()
            elif block.type == "table":
                t = block.table_spec
                assert t is not None
                cols = t.columns or (list(rows[0].keys()) if rows else [])
                base["columns"] = cols
                base["rows"] = [{c: r.get(c) for c in cols} for r in rows]
                metrics.blocks_rendered_total.labels(kind="table").inc()
        return base
    except Exception as e:
        log.warning("block_render_error", block_id=block_id, error=str(e))
        metrics.blocks_rendered_total.labels(kind="error").inc()
        base["error"] = str(e)[:200]
        return base


def _drill_payload(
    table_registry: TableRegistry, block: DashboardBlock, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """Registry-aware drill descriptor for the template (disables drill on
    unregistered/derived columns, adds temporal value kinds)."""
    spec = block.selected_spec()
    entry = None
    if spec is not None:
        try:
            entry = table_registry.get(spec.query.table)
        except Exception:  # noqa: BLE001 — registry gap already surfaced by the query
            entry = None
    return drill_payload(block, entry, rows)


def _effective_query(
    query: AggregateInput | QueryTableInput,
    active_params: list[tuple[DashboardParam, Any]],
) -> AggregateInput | QueryTableInput:
    """Append the active params whose table matches this block's query table.
    Returns a COPY — the stored spec is never mutated. Only values cross over."""
    extra = [
        Filter(column=p.column, op=p.op, value=value)
        for (p, value) in active_params
        if p.table == query.table
    ]
    if not extra:
        return query
    return query.model_copy(update={"filters": [*query.filters, *extra]})


async def _fetch_rows(
    factory: async_sessionmaker,
    table_registry: TableRegistry,
    query: AggregateInput | QueryTableInput,
    cache: ResultCache | None,
) -> list[dict[str, Any]]:
    kind = "aggregate" if isinstance(query, AggregateInput) else "query"

    key: str | None = None
    if cache is not None:
        entry = table_registry.get(query.table)
        synced = str(entry.last_synced_at) if entry.last_synced_at else "0"
        key = cache.make_key(query.table, query.model_dump(mode="json"), synced)
        hit = await cache.get(key)
        if hit is not None:
            metrics.result_cache_total.labels(result="hit").inc()
            return hit
        metrics.result_cache_total.labels(result="miss").inc()

    start = time.perf_counter()
    if isinstance(query, AggregateInput):
        stmt = build_aggregate(query, table_registry)
    else:
        stmt = build_select(query, table_registry)
    async with factory() as db:
        raw = await run_query(db, stmt)
    metrics.block_query_latency_seconds.labels(kind=kind).observe(
        time.perf_counter() - start
    )
    rows = [{k: _to_jsonable(v) for k, v in r.items()} for r in raw]

    if cache is not None and key is not None:
        await cache.set(key, rows)
    return rows


# ────────── params ──────────


def _active_params(
    params: list[DashboardParam], param_values: dict[str, str]
) -> list[tuple[DashboardParam, Any]]:
    """Resolve each declared param to its render value (URL value or default).
    Inactive params (no value supplied, no default) are dropped."""
    out: list[tuple[DashboardParam, Any]] = []
    for p in params:
        key = f"p_{p.name}"
        present = key in param_values
        if p.op in ("is_null", "is_not_null"):
            if present:
                out.append((p, None))
            continue
        if present:
            raw: Any = param_values[key]
            if p.op == "in":
                raw = [v for v in str(raw).split(",") if v != ""]
                if not raw:
                    continue
        else:
            raw = p.default
        if raw is None:
            continue
        if p.op == "in" and isinstance(raw, list) and not raw:
            continue
        out.append((p, raw))
    return out


async def _build_controls(
    factory: async_sessionmaker,
    table_registry: TableRegistry,
    params: list[DashboardParam],
    param_values: dict[str, str],
) -> list[dict[str, Any]]:
    """Build the interactive control descriptors for the template. Dropdown
    option lists are a SELECT DISTINCT through secure_query."""
    controls: list[dict[str, Any]] = []
    for p in params:
        current = param_values.get(f"p_{p.name}")
        if current is None and p.default is not None:
            current = (
                ",".join(str(v) for v in p.default)
                if isinstance(p.default, list)
                else str(p.default)
            )
        ctl: dict[str, Any] = {
            "name": p.name,
            "control": p.control,
            "column": p.column,
            "op": p.op,
            "current": current if current is not None else "",
            "options": [],
        }
        if p.control == "dropdown":
            try:
                ctl["options"] = await _dropdown_options(factory, table_registry, p)
            except Exception as e:  # noqa: BLE001 — options are best-effort
                log.warning("dropdown_options_failed", param=p.name, error=str(e))
        controls.append(ctl)
    return controls


async def _dropdown_options(
    factory: async_sessionmaker, table_registry: TableRegistry, p: DashboardParam
) -> list[Any]:
    q = QueryTableInput(
        table=p.table,
        select=[p.column],
        distinct=True,
        sort=[SortSpec(column=p.column)],
        limit=1000,
    )
    stmt = build_select(q, table_registry)
    async with factory() as db:
        rows = await run_query(db, stmt)
    return [_to_jsonable(r.get(p.column)) for r in rows if r.get(p.column) is not None]


def _to_jsonable(v: Any) -> Any:
    """Convert types Plotly+JSON can't directly serialize."""
    from datetime import date, datetime
    from decimal import Decimal
    if v is None:
        return None
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v
