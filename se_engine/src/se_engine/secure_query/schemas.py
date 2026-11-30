"""Input schemas — exact LLM-facing contract."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ALLOWED_OPS = frozenset(
    {"eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "like", "is_null", "is_not_null"}
)
ALLOWED_AGGS = frozenset({"count", "sum", "avg", "min", "max"})
ALLOWED_SORT_DIRS = frozenset({"asc", "desc"})
ALLOWED_SQL_TYPES = frozenset(
    {"TEXT", "BIGINT", "NUMERIC", "BOOLEAN", "DATE", "TIMESTAMPTZ"}
)

MAX_LIMIT = 10_000
MAX_GROUP_BY = 5
MAX_FILTERS = 20
MAX_IN_VALUES = 1000


class Filter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    op: Literal[
        "eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "like",
        "is_null", "is_not_null",
    ]
    value: Any = None


class SortSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    dir: Literal["asc", "desc"] = "asc"


class QueryTableInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str
    filters: list[Filter] = Field(default_factory=list)
    select: list[str] = Field(default_factory=list)
    sort: list[SortSpec] = Field(default_factory=list)
    limit: int = 100
    # Additive (P4): emit SELECT DISTINCT. Backward-compatible — default False
    # preserves existing behavior. Used by dashboard dropdown option lists
    # ("SELECT DISTINCT column") so options are validated the same closed-set way.
    distinct: bool = False


class Metric(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    agg: Literal["count", "sum", "avg", "min", "max"]
    alias: str | None = None


class AggregateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str
    group_by: list[str] = Field(default_factory=list)
    metrics: list[Metric]
    filters: list[Filter] = Field(default_factory=list)
    having: list[Filter] = Field(default_factory=list)
    sort: list[SortSpec] = Field(default_factory=list)
    limit: int = 1000
