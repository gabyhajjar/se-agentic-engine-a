"""Pin the /v1 surface: exactly the 15 registered actions, explicit allow-list.

Real code: se_engine.extapi.surface + the action REGISTRY (import side
effects). Nothing faked.
"""

from __future__ import annotations

from se_engine.actions import REGISTRY, action_verb
from se_engine.extapi.surface import (
    SIDE_EFFECT_ACTIONS,
    V1_ACTIONS,
    required_scope,
    unexposed_actions,
    unregistered_actions,
)

EXPECTED = [
    "list_tables",
    "describe_table",
    "query_table",
    "aggregate",
    "list_dashboards",
    "get_dashboard",
    "search_knowledge",
    "daily_brief",
    "insert_row",
    "update_row",
    "delete_row",
    "approve_invite_drafts",
    "escalate_tac_case",
    "create_case_space",
    "create_dashboard",
]


def test_surface_is_exactly_the_fifteen_registered_actions() -> None:
    # The explicit list is pinned — widening the public surface is a deliberate,
    # test-acknowledged change, never an import side effect.
    assert V1_ACTIONS == EXPECTED
    assert set(V1_ACTIONS) == set(REGISTRY)
    assert unregistered_actions() == []
    assert unexposed_actions() == []


def test_required_scope_follows_the_verb() -> None:
    for name in V1_ACTIONS:
        scope = required_scope(
            name,
            read_scope="api:read",
            write_scope="api:write",
            side_effect_scope="api:side-effects",
        )
        if name in SIDE_EFFECT_ACTIONS:
            assert scope == "api:side-effects", name
        elif action_verb(name) in {"write", "delete", "create"}:
            assert scope == "api:write", name
        else:
            assert scope == "api:read", name


def test_side_effect_actions_are_the_two_webex_ones() -> None:
    # Pin the set: only the actions that create real Webex rooms / send real
    # Webex messages. approve_invite_drafts is a plain governed write, not here.
    assert SIDE_EFFECT_ACTIONS == frozenset(
        {"escalate_tac_case", "create_case_space"}
    )
    assert SIDE_EFFECT_ACTIONS <= set(V1_ACTIONS)


def test_mcp_surface_unchanged_by_v1() -> None:
    # /v1 must not have widened the read-only MCP tool list.
    from se_engine.mcp.tools import MCP_TOOLS

    assert MCP_TOOLS == [
        "list_tables",
        "describe_table",
        "query_table",
        "aggregate",
        "get_dashboard",
    ]
