"""The tool surface: read-only, schemas derived from action input_models, row cap."""

from __future__ import annotations

from se_engine.actions import REGISTRY, action_verb
from se_engine.mcp.tools import (
    MCP_TOOLS,
    WRITE_VERBS,
    assert_read_only,
    build_tool_specs,
    clamp_arguments,
)
from se_engine.secure_query.schemas import MAX_LIMIT

_WRITE_ACTIONS = {"insert_row", "update_row", "delete_row", "create_dashboard"}


def test_surface_is_exactly_the_five_read_tools() -> None:
    assert MCP_TOOLS == [
        "list_tables",
        "describe_table",
        "query_table",
        "aggregate",
        "get_dashboard",
    ]


def test_no_write_tool_on_surface() -> None:
    assert set(MCP_TOOLS).isdisjoint(_WRITE_ACTIONS)
    for name in MCP_TOOLS:
        assert action_verb(name) == "read"
        assert action_verb(name) not in WRITE_VERBS
    # the guard is a no-op for a clean surface, and raises if a write tool sneaks in
    assert_read_only()


def test_assert_read_only_rejects_a_write_tool() -> None:
    import pytest

    with pytest.raises(RuntimeError):
        assert_read_only([*MCP_TOOLS, "insert_row"])


def test_tool_specs_derive_from_action_input_model() -> None:
    specs = {s["name"]: s for s in build_tool_specs(row_cap=100)}
    assert set(specs) == set(MCP_TOOLS)
    for name, spec in specs.items():
        # The advertised schema IS the action's own schema — cannot drift.
        assert spec["inputSchema"] == REGISTRY[name].meta.input_model.model_json_schema()
        assert spec["inputSchema"]["type"] == "object"
        assert spec["description"]


def test_tool_specs_advertise_row_cap_where_applicable() -> None:
    specs = {s["name"]: s for s in build_tool_specs(row_cap=100)}
    # query_table + aggregate have a `limit` → the cap is mentioned in the blurb
    assert "100" in specs["query_table"]["description"]
    assert "100" in specs["aggregate"]["description"]


def test_clamp_over_cap_limit() -> None:
    out = clamp_arguments("query_table", {"table": "projects", "limit": 99999}, 100)
    assert out["limit"] == 100
    assert out["limit"] < MAX_LIMIT


def test_clamp_injects_cap_when_limit_absent() -> None:
    # aggregate's own default is 1000 (> cap); the MCP cap must still bind.
    out = clamp_arguments(
        "aggregate",
        {"table": "projects", "metrics": [{"column": "*", "agg": "count"}]},
        100,
    )
    assert out["limit"] == 100


def test_clamp_preserves_under_cap_limit() -> None:
    out = clamp_arguments("query_table", {"table": "projects", "limit": 25}, 100)
    assert out["limit"] == 25


def test_clamp_passthrough_for_tools_without_limit() -> None:
    assert clamp_arguments("list_tables", {}, 100) == {}
    assert clamp_arguments("describe_table", {"table": "p"}, 100) == {"table": "p"}
    assert clamp_arguments("get_dashboard", {"id": "abc"}, 100) == {"id": "abc"}


def test_clamp_does_not_mutate_input() -> None:
    original = {"table": "projects", "limit": 99999}
    clamp_arguments("query_table", original, 100)
    assert original["limit"] == 99999
