"""update_row: change fields on one row identified by PK, emit a writeback event."""

from __future__ import annotations

from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict

from se_engine.audit import write_audit_event
from se_engine.secure_query import build_update
from se_engine.sync.pending import clear_pending, enqueue_writeback, mark_pending
from .registry import ActionContext, ActionMeta, register_action

log = structlog.get_logger(__name__)


class UpdateRowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str
    pk_value: Any
    changes: dict[str, Any]


class UpdateRowOutput(BaseModel):
    table: str
    pk_value: Any
    updated: int


@register_action(
    ActionMeta(
        name="update_row",
        description=(
            "Update one row in a registered table, identified by its primary "
            "key value. `changes` is a partial dict — only the fields to change. "
            "Cannot change the primary-key column. After the DB write commits, "
            "the change is also propagated to SharePoint asynchronously."
        ),
        permission_template="table:{table}:write",
        input_model=UpdateRowInput,
        output_model=UpdateRowOutput,
        side_effects=["db_write", "sharepoint_writeback"],
    )
)
async def update_row_handler(
    ctx: ActionContext, input: UpdateRowInput
) -> UpdateRowOutput:
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)

    entry = ctx.table_registry.get(input.table)
    stmt = build_update(entry, ctx.table_registry, input.pk_value, input.changes)

    async with ctx.session_factory() as db:
        result = await db.execute(stmt)
        rowcount = result.rowcount or 0
        if rowcount == 0:
            # No matching row: raise BEFORE commit (rolls back the no-op) so
            # dispatch() records this on the async error path — no same-tx row.
            raise ValueError(
                f"no row with {entry.pk_column}={input.pk_value!r} in {input.table}"
            )
        # R3: audit row in the SAME transaction as the UPDATE.
        await write_audit_event(
            db,
            request_id=ctx.request_id,
            service=ctx.audit_service,
            action="update_row",
            result="ok",
            actor_email=ctx.actor_email,
            resource=f"table:{input.table}:write",
            payload={
                "table": input.table,
                "op": "update",
                "pk_value": input.pk_value,
                "changed": list(input.changes),
            },
        )
        [wb_mark] = await mark_pending(ctx.redis, input.table, [input.pk_value])
        try:
            await db.commit()
        except BaseException:
            await clear_pending(ctx.redis, input.table, [input.pk_value], [wb_mark])
            raise

    # Writeback payload carries pk_value + changes (NOT a full row).
    writeback_row = {entry.pk_column: input.pk_value, **input.changes}
    await enqueue_writeback(
        ctx.redis, request_id=ctx.request_id, actor_email=ctx.actor_email,
        table=input.table, op="update", row=writeback_row, pk=input.pk_value,
        maxlen=ctx.writeback_maxlen, mark=wb_mark,
    )
    # P8-7 R2.3: post-commit RAGaaS reference event (see insert_row).
    from se_engine.ragaas.enqueue import enqueue_row_event
    await enqueue_row_event(
        ctx.redis, ctx.session_factory,
        table=input.table, pk=input.pk_value, op="upsert",
        request_id=ctx.request_id,
    )
    log.info(
        "update_row_committed",
        table=input.table,
        pk_value=input.pk_value,
        changed=list(input.changes),
        request_id=ctx.request_id,
    )

    return UpdateRowOutput(table=input.table, pk_value=input.pk_value, updated=rowcount)
