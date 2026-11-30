"""query_table: filtered/sorted/projected read against a registered table."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from se_engine.secure_query import QueryTableInput
from se_engine.secure_query.builders import build_select
from se_engine.secure_query.builders import run as run_query
from .registry import ActionContext, ActionMeta, register_action


class Filter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    op: Literal["eq", "ne", "lt", "lte", "gt", "gte", "in", "like", "is_null", "is_not_null"]
    value: Any = None


class SortSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str
    dir: Literal["asc", "desc"] = "asc"


class QueryTableActionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str
    filters: list[Filter] = []
    select: list[str] = []
    sort: list[SortSpec] = []
    limit: int = 100


class QueryTableActionOutput(BaseModel):
    table: str
    row_count: int
    rows: list[dict[str, Any]]


@register_action(
    ActionMeta(
        name="query_table",
        description=(
            "Read rows from a registered table with optional filters, "
            "projection, sort, and limit. Use this to look up a row by any "
            "column value (e.g. find a row by Project name to discover its "
            "primary-key value before updating or deleting it). Default limit "
            "is 100; cap is 10000. Filter ops: eq, ne, lt, lte, gt, gte, in, "
            "like, is_null, is_not_null."
        ),
        permission_template="table:{table}:read",
        input_model=QueryTableActionInput,
        output_model=QueryTableActionOutput,
    )
)
async def query_table_handler(
    ctx: ActionContext, input: QueryTableActionInput
) -> QueryTableActionOutput:
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)

    # Convert our action-local Pydantic types to secure_query's input model.
    sq_input = QueryTableInput(
        table=input.table,
        filters=[f.model_dump() for f in input.filters],  # type: ignore[arg-type]
        select=input.select,
        sort=[s.model_dump() for s in input.sort],  # type: ignore[arg-type]
        limit=input.limit,
    )
    stmt = build_select(sq_input, ctx.table_registry)

    async with ctx.session_factory() as db:
        rows = await run_query(db, stmt)

    return QueryTableActionOutput(
        table=input.table,
        row_count=len(rows),
        rows=rows,
    )
