"""aggregate: grouped metrics over a registered table.

Thin handler mirroring ``query_table`` — it validates the LLM-supplied JSON into
``secure_query.AggregateInput``, builds the statement with
``secure_query.build_aggregate`` (closed-set identifiers, bound params, numeric-only
sum/avg, MAX_GROUP_BY/MAX_FILTERS/MAX_LIMIT caps), and runs it on the read path.
The LLM never emits SQL.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from se_engine.secure_query import AggregateInput
from se_engine.secure_query.builders import build_aggregate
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


class Metric(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str  # "*" is allowed only with agg="count"
    agg: Literal["count", "sum", "avg", "min", "max"]
    alias: str | None = None


class AggregateActionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str
    group_by: list[str] = []
    metrics: list[Metric]
    filters: list[Filter] = []
    having: list[Filter] = []
    sort: list[SortSpec] = []
    limit: int = 1000


class AggregateActionOutput(BaseModel):
    table: str
    row_count: int
    rows: list[dict[str, Any]]


@register_action(
    ActionMeta(
        name="aggregate",
        description=(
            "Compute grouped aggregate metrics over a registered table: counts, "
            "sums, averages, mins, maxes — optionally grouped by one or more "
            "columns, with filters, HAVING conditions, sort, and a row limit. Use "
            "this for questions like 'how many projects per status' or 'total "
            "budget by team'. Aggregates: count, sum, avg, min, max (sum/avg are "
            "numeric-only). For a plain row count use metric {agg:'count', "
            "column:'*'}. Default limit 1000; cap 10000."
        ),
        permission_template="table:{table}:read",
        input_model=AggregateActionInput,
        output_model=AggregateActionOutput,
    )
)
async def aggregate_handler(
    ctx: ActionContext, input: AggregateActionInput
) -> AggregateActionOutput:
    # Refresh registry so newly-registered tables/columns are visible.
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)

    # Convert action-local Pydantic types to secure_query's input model.
    sq_input = AggregateInput(
        table=input.table,
        group_by=input.group_by,
        metrics=[m.model_dump() for m in input.metrics],  # type: ignore[arg-type]
        filters=[f.model_dump() for f in input.filters],  # type: ignore[arg-type]
        having=[h.model_dump() for h in input.having],  # type: ignore[arg-type]
        sort=[s.model_dump() for s in input.sort],  # type: ignore[arg-type]
        limit=input.limit,
    )
    stmt = build_aggregate(sq_input, ctx.table_registry)

    async with ctx.session_factory() as db:
        rows = await run_query(db, stmt)

    return AggregateActionOutput(
        table=input.table,
        row_count=len(rows),
        rows=rows,
    )
