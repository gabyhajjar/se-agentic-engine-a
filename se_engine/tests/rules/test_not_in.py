"""secure_query op addition: "not_in" (mirrors "in" — list 1..MAX_IN_VALUES,
values coerced to the column type, rendered as NOT IN with bound params).

Lives beside the rules tests because the rules engine is its first consumer
(portal-authored rule filters like ``status not_in [resolved, closed]``).
"""

from __future__ import annotations

import pytest

from se_engine.secure_query import Filter, InputError, QueryTableInput, build_select
from se_engine.secure_query.builders import build_filter
from se_engine.secure_query.schemas import ALLOWED_OPS, MAX_IN_VALUES

from .conftest import StaticRegistry, make_entry


@pytest.fixture
def registry() -> StaticRegistry:
    return StaticRegistry(
        [make_entry("cases", {"status": "TEXT", "sev": "BIGINT"}, pk="status")]
    )


def test_not_in_is_an_allowed_op_and_filter_validates() -> None:
    assert "not_in" in ALLOWED_OPS
    f = Filter(column="status", op="not_in", value=["resolved", "closed"])
    assert f.op == "not_in"


def test_build_filter_not_in_compiles_to_not_in(registry: StaticRegistry) -> None:
    entry = registry.get("cases")
    expr = build_filter(
        entry, registry, Filter(column="status", op="not_in", value=["a", "b"])
    )
    assert "NOT IN" in str(expr)


def test_not_in_values_are_coerced_to_column_type(registry: StaticRegistry) -> None:
    entry = registry.get("cases")
    expr = build_filter(
        entry, registry, Filter(column="sev", op="not_in", value=["1", 2])
    )
    compiled = str(expr.compile(compile_kwargs={"literal_binds": True}))
    assert "NOT IN (1, 2)" in compiled


@pytest.mark.parametrize("value", ["resolved", [], list(range(MAX_IN_VALUES + 1))])
def test_not_in_list_bounds_mirror_in(registry: StaticRegistry, value) -> None:
    entry = registry.get("cases")
    with pytest.raises(InputError):
        build_filter(entry, registry, Filter(column="sev", op="not_in", value=value))


def test_build_select_accepts_not_in_filter(registry: StaticRegistry) -> None:
    stmt = build_select(
        QueryTableInput(
            table="cases",
            select=["status"],
            filters=[Filter(column="status", op="not_in", value=["x"])],
        ),
        registry,
    )
    sql = str(stmt)
    assert "NOT IN" in sql
    assert "data.cases" in sql


def test_in_op_still_compiles_to_in(registry: StaticRegistry) -> None:
    entry = registry.get("cases")
    expr = build_filter(
        entry, registry, Filter(column="status", op="in", value=["a"])
    )
    assert "NOT IN" not in str(expr)
    assert "IN" in str(expr)


def test_eq_filter_on_boolean_column_builds():
    """Regression: the comparison dict must dispatch lazily — an eq filter on
    a BOOLEAN column used to evaluate `col < True` while building the dict and
    raise sqlalchemy ArgumentError (hit live by community_session_gap's
    `active eq true` source filter)."""
    from se_engine.secure_query import Filter, QueryTableInput, build_select
    from tests.rules.conftest import StaticRegistry, make_entry

    registry = StaticRegistry(
        [make_entry("communities",
                    {"community_id": "TEXT", "active": "BOOLEAN"},
                    pk="community_id")]
    )
    stmt = build_select(
        QueryTableInput(
            table="communities",
            select=["community_id"],
            filters=[Filter(column="active", op="eq", value=True)],
        ),
        registry,
    )
    assert "active" in str(stmt)
