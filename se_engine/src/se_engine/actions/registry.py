"""Action registry, dispatcher, and ActionContext."""

from __future__ import annotations

import json
import string
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import structlog
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker

# runtime_settings never imports actions (one-way dependency), so this import
# cannot cycle; keep it that way — the kill-switch definitions register here.
from se_engine import runtime_settings
from se_engine import telemetry
from se_engine.audit import AuditWriter
from se_engine.authz import Authz
from se_engine.secure_query.registry import TableRegistry

log = structlog.get_logger(__name__)


# ────────── action metadata ──────────


VERB_BY_ACTION: dict[str, str] = {
    "list_tables": "read",
    "describe_table": "read",
    "query_table": "read",
    "aggregate": "read",
    "insert_row": "write",
    "update_row": "write",
    "delete_row": "delete",
    "approve_invite_drafts": "write",
    "create_dashboard": "create",
    "list_dashboards": "read",
    "get_dashboard": "read",
    "search_knowledge": "read",
    # Daily Brief demo actions (2026-07-20)
    "daily_brief": "read",
    "escalate_tac_case": "write",
    "create_case_space": "write",
}


def action_verb(action_name: str) -> str:
    return VERB_BY_ACTION.get(action_name, "read")


# Mutating actions whose handler writes its audit row inside its OWN DB
# transaction (R3, 05-data-and-secure-query.md). For these, dispatch() SKIPS the
# terminal async "ok" breadcrumb — the handler already recorded it same-tx.
SAME_TX_AUDIT_ACTIONS: frozenset[str] = frozenset(
    {
        "insert_row",
        "update_row",
        "delete_row",
        "create_dashboard",
        # BulkInserter writes the batch "bulk_insert" audit row in the insert
        # transaction — that row IS this action's audit row.
        "approve_invite_drafts",
        # Both update tac_cases and write their audit row in that transaction;
        # the Webex side effects are recorded in the payload of that same row.
        "escalate_tac_case",
        "create_case_space",
    }
)


@dataclass
class ActionMeta:
    name: str
    description: str
    permission_template: str  # e.g. "table:{table}:read", or "table:*:read" for no placeholder
    input_model: type[BaseModel]
    output_model: type[BaseModel] | None = None
    side_effects: list[str] | None = None


@dataclass
class ActionHandler:
    meta: ActionMeta
    fn: Callable[..., Awaitable[Any]]


REGISTRY: dict[str, ActionHandler] = {}


def action_setting_key(action_name: str) -> str:
    """The runtime-setting key for an action's kill switch (W2)."""
    return f"actions.{action_name}.enabled"


def register_action(
    meta: ActionMeta,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    def decorator(
        fn: Callable[..., Awaitable[Any]],
    ) -> Callable[..., Awaitable[Any]]:
        if meta.name in REGISTRY:
            raise RuntimeError(f"duplicate action: {meta.name}")
        REGISTRY[meta.name] = ActionHandler(meta=meta, fn=fn)
        # W2: every action gets a validated, audited, hot-reloaded kill switch
        # for free — the definition registers as an import side effect, so any
        # process importing se_engine.actions can read/write the flag.
        runtime_settings.register_definition(
            runtime_settings.SettingDef(
                key=action_setting_key(meta.name),
                value_type="bool",
                default=True,
                category="actions",
                description=(
                    f"Expose the {meta.name} action to chat/MCP/portal callers."
                ),
            )
        )
        log.info("action_registered", name=meta.name)
        return fn

    return decorator


async def action_enabled(runtime: Any, action_name: str) -> bool:
    """Resolve the ``actions.<name>.enabled`` kill switch via a runtime-settings
    client. FAIL OPEN: no client (``runtime`` is None — old call sites, tests,
    processes without settings wiring) or any resolution error means enabled —
    a broken settings store must never take the chat/MCP surface down."""
    if runtime is None:
        return True
    try:
        return bool(await runtime.get(action_setting_key(action_name)))
    except Exception as e:  # noqa: BLE001 — fail open by design
        log.warning("action_enabled_check_failed", action=action_name, error=str(e))
        return True


# ────────── permission template rendering ──────────


def render_permission_template(template: str, validated: BaseModel) -> str:
    """Fill `{field}` placeholders from the validated input model. Fields not
    present default to the literal `*` so static templates work too."""
    field_values = validated.model_dump()

    class _SafeDict(dict):
        def __missing__(self, key: str) -> str:
            return "*"

    return string.Formatter().vformat(template, (), _SafeDict(field_values))


# ────────── dispatch ──────────


class ActionDispatchError(Exception):
    """Base for action errors surfaced to the orchestrator."""


class UnknownAction(ActionDispatchError):
    pass


class PermissionDenied(ActionDispatchError):
    def __init__(self, action: str, resource: str) -> None:
        self.action = action
        self.resource = resource
        super().__init__(f"permission denied: {action} on {resource}")


class ActionDisabled(PermissionDenied):
    """The action's runtime kill switch (``actions.<name>.enabled``) is off.

    Subclasses :class:`PermissionDenied` so every existing catch site (the
    orchestrator's tool loop, the MCP gateway) sanitizes it exactly like an
    authz denial — the caller learns "not permitted", nothing more."""

    def __init__(self, action: str) -> None:
        self.action = action
        self.resource = f"action:{action}"
        ActionDispatchError.__init__(
            self,
            f"action disabled: {action} "
            f"(runtime setting {action_setting_key(action)} is false)",
        )


# ────────── ActionContext ──────────


@dataclass
class ActionContext:
    actor_email: str
    actor_user_id: int
    request_id: str
    session_id: str  # webex_thread_id
    prompt_id: str | None
    session_factory: async_sessionmaker
    redis: Any
    audit: AuditWriter
    authz: Authz
    table_registry: TableRegistry
    # Caps applied to XADD queue:writeback / queue:outgoing so the streams are
    # bounded; see architecture/02-data-model.md § Stream retention. Populated
    # from settings at context construction so actions honor the configured
    # retention, never a hardcoded copy of the default.
    writeback_maxlen: int = 10_000
    outgoing_maxlen: int = 100_000
    # Service label stamped on same-tx audit rows written by mutating handlers
    # (R3). Matches the async PgAuditWriter's `service` for this process.
    audit_service: str = "ai-engine"
    # Optional RuntimeSettings client used by dispatch() to resolve the
    # per-action kill switch (actions.<name>.enabled). None = fail open
    # (every action enabled) — old call sites and tests need no wiring.
    runtime: Any = None


async def dispatch(
    action_name: str, input_dict: dict[str, Any], ctx: ActionContext
) -> dict[str, Any]:
    """Run one action call end-to-end. Always writes an audit row.

    Traced as ``action.dispatch <name>``: the ONE span every front door shares
    (bot tool loop, MCP gateway, /v1 API), carrying the decision points —
    kill switch, the permission checked, allow/deny — next to the audit row."""
    with telemetry.tracer.start_as_current_span(
        f"action.dispatch {action_name}",
        attributes={"se.action": action_name},
    ) as span:
        telemetry.set_attrs(
            span, se__request_id=ctx.request_id or None, enduser__id=ctx.actor_email or None
        )
        return await _dispatch(action_name, input_dict, ctx, span)


async def _dispatch(
    action_name: str, input_dict: dict[str, Any], ctx: ActionContext, span: telemetry.Span
) -> dict[str, Any]:
    handler = REGISTRY.get(action_name)
    if handler is None:
        await ctx.audit.write(
            request_id=ctx.request_id,
            action=action_name,
            result="error",
            actor_email=ctx.actor_email,
            payload={"input": input_dict},
            error="unknown action",
        )
        raise UnknownAction(action_name)

    # Parse + validate input.
    try:
        parsed = handler.meta.input_model.model_validate(input_dict)
    except ValidationError as e:
        await ctx.audit.write(
            request_id=ctx.request_id,
            action=action_name,
            result="error",
            actor_email=ctx.actor_email,
            payload={"input": input_dict},
            error=f"input validation: {e.errors()[:5]}",
        )
        raise

    # Runtime kill switch (W2) — the single choke point for bot, MCP, and any
    # portal trigger. Checked BEFORE authz so a disabled action denies uniformly
    # for everyone. Fail open: ctx.runtime None or a lookup error = enabled.
    if not await action_enabled(ctx.runtime, action_name):
        span.set_attribute("se.kill_switch", "off")
        await ctx.audit.write(
            request_id=ctx.request_id,
            action=action_name,
            result="denied",
            actor_email=ctx.actor_email,
            resource=f"action:{action_name}",
            payload={"input": _redact_for_audit(input_dict)},
            error="action disabled",
        )
        raise ActionDisabled(action_name)

    # Permission check.
    resource = render_permission_template(handler.meta.permission_template, parsed)
    verb = action_verb(action_name)
    span.set_attribute("se.verb", verb)
    span.set_attribute("se.resource", resource)
    allowed = await ctx.authz.allows(ctx.actor_email, verb, resource)
    span.set_attribute("se.authz", "allow" if allowed else "deny")
    if not allowed:
        await ctx.audit.write(
            request_id=ctx.request_id,
            action=action_name,
            result="denied",
            actor_email=ctx.actor_email,
            resource=resource,
            payload={"input": _redact_for_audit(input_dict)},
            error=f"missing permission {verb} on {resource}",
        )
        raise PermissionDenied(action_name, resource)

    # Handler.
    start = time.perf_counter()
    try:
        result = await handler.fn(ctx, parsed)
    except Exception as e:
        await ctx.audit.write(
            request_id=ctx.request_id,
            action=action_name,
            result="error",
            actor_email=ctx.actor_email,
            resource=resource,
            payload={"input": _redact_for_audit(input_dict)},
            error=str(e),
        )
        raise
    duration_ms = int((time.perf_counter() - start) * 1000)
    span.set_attribute("se.action.duration_ms", duration_ms)

    out: dict[str, Any]
    if isinstance(result, BaseModel):
        out = result.model_dump()
    elif isinstance(result, dict):
        out = result
    else:
        out = {"value": result}

    # R3: the actions in SAME_TX_AUDIT_ACTIONS (insert_row / update_row /
    # delete_row / create_dashboard) write their audit row INSIDE the handler's
    # own transaction (same-tx), so the DB mutation and its audit row commit
    # atomically. Skip the terminal async "ok" breadcrumb for them here to avoid
    # double-writing. Reads / denials / errors / validation / unknown stay on the
    # async path (above and around this block) unchanged.
    if action_name not in SAME_TX_AUDIT_ACTIONS:
        await ctx.audit.write(
            request_id=ctx.request_id,
            action=action_name,
            result="ok",
            actor_email=ctx.actor_email,
            resource=resource,
            payload={
                "input": _redact_for_audit(input_dict),
                "duration_ms": duration_ms,
            },
        )
    return out


def _redact_for_audit(d: dict[str, Any]) -> dict[str, Any]:
    """Keep audit payloads small: trim oversized fields and serialize to JSON-safe."""
    redacted: dict[str, Any] = {}
    for k, v in d.items():
        if isinstance(v, str) and len(v) > 256:
            redacted[k] = v[:256] + "…"
        elif isinstance(v, (list, dict)) and len(json.dumps(v, default=str)) > 1024:
            redacted[k] = f"<truncated {type(v).__name__} len={len(v)}>"
        else:
            redacted[k] = v
    return redacted
