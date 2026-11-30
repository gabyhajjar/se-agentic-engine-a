"""FastAPI routes."""

from __future__ import annotations

import csv
import io
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import structlog
from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest

from . import metrics
from .drill import DrillError, build_drill_query, drill_meta, normalize_drill_value
from .errors import BadToken, Expired, NotFound, RenderError
from .loader import LoadedDashboard, load_dashboard
from .schemas import DashboardBlock
from .renderer import (
    _active_params,
    _effective_query,
    _fetch_rows,
    _refresh_registry,
    collect_dashboard_data,
    render_dashboard,
)
from se_engine.secure_query.errors import (
    CoercionError,
    IdentifierError,
    InputError,
)
from se_engine.secure_query.schemas import (
    MAX_LIMIT,
    AggregateInput,
    QueryTableInput,
)
from se_engine.tokens import BadDashboardToken, verify_token

log = structlog.get_logger(__name__)

router = APIRouter()

_TEMPLATE_ENV = Environment(
    loader=FileSystemLoader(str(Path(__file__).parent / "templates")),
    autoescape=select_autoescape(["html"]),
)


def _csp_headers(renderer: str = "vega") -> dict[str, str]:
    if renderer == "vega":
        # Vega mode is fully self-hosted (bundles under /dash/static) and uses
        # vega-interpreter (no eval) — the ONLY external hosts left are the
        # Cool Mist web fonts.
        script_src = "script-src 'self' 'unsafe-inline'; "
    else:
        script_src = "script-src 'self' https://cdn.plot.ly 'unsafe-inline'; "
    return {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        # edge-proxy applies its baseline CSP only when the app sends none
        # (`?Content-Security-Policy` in the Caddyfile), so this header is what
        # browsers actually enforce — it must carry frame-ancestors itself.
        "Content-Security-Policy": (
            "default-src 'self'; "
            + script_src +
            # Cool Mist web fonts are served from the Google Fonts CDN (stylesheet on
            # fonts.googleapis.com, font files on fonts.gstatic.com); allow both.
            "style-src 'self' https://fonts.googleapis.com 'unsafe-inline'; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'"
        ),
    }


def _param_values(request: Request) -> dict[str, str]:
    """Pull `?p_<name>=<value>` keys out of the query string. Only values cross
    the boundary; identifiers live in the create-validated stored spec."""
    return {k: v for k, v in request.query_params.items() if k.startswith("p_")}


def _cache(request: Request):
    return getattr(request.app.state, "cache", None)


async def _renderer(request: Request) -> str:
    """Runtime-editable renderer (dashboards.renderer), else the env default.
    RuntimeSettings.get() fails open to the env/code baseline internally."""
    rs = getattr(request.app.state, "runtime_settings", None)
    if rs is not None:
        try:
            return str(await rs.get("dashboards.renderer"))
        except Exception:  # noqa: BLE001 — never let settings break a render
            pass
    return str(request.app.state.settings.DASHBOARDS_RENDERER)


async def _drill_limit(request: Request) -> int:
    """Runtime-editable drill row cap (dashboards.drill_row_limit), else env."""
    rs = getattr(request.app.state, "runtime_settings", None)
    if rs is not None:
        try:
            return int(await rs.get("dashboards.drill_row_limit"))
        except Exception:  # noqa: BLE001
            pass
    return int(request.app.state.settings.DRILL_ROW_LIMIT)


async def _load_and_authorize(
    request: Request, dashboard_id: str, t: str | None, counter: Counter
) -> LoadedDashboard:
    """Shared by the render, /data, and drill endpoints — `counter` is the
    calling endpoint's own outcome counter (render_total or drill_total), so
    per-click drill failures never skew the page-render metrics."""
    settings = request.app.state.settings
    factory = request.app.state.session_factory

    try:
        dash = await load_dashboard(factory, dashboard_id)
    except NotFound:
        counter.labels(result="not_found").inc()
        raise

    if dash.expires_at is not None and dash.expires_at < datetime.now(timezone.utc):
        counter.labels(result="expired").inc()
        raise Expired(f"dashboard {dashboard_id} expired")

    if dash.visibility != "public":
        if not t:
            counter.labels(result="denied").inc()
            raise BadToken("token required for private dashboards")
        try:
            verify_token(
                settings.DASHBOARD_URL_SECRET,
                t,
                expected_dashboard_id=dashboard_id,
                max_age_seconds=settings.DASHBOARD_TOKEN_TTL_DAYS * 24 * 3600,
            )
        except BadDashboardToken as e:
            counter.labels(result="denied").inc()
            raise BadToken(str(e)) from e

    return dash


@router.get("/dash/{dashboard_id}")
async def render_html(
    dashboard_id: str,
    request: Request,
    t: str | None = Query(default=None),
) -> Response:
    start = time.perf_counter()
    try:
        dash = await _load_and_authorize(request, dashboard_id, t, metrics.render_total)
    except NotFound:
        return JSONResponse({"code": "not_found", "message": "dashboard not found"}, status_code=404)
    except Expired:
        return JSONResponse({"code": "expired", "message": "dashboard expired"}, status_code=410)
    except BadToken as e:
        return JSONResponse({"code": "denied", "message": str(e)}, status_code=403)

    try:
        ctx = await render_dashboard(
            request.app.state.settings,
            request.app.state.session_factory,
            request.app.state.table_registry,
            dash,
            param_values=_param_values(request),
            cache=_cache(request),
            renderer=await _renderer(request),
        )
    except RenderError as e:
        metrics.render_total.labels(result="error").inc()
        return JSONResponse({"code": "render_error", "message": str(e)}, status_code=500)
    except Exception as e:  # noqa: BLE001
        metrics.render_total.labels(result="error").inc()
        log.exception("render_unhandled", error=str(e))
        return JSONResponse({"code": "render_error", "message": "internal error"}, status_code=500)

    renderer = ctx.get("renderer", "vega")
    template_name = "dashboard_vega.html" if renderer == "vega" else "dashboard.html"
    template = _TEMPLATE_ENV.get_template(template_name)
    html = template.render(**ctx)
    metrics.render_total.labels(result="ok").inc()
    metrics.render_latency_seconds.observe(time.perf_counter() - start)
    return HTMLResponse(html, headers=_csp_headers(renderer))


@router.get("/dash/{dashboard_id}/data")
async def render_json(
    dashboard_id: str,
    request: Request,
    t: str | None = Query(default=None),
    format: str = Query(default="json"),
) -> Response:
    try:
        dash = await _load_and_authorize(request, dashboard_id, t, metrics.render_total)
    except NotFound:
        return JSONResponse({"code": "not_found"}, status_code=404)
    except Expired:
        return JSONResponse({"code": "expired"}, status_code=410)
    except BadToken as e:
        return JSONResponse({"code": "denied", "message": str(e)}, status_code=403)

    if format == "csv":
        try:
            blocks = await collect_dashboard_data(
                request.app.state.settings,
                request.app.state.session_factory,
                request.app.state.table_registry,
                dash,
                param_values=_param_values(request),
                cache=_cache(request),
            )
        except Exception as e:  # noqa: BLE001
            log.exception("csv_export_unhandled", error=str(e))
            return JSONResponse({"code": "render_error"}, status_code=500)
        body = _blocks_to_csv(blocks)
        return PlainTextResponse(
            body,
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="dashboard-{dashboard_id}.csv"'
            },
        )

    try:
        ctx = await render_dashboard(
            request.app.state.settings,
            request.app.state.session_factory,
            request.app.state.table_registry,
            dash,
            param_values=_param_values(request),
            cache=_cache(request),
            renderer=await _renderer(request),
        )
    except Exception as e:  # noqa: BLE001
        log.exception("render_unhandled", error=str(e))
        return JSONResponse({"code": "render_error"}, status_code=500)
    return JSONResponse(
        {
            "id": ctx["id"],
            "title": ctx["title"],
            "rows": ctx["rows"],
        }
    )


@router.get("/dash/{dashboard_id}/block/{block_id}/rows")
async def drill_rows(
    dashboard_id: str,
    block_id: str,
    request: Request,
    t: str | None = Query(default=None),
    v: str | None = Query(default=None),
) -> Response:
    """Drill-through: the raw rows behind a block, optionally narrowed to the
    clicked category values — `v` filters the block's primary drill column,
    `g_<column>` pins any other group_by column of the clicked segment. Same
    auth as the page (public / signed token); same param mechanism (?p_*);
    query rebuilt server-side from the STORED spec through secure_query on the
    read-only role. No audit row: this is a per-click read in the same class
    as /data."""
    try:
        dash = await _load_and_authorize(request, dashboard_id, t, metrics.drill_total)
    except NotFound:
        return JSONResponse({"code": "not_found"}, status_code=404)
    except Expired:
        return JSONResponse({"code": "expired"}, status_code=410)
    except BadToken as e:
        return JSONResponse({"code": "denied", "message": str(e)}, status_code=403)

    block = None
    for r_idx, row in enumerate(dash.spec.rows):
        for b_idx, blk in enumerate(row.blocks):
            if f"{r_idx}-{b_idx}" == block_id:
                block = blk
    if block is None:
        metrics.drill_total.labels(result="not_found").inc()
        return JSONResponse({"code": "not_found", "message": "no such block"}, status_code=404)

    factory = request.app.state.session_factory
    table_registry = request.app.state.table_registry
    # Same refresh the render paths do: keeps the cache-key sync token current
    # and recovers from a failed best-effort startup refresh.
    await _refresh_registry(factory, table_registry)

    # DRILL_ROW_LIMIT+1 detects truncation; secure_query caps limits at
    # MAX_LIMIT, so clamp below it or the sentinel row could never arrive.
    limit = min(await _drill_limit(request), MAX_LIMIT - 1)
    try:
        meta = drill_meta(block)
        values: dict[str, str] = {
            k[2:]: val for k, val in request.query_params.items() if k.startswith("g_")
        }
        if v is not None:
            if meta["column"] is None:
                raise DrillError(
                    "this block has no category column; call without a value"
                )
            values[meta["column"]] = v
        entry = _registry_entry(table_registry, block)
        values = {
            col: normalize_drill_value(entry, col, val) for col, val in values.items()
        }
        query: AggregateInput | QueryTableInput = build_drill_query(
            block, values=values or None, limit=limit + 1
        )
        active = _active_params(dash.spec.params, _param_values(request))
        query = _effective_query(query, active)
        rows = await _fetch_rows(factory, table_registry, query, _cache(request))
    except DrillError as e:
        metrics.drill_total.labels(result="bad_request").inc()
        return JSONResponse({"code": "not_drillable", "message": str(e)}, status_code=400)
    except (IdentifierError, InputError, CoercionError) as e:
        metrics.drill_total.labels(result="bad_request").inc()
        return JSONResponse({"code": "bad_query", "message": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        metrics.drill_total.labels(result="error").inc()
        log.exception("drill_unhandled", error=str(e))
        return JSONResponse({"code": "drill_error"}, status_code=500)

    truncated = len(rows) > limit
    rows = rows[:limit]
    metrics.drill_total.labels(result="ok").inc()
    return JSONResponse(
        {
            "table": query.table,
            "column": meta["column"] if v is not None else None,
            "value": values.get(meta["column"]) if v is not None else None,
            "values": values,
            "columns": list(rows[0].keys()) if rows else [],
            "rows": rows,
            "truncated": truncated,
            "limit": limit,
        }
    )


def _registry_entry(table_registry: Any, block: DashboardBlock) -> Any:
    """Best-effort registry lookup for drill value normalization; the query
    itself is still fully validated by secure_query regardless."""
    spec = block.selected_spec()
    if spec is None:
        return None
    try:
        return table_registry.get(spec.query.table)
    except Exception:  # noqa: BLE001 — unknown table surfaces later as IdentifierError
        return None


def _blocks_to_csv(blocks: list[dict]) -> str:
    """Flatten per-block rows into one CSV. Each row is prefixed with its block id
    and title; columns are the union across blocks."""
    all_cols: list[str] = []
    for b in blocks:
        for c in b.get("columns", []):
            if c not in all_cols:
                all_cols.append(c)
    header = ["block_id", "block_title", *all_cols]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for b in blocks:
        bid = b.get("block_id", "")
        title = b.get("title", "")
        for r in b.get("rows", []):
            w.writerow([bid, title, *[_csv_cell(r.get(c)) for c in all_cols]])
    return buf.getvalue()


def _csv_cell(v) -> str:
    if v is None:
        return ""
    return str(v)


@router.get("/healthz")
async def healthz() -> JSONResponse:
    # Liveness only, matching the folded se_engine roles' convention
    # (GET /healthz -> 200 {"status": "ok"}). A read-only render process needs no
    # deep DB probe here: block queries surface their own errors per-block, and the
    # container is gated on `migrate` completing, not on this endpoint.
    return JSONResponse({"status": "ok"})


@router.get("/metrics")
async def metrics_endpoint() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
