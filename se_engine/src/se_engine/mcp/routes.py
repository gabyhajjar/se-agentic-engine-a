"""The MCP gateway's HTTP surface (binds internal ``:8000`` — public only via
``edge-proxy`` ``/mcp/*``).

Transport is **Streamable HTTP MCP**: a single JSON-RPC 2.0 endpoint at ``/mcp``
(the official ``mcp`` SDK is not vendored in this offline image, so a minimal,
documented subset is implemented — ``initialize``, ``ping``, ``notifications/*``,
``tools/list``, ``tools/call`` — returning ``application/json``, which the
Streamable-HTTP spec permits for non-streaming responses). Swapping in the SDK
later changes only this module; the dispatch/authz/audit path is untouched.

Every request carries a static bearer token (R5). The bearer is resolved ONCE per
POST into an already-provisioned ``webex_email`` (+ ``actor_user_id``); from there
``tools/call`` is IDENTICAL to the bot path — it calls the in-process
``se_engine.actions.dispatch()`` with an ``app_mcp`` session and the resolved
actor, so ``dispatch()`` renders the permission template and runs ``authz`` and
writes the audit breadcrumb. No MCP-specific query, authz, or audit logic exists.
"""

from __future__ import annotations

import datetime as _dt
import json
from decimal import Decimal
from typing import Any

import structlog
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from pydantic import ValidationError
from ulid import ULID

from se_engine.actions import ActionContext, PermissionDenied, UnknownAction, dispatch

from .auth import ResolvedToken, TokenAuthError, hash_token, resolve_token
from .ratelimit import WINDOW_SECONDS, check_rate_limit
from .tools import MCP_TOOLS, build_tool_specs, clamp_arguments, filter_enabled_specs

log = structlog.get_logger(__name__)

router = APIRouter()

_PROTOCOL_VERSION = "2025-06-18"
_SERVER_NAME = "se-engine-mcp"
_SERVER_VERSION = "0.1.0"

mcp_tool_calls_total = Counter(
    "mcp_tool_calls_total", "MCP tool calls by tool and result", ["tool", "result"]
)
mcp_auth_failures_total = Counter(
    "mcp_auth_failures_total", "MCP auth failures by reason", ["reason"]
)
mcp_rate_limited_total = Counter(
    "mcp_rate_limited_total", "MCP requests rejected by the in-app per-token rate limit"
)


# ── health / metrics ─────────────────────────────────────────────────────────


@router.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@router.get("/metrics")
async def metrics_endpoint() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


# ── bearer auth (surface gate) ───────────────────────────────────────────────


def _bearer(request: Request) -> str:
    header = request.headers.get("Authorization") or ""
    prefix = "Bearer "
    if header.startswith(prefix):
        return header[len(prefix) :].strip()
    return ""


async def _authenticate(request: Request) -> ResolvedToken:
    """Resolve + scope-check the bearer. Raises :class:`TokenAuthError`
    (401 unknown/expired/missing, 403 insufficient scope)."""
    state = request.app.state
    token = await resolve_token(
        state.session_factory, state.settings.MCP_TOKEN_PEPPER, _bearer(request)
    )
    required = state.settings.MCP_REQUIRED_SCOPE
    if not token.has_scope(required):
        raise TokenAuthError(f"token missing required scope: {required}", status=403)
    return token


def _build_context(state: Any, token: ResolvedToken, request_id: str) -> ActionContext:
    """Assemble the ActionContext exactly as the worker does, but with the app_mcp
    session factory and the token-resolved actor. Reads only — never mutates."""
    return ActionContext(
        actor_email=token.webex_email,
        actor_user_id=token.actor_user_id,
        request_id=request_id,
        session_id=f"mcp:{request_id}",
        prompt_id=None,
        session_factory=state.session_factory,
        redis=getattr(state, "redis", None),
        audit=state.audit,
        authz=state.authz,
        table_registry=state.table_registry,
        audit_service="mcp-gateway",
        # Per-action kill switch (W2): dispatch() denies a disabled action with
        # the same sanitized shape as an authz denial. Fail open when absent.
        runtime=getattr(state, "runtime_settings", None),
    )


# ── JSON-RPC helpers ─────────────────────────────────────────────────────────


def _json_default(o: Any) -> Any:
    """``json.dumps`` fallback for DB scalars from real ``data.*`` columns:
    ``Decimal`` → ``float`` (a clean JSON number, never a scientific-notation
    string like ``"1.2E+5"``), ``date``/``datetime`` → ISO 8601, anything else →
    ``str``. Shared by the text block and ``structuredContent`` so both agree."""
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, _dt.date):  # covers datetime too (datetime subclasses date)
        return o.isoformat()
    return str(o)


def _ok(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_ok(action_json: dict[str, Any]) -> dict[str, Any]:
    """An MCP tool result: the action JSON as a text content block plus the same
    payload as structuredContent, isError=false."""
    return {
        "content": [{"type": "text", "text": json.dumps(action_json, default=_json_default)}],
        "structuredContent": action_json,
        "isError": False,
    }


def _tool_err(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


async def _surface_enabled(state: Any) -> bool:
    """``features.mcp_enabled`` surface kill switch. Off = ``tools/list`` is
    empty and ``tools/call`` is refused (sanitized ``isError``, same shape as an
    authz denial). FAIL OPEN: no ``runtime_settings`` on app.state (old stacks,
    bare test apps) or any settings-store error means the surface stays up."""
    runtime = getattr(state, "runtime_settings", None)
    if runtime is None:
        return True
    try:
        return bool(await runtime.get("features.mcp_enabled"))
    except Exception:
        return True


class _SafeJSONResponse(JSONResponse):
    """A ``JSONResponse`` tolerant of DB scalar types (``Decimal``, ``date``/
    ``datetime``) that appear in ``structuredContent`` when a queried ``data.*``
    table has NUMERIC/DATE columns. It serializes them via :func:`_json_default`
    (Decimal→float, date→ISO 8601) so a real numeric/date result becomes JSON
    instead of raising ``TypeError`` → 500. (FastAPI's default ``JSONResponse``
    renders via ``json.dumps`` with no ``default``.)"""

    def render(self, content: Any) -> bytes:
        return json.dumps(content, default=_json_default, ensure_ascii=False).encode("utf-8")


# ── per-token rate limit (in-app; edge caddy:2-alpine has no rate_limit plugin) ──


def _is_dispatching(body: Any) -> bool:
    """True iff the JSON-RPC body carries at least one dispatching call
    (``tools/call`` — the ONLY method that reaches ``dispatch()``). Handshake and
    discovery methods (``initialize``, ``ping``, ``tools/list``, ``notifications/*``)
    are NOT charged against the per-token budget. A batch counts as one charge."""
    if isinstance(body, dict):
        return body.get("method") == "tools/call"
    if isinstance(body, list):
        return any(isinstance(m, dict) and m.get("method") == "tools/call" for m in body)
    return False


def _rate_limited_response(msg_id: Any) -> Response:
    """HTTP 429 with a JSON-RPC-shaped body (server error range) + ``Retry-After``.
    The transport gets a real 429 status AND a body it can parse like any other
    JSON-RPC reply; correlated to the request id when the body was a single call."""
    return JSONResponse(
        _rpc_error(msg_id, -32000, "rate limit exceeded: too many requests for this token"),
        status_code=429,
        headers={"Retry-After": str(WINDOW_SECONDS)},
    )


# ── the Streamable-HTTP MCP endpoint ─────────────────────────────────────────


async def _handle_message(
    state: Any, token: ResolvedToken, message: dict[str, Any]
) -> dict[str, Any] | None:
    """Handle one JSON-RPC message. Returns a response dict, or ``None`` for a
    notification (no ``id`` / ``notifications/*`` method → no reply)."""
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}
    row_cap = int(state.settings.MCP_ROW_CAP)

    if not isinstance(method, str):
        return _rpc_error(msg_id, -32600, "invalid request: missing method")

    if method.startswith("notifications/"):
        return None  # notifications get no response

    if method == "initialize":
        return _ok(
            msg_id,
            {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": _SERVER_NAME, "version": _SERVER_VERSION},
            },
        )

    if method == "ping":
        return _ok(msg_id, {})

    if method == "tools/list":
        if not await _surface_enabled(state):
            # Surface kill switch: advertise nothing while disabled.
            return _ok(msg_id, {"tools": []})
        specs = await filter_enabled_specs(
            build_tool_specs(row_cap), getattr(state, "runtime_settings", None)
        )
        return _ok(msg_id, {"tools": specs})

    if method == "tools/call":
        if not await _surface_enabled(state):
            # Same sanitized isError refusal shape as an authz denial.
            mcp_tool_calls_total.labels(
                tool=str(params.get("name")), result="disabled"
            ).inc()
            return _ok(msg_id, _tool_err("MCP surface disabled"))
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if name not in MCP_TOOLS:
            # Absent from the read-only surface (incl. every write tool) → not found.
            return _rpc_error(msg_id, -32602, f"unknown tool: {name!r}")

        request_id = str(ULID())
        clamped = clamp_arguments(name, arguments, row_cap)
        ctx = _build_context(state, token, request_id)
        try:
            action_json = await dispatch(name, clamped, ctx)
        except PermissionDenied:
            # dispatch already wrote the 'denied' audit row. Sanitize for the client.
            mcp_tool_calls_total.labels(tool=name, result="denied").inc()
            return _ok(msg_id, _tool_err("not permitted"))
        except UnknownAction:
            mcp_tool_calls_total.labels(tool=name, result="error").inc()
            return _ok(msg_id, _tool_err(f"unknown action: {name}"))
        except ValidationError as e:
            mcp_tool_calls_total.labels(tool=name, result="error").inc()
            return _ok(msg_id, _tool_err(f"invalid input: {e.errors()[:3]}"))
        except Exception as e:  # noqa: BLE001 — surfaced as an isError tool result
            log.exception("mcp_tool_failed", tool=name, error=str(e))
            mcp_tool_calls_total.labels(tool=name, result="error").inc()
            return _ok(msg_id, _tool_err("internal error"))

        mcp_tool_calls_total.labels(tool=name, result="ok").inc()
        return _ok(msg_id, _tool_ok(action_json))

    return _rpc_error(msg_id, -32601, f"method not found: {method}")


@router.post("/mcp")
@router.post("/mcp/")
async def mcp_endpoint(request: Request) -> Response:
    state = request.app.state

    # Surface gate: a valid, scoped bearer is required for EVERY MCP request.
    try:
        token = await _authenticate(request)
    except TokenAuthError as e:
        reason = "scope" if e.status == 403 else "token"
        mcp_auth_failures_total.labels(reason=reason).inc()
        headers = {"WWW-Authenticate": "Bearer"} if e.status == 401 else {}
        return JSONResponse({"error": str(e)}, status_code=e.status, headers=headers)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(_rpc_error(None, -32700, "parse error"), status_code=400)

    # Per-token rate limit (in-app; the shipped edge caddy:2-alpine has no
    # `rate_limit` plugin — see services/edge-proxy/Caddyfile). Charged ONLY for
    # dispatching requests (tools/call), so handshake/discovery stays free. Keyed on
    # the token HASH (never the raw bearer). Over the budget → HTTP 429 WITHOUT
    # dispatching. Fails open when Redis is down (read-only surface; see ratelimit).
    if _is_dispatching(body):
        token_hash = hash_token(state.settings.MCP_TOKEN_PEPPER, _bearer(request))
        allowed = await check_rate_limit(
            getattr(state, "redis", None),
            token_hash,
            int(getattr(state.settings, "MCP_RATE_LIMIT_PER_MINUTE", 0)),
        )
        if not allowed:
            mcp_rate_limited_total.inc()
            msg_id = body.get("id") if isinstance(body, dict) else None
            return _rate_limited_response(msg_id)

    if isinstance(body, list):  # JSON-RPC batch
        responses = [r for m in body if (r := await _handle_message(state, token, m))]
        if not responses:
            return Response(status_code=202)
        return _SafeJSONResponse(responses)

    if not isinstance(body, dict):
        return JSONResponse(_rpc_error(None, -32600, "invalid request"), status_code=400)

    response = await _handle_message(state, token, body)
    if response is None:
        return Response(status_code=202)
    return _SafeJSONResponse(response)
