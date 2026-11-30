"""describe_table: registry row + up to 5 sample rows."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from se_engine.secure_query import QueryTableInput, build_select
from se_engine.secure_query.builders import run as run_query
from .registry import ActionContext, ActionMeta, register_action


class DescribeTableInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str


class ColumnInfo(BaseModel):
    name: str
    sql_type: str
    nullable: bool
    source_header: str | None = None


class DescribeTableOutput(BaseModel):
    internal_name: str
    pk_column: str
    columns: list[ColumnInfo]
    sharepoint_path: str
    last_synced_at: str | None = None
    sample_rows: list[dict[str, Any]]


@register_action(
    ActionMeta(
        name="describe_table",
        description=(
            "Describe a registered table: list its columns with types, the "
            "primary-key column, source SharePoint path, and up to 5 sample rows."
        ),
        permission_template="table:{table}:read",
        input_model=DescribeTableInput,
        output_model=DescribeTableOutput,
    )
)
async def describe_table_handler(
    ctx: ActionContext, input: DescribeTableInput
) -> DescribeTableOutput:
    # Make sure the registry is fresh (the table may have just been added).
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)

    entry = ctx.table_registry.get(input.table)

    # Sample rows via secure_query. limit=5; no filters.
    stmt = build_select(
        QueryTableInput(table=input.table, limit=5),
        ctx.table_registry,
    )
    async with ctx.session_factory() as db:
        rows = await run_query(db, stmt)

    return DescribeTableOutput(
        internal_name=entry.internal_name,
        pk_column=entry.pk_column,
        columns=[
            ColumnInfo(
                name=c.name,
                sql_type=c.sql_type,
                nullable=c.nullable,
                source_header=c.source_header,
            )
            for c in entry.columns
        ],
        sharepoint_path=entry.sharepoint_path,
        last_synced_at=entry.last_synced_at.isoformat() if entry.last_synced_at else None,
        sample_rows=rows,
    )
