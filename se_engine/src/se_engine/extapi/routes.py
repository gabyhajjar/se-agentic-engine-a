"""The /v1 gateway's HTTP surface (binds internal ``:8000`` — public only via
``edge-proxy`` ``/v1/*``).

Plain REST over the SAME ``se_engine.actions.dispatch()`` the bot and the MCP
gateway use: every call authenticates a static hashed bearer key
(``app.api_tokens``), passes a verb-aware scope gate (``api:read`` /
``api:write``), and then rides dispatch — which validates input against the
action's own Pydantic model, enforces the per-action kill switch, renders the
permission template, and evaluates the resolved user's authz globs
(default-deny). No /v1-specific query, authz, or audit logic exists; the two
gateway-side additions are the ROW CAP clamp (reads) and the RUNTIME DICTIONARY
pre-check (writes: taxonomy/key/format violations → 422 before any DB work —
sibling engines must respect the vocabulary).

Error envelope everywhere: ``{"code": ..., "message": ...}`` with a meaningful
HTTP status; denials are sanitized to "not permitted" (never revealing whether
authz or a kill switch denied).
"""

from __future__ import annotations

import datetime as _dt
import json
from decimal import Decimal
from typing import Any, Mapping

import structlog
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from pydantic import ValidationError
from ulid import ULID

from se_engine.actions import (
    REGISTRY,
    ActionContext,
    PermissionDenied,
    UnknownAction,
    action_enabled,
    action_verb,
    dispatch,
)
from se_engine.mcp.ratelimit import WINDOW_SECONDS, check_rate_limit
from se_engine.mcp.tools import clamp_arguments
from se_engine.secure_query import CoercionError, IdentifierError, InputError

from .auth import ResolvedKey, TokenAuthError, resolve_key
from .surface import V1_ACTIONS, required_scope
from .taxonomies import list_taxonomies

log = structlog.get_logger(__name__)

# /healthz + /metrics stay on the ROOT router: the Caddy matcher only forwards
# /v1* paths, so they are never publicly reachable (B1 lesson — no explicit
# blocking needed, unlike handle_path /portal/*).
system_router = APIRouter()
router = APIRouter(prefix="/v1")

_API_VERSION = "1.0.0"
_RL_PREFIX = "api:rl"

extapi_requests_total = Counter(
    "extapi_requests_total", "/v1 requests by route and result", ["route", "result"]
)
extapi_action_calls_total = Counter(
    "extapi_action_calls_total", "/v1 action dispatches", ["action", "result"]
)
extapi_auth_failures_total = Counter(
    "extapi_auth_failures_total", "/v1 auth failures by reason", ["reason"]
)
extapi_rate_limited_total = Counter(
    "extapi_rate_limited_total", "/v1 requests rejected by the per-key rate limit"
)


# ── health / metrics (root — not under /v1, not publicly routed) ─────────────


@system_router.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@system_router.get("/metrics")
async def metrics_endpoint() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


# ── serialization (data.* scalars: Decimal / date / datetime) ────────────────


def _json_default(o: Any) -> Any:
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, _dt.date):  # covers datetime too (datetime subclasses date)
        return o.isoformat()
    return str(o)


class _SafeJSONResponse(JSONResponse):
    """JSONResponse tolerant of DB scalar types from real ``data.*`` rows
    (NUMERIC → Decimal, DATE/TIMESTAMPTZ → date/datetime): serialized via
    :func:`_json_default` instead of raising ``TypeError`` → 500."""

    def render(self, content: Any) -> bytes:
        return json.dumps(content, default=_json_default, ensure_ascii=False).encode(
            "utf-8"
        )


# ── request plumbing ─────────────────────────────────────────────────────────


def _request_id(request: Request) -> str:
    """Honor an inbound X-Request-ID (the platform's end-to-end correlation
    ULID) else mint one. Memoized on request.state."""
    rid = getattr(request.state, "request_id", None)
    if rid:
        return str(rid)
    rid = request.headers.get("X-Request-ID") or str(ULID())
    request.state.request_id = rid
    return rid


def _ok(
    request: Request, payload: Any, *, status_code: int = 200
) -> _SafeJSONResponse:
    return _SafeJSONResponse(
        payload,
        status_code=status_code,
        headers={"X-Request-ID": _request_id(request)},
    )


def _error(
    request: Request,
    status: int,
    code: str,
    message: str,
    *,
    extra: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {"code": code, "message": message}
    if extra:
        body.update(extra)
    hdrs = {"X-Request-ID": _request_id(request), **(headers or {})}
    return _SafeJSONResponse(body, status_code=status, headers=hdrs)


def _bearer(request: Request) -> str:
    header = request.headers.get("Authorization") or ""
    prefix = "Bearer "
    if header.startswith(prefix):
        return header[len(prefix) :].strip()
    return ""


async def _authenticate(request: Request) -> ResolvedKey:
    """Resolve the bearer key. Raises :class:`TokenAuthError` (401)."""
    state = request.app.state
    return await resolve_key(
        state.session_factory, state.settings.MCP_TOKEN_PEPPER, _bearer(request)
    )


def _require_scope(key: ResolvedKey, scope: str) -> None:
    if not key.has_scope(scope):
        raise TokenAuthError(f"key missing required scope: {scope}", status=403)


async def _surface_enabled(state: Any) -> bool:
    """``features.extapi_enabled`` surface kill switch. FAIL OPEN (MCP parity):
    no runtime client or a settings-store error keeps the surface up."""
    runtime = getattr(state, "runtime_settings", None)
    if runtime is None:
        return True
    try:
        return bool(await runtime.get("features.extapi_enabled"))
    except Exception:
        return True


def _build_context(state: Any, key: ResolvedKey, request_id: str) -> ActionContext:
    """Assemble the ActionContext exactly as the worker/MCP paths do, but with
    the app_api session factory and the key-resolved actor. Unlike the MCP
    context, redis and the stream maxlens are ALWAYS wired — write handlers
    XADD queue:writeback / queue:outgoing after commit."""
    settings = state.settings
    return ActionContext(
        actor_email=key.webex_email,
        actor_user_id=key.actor_user_id,
        request_id=request_id,
        session_id=f"api:{request_id}",
        prompt_id=None,
        session_factory=state.session_factory,
        redis=state.redis,
        audit=state.audit,
        authz=state.authz,
        table_registry=state.table_registry,
        writeback_maxlen=int(settings.REDIS_STREAM_WRITEBACK_MAXLEN),
        outgoing_maxlen=int(settings.REDIS_STREAM_OUTGOING_MAXLEN),
        audit_service="api-gateway",
        runtime=getattr(state, "runtime_settings", None),
    )


# ── the dispatch choke point every /v1 data route funnels through ────────────

# Actions whose inputs get the runtime-dictionary pre-check: field name of the
# values dict inside the (already shaped) argument payload.
_DICTIONARY_CHECKED: dict[str, str] = {"insert_row": "row", "update_row": "changes"}


async def _dictionary_violations(
    state: Any, action_name: str, args: Mapping[str, Any]
) -> list[tuple[str, str]]:
    """Taxonomy/key/format violations for a /v1 write, per the runtime
    dictionary (60s-TTL, fail-open). Chat writes skip this check today; the
    EXTERNAL surface enforces vocabulary conformance up front so a sibling
    engine can never write a value the ingest validator would quarantine."""
    field = _DICTIONARY_CHECKED.get(action_name)
    if field is None:
        return []
    validator = getattr(state, "dictionary_validator", None)
    if validator is None:
        return []
    table = args.get("table")
    values = args.get(field)
    if not isinstance(table, str) or not isinstance(values, dict):
        return []  # shape errors are pydantic's job inside dispatch()
    try:
        return await validator.validate_row(table, values)
    except Exception as e:  # noqa: BLE001 — fail open like every dictionary reader
        log.warning("extapi_dictionary_check_failed", error=str(e))
        return []


async def _dispatch_action(
    request: Request,
    action_name: str,
    args: dict[str, Any],
    *,
    ok_status: int = 200,
) -> Response:
    """Authenticate → scope-gate → rate-limit → dictionary pre-check (writes) →
    clamp → dispatch → serialize. THE single path every /v1 data call takes."""
    state = request.app.state
    route = f"action:{action_name}"

    if not await _surface_enabled(state):
        extapi_requests_total.labels(route=route, result="disabled").inc()
        return _error(
            request, 503, "disabled", "the /v1 API surface is disabled"
        )

    try:
        key = await _authenticate(request)
        _require_scope(
            key,
            required_scope(
                action_name,
                read_scope=state.settings.EXTAPI_READ_SCOPE,
                write_scope=state.settings.EXTAPI_WRITE_SCOPE,
                side_effect_scope=state.settings.EXTAPI_SIDE_EFFECT_SCOPE,
            ),
        )
    except TokenAuthError as e:
        reason = "scope" if e.status == 403 else "token"
        extapi_auth_failures_total.labels(reason=reason).inc()
        headers = {"WWW-Authenticate": "Bearer"} if e.status == 401 else None
        return _error(
            request,
            e.status,
            "unauthorized" if e.status == 401 else "forbidden",
            str(e),
            headers=headers,
        )

    if action_name not in V1_ACTIONS or action_name not in REGISTRY:
        return _error(request, 404, "not_found", f"unknown action: {action_name}")

    # Per-key rate limit — charged only on dispatching calls, keyed on the key
    # hash (never the raw secret), separate `api:rl:` budget from /mcp.
    allowed = await check_rate_limit(
        state.redis,
        key.token_hash,
        int(state.settings.EXTAPI_RATE_LIMIT_PER_MINUTE),
        prefix=_RL_PREFIX,
    )
    if not allowed:
        extapi_rate_limited_total.inc()
        return _error(
            request,
            429,
            "rate_limited",
            "rate limit exceeded: too many requests for this key",
            headers={"Retry-After": str(WINDOW_SECONDS)},
        )

    # Vocabulary respect: reject taxonomy/key/format violations BEFORE dispatch
    # (and before any DB write) with the full violation list.
    violations = await _dictionary_violations(state, action_name, args)
    if violations:
        extapi_action_calls_total.labels(action=action_name, result="dictionary").inc()
        return _error(
            request,
            422,
            "dictionary",
            "value(s) violate the runtime dictionary — see /v1/taxonomies",
            extra={
                "violations": [
                    {"column": col, "message": msg} for col, msg in violations
                ]
            },
        )

    request_id = _request_id(request)
    clamped = clamp_arguments(action_name, args, int(state.settings.EXTAPI_ROW_CAP))
    ctx = _build_context(state, key, request_id)

    try:
        result = await dispatch(action_name, clamped, ctx)
    except PermissionDenied:
        # dispatch already wrote the 'denied' audit row. Sanitized: the caller
        # never learns whether authz or a kill switch denied.
        extapi_action_calls_total.labels(action=action_name, result="denied").inc()
        return _error(request, 403, "forbidden", "not permitted")
    except UnknownAction:
        extapi_action_calls_total.labels(action=action_name, result="error").inc()
        return _error(request, 404, "not_found", f"unknown action: {action_name}")
    except ValidationError as e:
        extapi_action_calls_total.labels(action=action_name, result="error").inc()
        return _error(
            request,
            400,
            "validation",
            "invalid input",
            extra={"errors": json.loads(json.dumps(e.errors()[:3], default=str))},
        )
    except (IdentifierError, InputError, CoercionError) as e:
        # secure_query rejections are safe to surface verbatim (05-secure-query.md).
        extapi_action_calls_total.labels(action=action_name, result="error").inc()
        return _error(request, 400, type(e).__name__, str(e))
    except ValueError as e:
        extapi_action_calls_total.labels(action=action_name, result="error").inc()
        if "no row with" in str(e):
            return _error(request, 404, "not_found", str(e))
        return _error(request, 400, "invalid", str(e))
    except PermissionError:
        # get_dashboard enforces owner-or-public itself with a bare PermissionError.
        extapi_action_calls_total.labels(action=action_name, result="denied").inc()
        return _error(request, 403, "forbidden", "not permitted")
    except Exception as e:  # noqa: BLE001 — sanitized; details go to the log
        log.exception("extapi_action_failed", action=action_name, error=str(e))
        extapi_action_calls_total.labels(action=action_name, result="error").inc()
        return _error(request, 500, "internal", "internal error")

    extapi_action_calls_total.labels(action=action_name, result="ok").inc()
    return _ok(request, result, status_code=ok_status)


# ── metadata endpoints (any api:* scope) ─────────────────────────────────────


async def _authenticate_metadata(request: Request) -> ResolvedKey | JSONResponse:
    """Metadata endpoints accept EITHER surface scope (a write-only key may
    introspect itself). Returns the key or an error response."""
    state = request.app.state
    if not await _surface_enabled(state):
        return _error(request, 503, "disabled", "the /v1 API surface is disabled")
    try:
        key = await _authenticate(request)
    except TokenAuthError as e:
        extapi_auth_failures_total.labels(reason="token").inc()
        return _error(
            request,
            e.status,
            "unauthorized",
            str(e),
            headers={"WWW-Authenticate": "Bearer"} if e.status == 401 else None,
        )
    settings = state.settings
    if not (
        key.has_scope(settings.EXTAPI_READ_SCOPE)
        or key.has_scope(settings.EXTAPI_WRITE_SCOPE)
    ):
        extapi_auth_failures_total.labels(reason="scope").inc()
        return _error(
            request,
            403,
            "forbidden",
            f"key missing required scope: {settings.EXTAPI_READ_SCOPE} "
            f"or {settings.EXTAPI_WRITE_SCOPE}",
        )
    return key


@router.get("")
@router.get("/")
async def api_index(request: Request) -> Response:
    """Unauthenticated API index: version + where everything lives. Serves as
    the live discovery entry point for integrators."""
    return _ok(
        request,
        {
            "service": "se-engine-api",
            "version": _API_VERSION,
            "openapi": "/v1/openapi.json",
            "reference": "architecture-redesign/09-external-api.md",
            "auth": "Authorization: Bearer <key> — mint keys in the admin portal "
            "(Identity → API Keys)",
            "endpoints": {
                "whoami": "GET /v1/whoami",
                "actions": "GET /v1/actions · POST /v1/actions/{name}",
                "tables": "GET /v1/tables · GET /v1/tables/{table} · "
                "POST /v1/tables/{table}/query · POST /v1/tables/{table}/aggregate",
                "rows": "POST /v1/tables/{table}/rows · "
                "PATCH /v1/tables/{table}/rows/{pk} · "
                "DELETE /v1/tables/{table}/rows/{pk}",
                "dashboards": "GET /v1/dashboards · POST /v1/dashboards · "
                "GET /v1/dashboards/{id}",
                "taxonomies": "GET /v1/taxonomies · GET /v1/taxonomies/{name}",
            },
        },
    )


@router.get("/whoami")
async def whoami(request: Request) -> Response:
    """Key introspection: who this key acts as, and what it can do — the
    principal's roles and effective permission globs (the same OR-set
    ``dispatch()`` evaluates)."""
    key = await _authenticate_metadata(request)
    if isinstance(key, JSONResponse):
        return key
    state = request.app.state
    roles = await state.authz.roles_for(key.webex_email)
    permissions = await state.authz.permissions_for(key.webex_email)
    return _ok(
        request,
        {
            "key_id": key.key_id,
            "name": key.name,
            "engine": key.engine,
            "acts_as": key.webex_email,
            "scopes": key.scopes,
            "roles": roles,
            "permissions": [
                {"action": p.action, "resource_pattern": p.resource_pattern}
                for p in permissions
            ],
        },
    )


@router.get("/actions")
async def list_actions(request: Request) -> Response:
    """The full /v1 action catalog: schema (derived from each action's own
    input model — cannot drift), verb, permission template, required scope,
    and the current kill-switch state."""
    key = await _authenticate_metadata(request)
    if isinstance(key, JSONResponse):
        return key
    state = request.app.state
    settings = state.settings
    runtime = getattr(state, "runtime_settings", None)
    items = []
    for name in V1_ACTIONS:
        handler = REGISTRY.get(name)
        if handler is None:  # defensive: surface entry without a handler
            continue
        items.append(
            {
                "name": name,
                "verb": action_verb(name),
                "description": handler.meta.description,
                "permission_template": handler.meta.permission_template,
                "required_scope": required_scope(
                    name,
                    read_scope=settings.EXTAPI_READ_SCOPE,
                    write_scope=settings.EXTAPI_WRITE_SCOPE,
                    side_effect_scope=settings.EXTAPI_SIDE_EFFECT_SCOPE,
                ),
                "side_effects": handler.meta.side_effects or [],
                "enabled": await action_enabled(runtime, name),
                "input_schema": handler.meta.input_model.model_json_schema(),
            }
        )
    return _ok(request, {"actions": items, "row_cap": int(settings.EXTAPI_ROW_CAP)})


@router.get("/taxonomies")
async def taxonomies_index(request: Request) -> Response:
    """The runtime vocabulary: every taxonomy's ACTIVE values (exactly the
    closed sets the write validators enforce) + the engine tags using each."""
    key = await _authenticate_metadata(request)
    if isinstance(key, JSONResponse):
        return key
    out = await list_taxonomies(request.app.state.session_factory)
    return _ok(request, {"taxonomies": out})


@router.get("/taxonomies/{name}")
async def taxonomy_detail(name: str, request: Request) -> Response:
    key = await _authenticate_metadata(request)
    if isinstance(key, JSONResponse):
        return key
    out = await list_taxonomies(request.app.state.session_factory, name)
    if out is None:
        return _error(request, 404, "not_found", f"unknown taxonomy: {name}")
    return _ok(request, {"taxonomies": out})


# ── generic action dispatch ──────────────────────────────────────────────────


async def _json_body(request: Request) -> dict[str, Any] | JSONResponse:
    # Read the actual bytes rather than trusting Content-Length: a client that
    # streams the body (chunked Transfer-Encoding — common for Go/Node/Java
    # SDKs that don't buffer to compute a length) sends a real body with NO
    # Content-Length header. Gating on the header would silently discard that
    # body and proceed as if the caller sent `{}` (near-blank insert / errored
    # update). An empty read is a genuinely bodyless request → `{}`.
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        body = json.loads(raw)
    except Exception:
        return _error(request, 400, "validation", "request body must be JSON")
    if body is None:
        return {}
    if not isinstance(body, dict):
        return _error(request, 400, "validation", "request body must be a JSON object")
    return body


@router.post("/actions/{action_name}")
async def call_action(action_name: str, request: Request) -> Response:
    """Generic dispatch: POST the action's input (see ``GET /v1/actions`` for
    the schema) and get the action's output back. Every registered action —
    including the side-effectful ones — is reachable here, RBAC permitting."""
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    return await _dispatch_action(request, action_name, body)


# ── tables: governed read/write (REST conveniences over the same actions) ────


@router.get("/tables")
async def get_tables(request: Request) -> Response:
    return await _dispatch_action(request, "list_tables", {})


@router.get("/tables/{table}")
async def get_table(table: str, request: Request) -> Response:
    return await _dispatch_action(request, "describe_table", {"table": table})


@router.post("/tables/{table}/query")
async def query_table_route(table: str, request: Request) -> Response:
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    return await _dispatch_action(request, "query_table", {**body, "table": table})


@router.post("/tables/{table}/aggregate")
async def aggregate_route(table: str, request: Request) -> Response:
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    return await _dispatch_action(request, "aggregate", {**body, "table": table})


@router.post("/tables/{table}/rows", status_code=201)
async def insert_row_route(table: str, request: Request) -> Response:
    """Insert one row. The body IS the row object (column → value). Writeback
    to the SharePoint workbook is asynchronous (eventually consistent)."""
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    return await _dispatch_action(
        request, "insert_row", {"table": table, "row": body}, ok_status=201
    )


@router.patch("/tables/{table}/rows/{pk_value}")
async def update_row_route(table: str, pk_value: str, request: Request) -> Response:
    """Update one row by primary key. The body IS the changes object."""
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    return await _dispatch_action(
        request,
        "update_row",
        {"table": table, "pk_value": pk_value, "changes": body},
    )


@router.delete("/tables/{table}/rows/{pk_value}")
async def delete_row_route(table: str, pk_value: str, request: Request) -> Response:
    return await _dispatch_action(
        request, "delete_row", {"table": table, "pk_value": pk_value}
    )


# ── dashboards ───────────────────────────────────────────────────────────────


@router.get("/dashboards")
async def dashboards_index(request: Request) -> Response:
    scope = request.query_params.get("scope", "all")
    return await _dispatch_action(request, "list_dashboards", {"scope": scope})


@router.post("/dashboards", status_code=201)
async def create_dashboard_route(request: Request) -> Response:
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    return await _dispatch_action(request, "create_dashboard", body, ok_status=201)


@router.get("/dashboards/{dashboard_id}")
async def dashboard_detail(dashboard_id: str, request: Request) -> Response:
    return await _dispatch_action(request, "get_dashboard", {"id": dashboard_id})
