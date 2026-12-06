"""insert_row: append one row to a registered table and emit a writeback event."""

from __future__ import annotations

from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict

from se_engine.audit import write_audit_event
from se_engine.secure_query import build_insert, next_surrogate_pk, validate_row
from se_engine.sync.pending import clear_pending, enqueue_writeback, mark_pending
from .registry import ActionContext, ActionMeta, register_action

log = structlog.get_logger(__name__)


class InsertRowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    table: str
    row: dict[str, Any]


class InsertRowOutput(BaseModel):
    table: str
    inserted: int = 1
    pk_value: Any


@register_action(
    ActionMeta(
        name="insert_row",
        description=(
            "Insert one row into a registered table. The row dict must contain "
            "all required columns; unknown columns are rejected. After the DB "
            "write commits, the row is also written back to the source SharePoint "
            "file asynchronously."
        ),
        permission_template="table:{table}:write",
        input_model=InsertRowInput,
        output_model=InsertRowOutput,
        side_effects=["db_write", "sharepoint_writeback"],
    )
)
async def insert_row_handler(
    ctx: ActionContext, input: InsertRowInput
) -> InsertRowOutput:
    # Refresh registry so newly-registered tables are visible.
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)

    entry = ctx.table_registry.get(input.table)

    # `row` is what we both persist and write back. For a surrogate-PK table
    # where the caller omitted the key, the server assigns the next id; the
    # assignment, the row hash, and the INSERT all happen in one transaction so
    # the advisory lock taken by next_surrogate_pk holds until commit.
    row = dict(input.row)
    async with ctx.session_factory() as db:
        if entry.is_surrogate_pk() and entry.pk_column not in row:
            row[entry.pk_column] = await next_surrogate_pk(
                db, entry, ctx.table_registry
            )
        # validate + coerce; also catches unknown columns. pk_value is read
        # from the coerced row so a generated surrogate id is reflected.
        coerced = validate_row(entry, row, mode="insert")
        pk_value = coerced.get(entry.pk_column)
        stmt = build_insert(entry, ctx.table_registry, row)
        await db.execute(stmt)
        # R3: audit row in the SAME transaction as the INSERT — committed together
        # below so the mutation can never persist without its audit row.
        await write_audit_event(
            db,
            request_id=ctx.request_id,
            service=ctx.audit_service,
            action="insert_row",
            result="ok",
            actor_email=ctx.actor_email,
            resource=f"table:{input.table}:write",
            payload={"table": input.table, "op": "insert", "pk_value": pk_value},
        )
        [wb_mark] = await mark_pending(ctx.redis, input.table, [pk_value])
        try:
            await db.commit()
        except BaseException:
            await clear_pending(ctx.redis, input.table, [pk_value], [wb_mark])
            raise

    # Emit writeback event AFTER commit succeeds. We enqueue `row` (with any
    # server-assigned PK), NOT the raw LLM input — otherwise a surrogate id
    # would never reach the SharePoint cell.
    await enqueue_writeback(
        ctx.redis, request_id=ctx.request_id, actor_email=ctx.actor_email,
        table=input.table, op="insert", row=row, pk=pk_value, maxlen=ctx.writeback_maxlen, mark=wb_mark,
    )
    # P8-7 R2.3: chat writes NEVER re-surface in the sheet-ingest diff (their
    # _row_hash is already current), so the RAGaaS reference event MUST be
    # emitted here, post-commit. No-op unless the table carries a flags row.
    from se_engine.ragaas.enqueue import enqueue_row_event
    await enqueue_row_event(
        ctx.redis, ctx.session_factory,
        table=input.table, pk=pk_value, op="upsert", request_id=ctx.request_id,
    )
    log.info(
        "insert_row_committed",
        table=input.table,
        pk_value=pk_value,
        request_id=ctx.request_id,
    )

    return InsertRowOutput(table=input.table, pk_value=pk_value)
