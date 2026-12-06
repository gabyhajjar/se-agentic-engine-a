"""delete_row: remove one row by PK and emit a writeback event."""

from __future__ import annotations

from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict

from se_engine.audit import write_audit_event
from se_engine.secure_query import build_delete
from se_engine.sync.pending import clear_pending, enqueue_writeback, mark_pending
from .registry import ActionContext, ActionMeta, register_action

log = structlog.get_logger(__name__)


class DeleteRowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str
    pk_value: Any


class DeleteRowOutput(BaseModel):
    table: str
    pk_value: Any
    deleted: int


@register_action(
    ActionMeta(
        name="delete_row",
        description=(
            "Delete one row from a registered table by its primary-key value. "
            "After the DB delete commits, the row is also removed from the "
            "source SharePoint file asynchronously."
        ),
        permission_template="table:{table}:delete",
        input_model=DeleteRowInput,
        output_model=DeleteRowOutput,
        side_effects=["db_write", "sharepoint_writeback"],
    )
)
async def delete_row_handler(
    ctx: ActionContext, input: DeleteRowInput
) -> DeleteRowOutput:
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)

    entry = ctx.table_registry.get(input.table)
    stmt = build_delete(entry, ctx.table_registry, input.pk_value)

    async with ctx.session_factory() as db:
        result = await db.execute(stmt)
        rowcount = result.rowcount or 0
        if rowcount == 0:
            # No matching row: raise BEFORE commit so dispatch() records this on
            # the async error path — no same-tx row for a delete that hit nothing.
            raise ValueError(
                f"no row with {entry.pk_column}={input.pk_value!r} in {input.table}"
            )
        # R3: audit row in the SAME transaction as the DELETE.
        await write_audit_event(
            db,
            request_id=ctx.request_id,
            service=ctx.audit_service,
            action="delete_row",
            result="ok",
            actor_email=ctx.actor_email,
            resource=f"table:{input.table}:delete",
            payload={"table": input.table, "op": "delete", "pk_value": input.pk_value},
        )
        [wb_mark] = await mark_pending(ctx.redis, input.table, [input.pk_value])
        try:
            await db.commit()
        except BaseException:
            await clear_pending(ctx.redis, input.table, [input.pk_value], [wb_mark])
            raise

    await enqueue_writeback(
        ctx.redis, request_id=ctx.request_id, actor_email=ctx.actor_email,
        table=input.table, op="delete", row={entry.pk_column: input.pk_value},
        pk=input.pk_value, maxlen=ctx.writeback_maxlen, mark=wb_mark,
    )
    # P8-7 R2.3: post-commit RAGaaS reference event — deletes always propagate.
    from se_engine.ragaas.enqueue import enqueue_row_event
    await enqueue_row_event(
        ctx.redis, ctx.session_factory,
        table=input.table, pk=input.pk_value, op="delete",
        request_id=ctx.request_id,
    )
    log.info(
        "delete_row_committed",
        table=input.table,
        pk_value=input.pk_value,
        request_id=ctx.request_id,
    )

    return DeleteRowOutput(table=input.table, pk_value=input.pk_value, deleted=rowcount)
