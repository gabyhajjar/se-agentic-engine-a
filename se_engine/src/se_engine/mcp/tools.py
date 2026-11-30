"""The MCP tool surface: a read-only 1:1 projection of registered read actions.

Every tool maps to exactly one ``se_engine.actions`` action and advertises that
action's **own** Pydantic ``input_model`` schema (``model_json_schema()``), so the
MCP schema can never drift from the schema the internal agent tool-calls with —
they are literally the same object (06-mcp-gateway.md § "cannot drift", and the
same derivation the ``worker`` orchestrator uses in ``_build_tools``).

READ-ONLY, on purpose: no ``insert_row`` / ``update_row`` / ``delete_row`` /
``create_dashboard``. Mutations are a separate ``app_rw`` write profile, deferred
(06-mcp-gateway.md § Mutations).
"""

from __future__ import annotations

from typing import Any

from se_engine.actions import REGISTRY, action_enabled, action_verb

# The read-only v1 surface (06-mcp-gateway.md § Tool surface). Deliberately EXCLUDES
# every mutating action AND list_dashboards (not part of the external MCP surface).
MCP_TOOLS: list[str] = [
    "list_tables",
    "describe_table",
    "query_table",
    "aggregate",
    "get_dashboard",
]

# Verbs that must NEVER appear on the MCP surface (read-only guard).
WRITE_VERBS: frozenset[str] = frozenset({"write", "delete", "create"})


def assert_read_only(names: list[str] | None = None) -> None:
    """Fail loudly if any advertised tool is a mutating action. Called at server
    startup and asserted in tests — a write tool can never slip onto the surface."""
    offending = [n for n in (names or MCP_TOOLS) if action_verb(n) in WRITE_VERBS]
    if offending:
        raise RuntimeError(f"write tools forbidden on MCP surface: {offending}")


def _has_limit(action_name: str) -> bool:
    handler = REGISTRY.get(action_name)
    return handler is not None and "limit" in handler.meta.input_model.model_fields


def build_tool_specs(row_cap: int) -> list[dict[str, Any]]:
    """MCP ``tools/list`` payload: one entry per read tool, each carrying the
    action's own JSON-schema (derived, never hand-written)."""
    specs: list[dict[str, Any]] = []
    for name in MCP_TOOLS:
        handler = REGISTRY.get(name)
        if handler is None:
            continue  # defensive: action not registered (e.g. aggregate pre-P3)
        description = handler.meta.description
        if _has_limit(name):
            description = (
                f"{description} MCP row cap: at most {row_cap} rows per call; a "
                "larger `limit` is clamped, so page for more."
            )
        specs.append(
            {
                "name": name,
                "description": description,
                "inputSchema": handler.meta.input_model.model_json_schema(),
            }
        )
    return specs


async def filter_enabled_specs(
    specs: list[dict[str, Any]], runtime: Any
) -> list[dict[str, Any]]:
    """Drop tool specs whose ``actions.<name>.enabled`` runtime kill switch is
    off, so a disabled action disappears from ``tools/list`` exactly as it does
    from the orchestrator's ``_build_tools``. FAIL OPEN: ``runtime`` is None
    (old stacks, tests without settings wiring) or a lookup error means every
    tool stays advertised. ``tools/call`` is enforced separately in
    ``dispatch()`` regardless — this is discovery hygiene, not the boundary."""
    if runtime is None:
        return list(specs)
    return [s for s in specs if await action_enabled(runtime, s["name"])]


def clamp_arguments(
    action_name: str, arguments: dict[str, Any], row_cap: int
) -> dict[str, Any]:
    """Enforce the per-call row cap: for any tool whose input has a ``limit``
    field, force ``limit`` to ``min(requested_or_default, row_cap)`` (always
    ``<= row_cap < MAX_LIMIT``). Tools without a ``limit`` field pass through
    unchanged. Returns a NEW dict; the input is not mutated."""
    if not _has_limit(action_name):
        return dict(arguments)
    requested: Any = arguments.get("limit", row_cap)
    try:
        requested_int = int(requested)
    except (TypeError, ValueError):
        requested_int = row_cap
    clamped = min(requested_int, row_cap)
    if clamped < 1:
        clamped = 1
    return {**arguments, "limit": clamped}


__all__ = [
    "MCP_TOOLS",
    "WRITE_VERBS",
    "assert_read_only",
    "build_tool_specs",
    "clamp_arguments",
    "filter_enabled_specs",
]
