"""list_tables: enumerate live tables from app.table_registry."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from .registry import ActionContext, ActionMeta, register_action


class ListTablesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TableSummary(BaseModel):
    internal_name: str
    pk_column: str
    column_count: int
    sharepoint_path: str
    last_synced_at: str | None = None


class ListTablesOutput(BaseModel):
    tables: list[TableSummary]


@register_action(
    ActionMeta(
        name="list_tables",
        description=(
            "List all registered tables available for query. Returns the internal "
            "name, primary-key column, column count, source path, and last sync "
            "timestamp for each live table."
        ),
        permission_template="table:*:read",
        input_model=ListTablesInput,
        output_model=ListTablesOutput,
    )
)
async def list_tables_handler(
    ctx: ActionContext, _input: ListTablesInput
) -> ListTablesOutput:
    # Make sure the registry reflects the current DB state.
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)
    summaries = [
        TableSummary(
            internal_name=e.internal_name,
            pk_column=e.pk_column,
            column_count=len(e.columns),
            sharepoint_path=e.sharepoint_path,
            last_synced_at=e.last_synced_at.isoformat() if e.last_synced_at else None,
        )
        for e in ctx.table_registry.list_live()
    ]
    return ListTablesOutput(tables=summaries)
