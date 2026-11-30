"""The /v1 action surface: an EXPLICIT allow-list over the shared registry.

Unlike the MCP gateway's read-only five, /v1 exposes the FULL registered action
set — but still through an explicit list, never ``REGISTRY.keys()`` blindly: a
future ``register_action`` import side effect must not silently widen a public
surface (the list is pinned by tests; extending it is a deliberate one-line,
test-acknowledged change).

``search_knowledge`` IS on this surface, deliberately reversing the MCP-side
exclusion (06-mcp-gateway.md R3.6): that decision hinged on MCP callers having
"no actor to intersect" with the collections' ``accesslevel`` — /v1 keys DO
resolve to an ``app.users`` principal with roles, so the intersection is
well-defined (see 09-external-api.md § search_knowledge).
"""

from __future__ import annotations

from se_engine.actions import REGISTRY, action_verb

# Every registered action, grouped by verb for readability. Order is the
# GET /v1/actions listing order.
V1_ACTIONS: list[str] = [
    # read
    "list_tables",
    "describe_table",
    "query_table",
    "aggregate",
    "list_dashboards",
    "get_dashboard",
    "search_knowledge",
    "daily_brief",
    # write / delete / create (default-deny: an explicit role grant is needed)
    "insert_row",
    "update_row",
    "delete_row",
    "approve_invite_drafts",
    "escalate_tac_case",
    "create_case_space",
    "create_dashboard",
]

WRITE_VERBS: frozenset[str] = frozenset({"write", "delete", "create"})

# Actions that reach OUTSIDE the platform's own data store — they create real
# Webex rooms and deliver real Webex messages (via the adapter + queue:outgoing).
# On the public surface these carry a HIGHER bar than an ordinary governed
# write: even a key with api:write AND the table role cannot trigger them
# unless it ALSO carries the distinct side-effect scope (off by default). This
# keeps "a data API key" from silently spamming Webex; an admin opts a key in
# deliberately. (approve_invite_drafts is a plain governed DB write with
# writeback, NOT an external Webex post, so it stays under ordinary write RBAC.)
SIDE_EFFECT_ACTIONS: frozenset[str] = frozenset(
    {"escalate_tac_case", "create_case_space"}
)


def unregistered_actions() -> list[str]:
    """Surface entries with no registered handler (a wiring error)."""
    return [n for n in V1_ACTIONS if n not in REGISTRY]


def unexposed_actions() -> list[str]:
    """Registered actions NOT on the /v1 surface (logged at startup so a new
    action's absence from the public API is a visible, deliberate state)."""
    return sorted(set(REGISTRY) - set(V1_ACTIONS))


def required_scope(
    action_name: str,
    *,
    read_scope: str,
    write_scope: str,
    side_effect_scope: str,
) -> str:
    """The coarse surface scope this action demands. Side-effect actions (real
    Webex rooms/messages) require the distinct side-effect scope; other writes
    require the write scope; reads require the read scope. The resolved user's
    authz globs are still checked on top of the scope (default deny)."""
    if action_name in SIDE_EFFECT_ACTIONS:
        return side_effect_scope
    return write_scope if action_verb(action_name) in WRITE_VERBS else read_scope


__all__ = [
    "SIDE_EFFECT_ACTIONS",
    "V1_ACTIONS",
    "WRITE_VERBS",
    "required_scope",
    "unexposed_actions",
    "unregistered_actions",
]
