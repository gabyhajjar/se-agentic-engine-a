"""escalate_tac_case: escalate a TAC case to TAC management.

Record side: sets escalated=true + escalation_path on the case (same-tx audit,
SharePoint writeback) — exactly the update_row machinery, specialised.
Notify side: briefs the TAC-manager Webex account (a real account configured in
``notifications.tac_manager_webex_email``) via ``queue:outgoing`` — the adapter
delivers it like any other outbound message. The FICTIONAL manager identity
recorded on the case comes from ``notifications.tac_manager_record_email``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict

from se_engine.audit import write_audit_event
from se_engine.secure_query import QueryTableInput, build_update
from se_engine.secure_query.builders import build_select
from se_engine.secure_query.builders import run as run_query
from se_engine.sync.pending import clear_pending, enqueue_writeback, mark_pending
from ._shared import (
    SEVERITY_DISPLAY,
    STATUS_DISPLAY,
    hours_ago as _hours_ago,
    setting_or_default as _setting,
)
from .registry import ActionContext, ActionMeta, register_action

log = structlog.get_logger(__name__)

_TABLE = "tac_cases"


class EscalateTacCaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str
    note: str | None = None


class EscalateTacCaseOutput(BaseModel):
    case_id: str
    escalated: bool
    severity_display: str
    escalation_path: str
    notified_email: str | None
    briefing_sent: bool


@register_action(
    ActionMeta(
        name="escalate_tac_case",
        description=(
            "Escalate a TAC case to TAC management: marks the case escalated "
            "(recorded on the case and written back to the tracker) and sends "
            "the TAC manager a briefing with the case summary, current status, "
            "and a request for an action plan. Use when the user asks to "
            "escalate a TAC/SR case to TAC management. Input: the case/SR "
            "number, plus an optional note to include in the briefing."
        ),
        permission_template=f"table:{_TABLE}:write",
        input_model=EscalateTacCaseInput,
        output_model=EscalateTacCaseOutput,
        side_effects=["db_write", "sharepoint_writeback", "webex_message"],
    )
)
async def escalate_tac_case_handler(
    ctx: ActionContext, input: EscalateTacCaseInput
) -> EscalateTacCaseOutput:
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)
    entry = ctx.table_registry.get(_TABLE)

    # Load the case (governed read).
    stmt = build_select(
        QueryTableInput(
            table=_TABLE,
            filters=[{"column": "case_id", "op": "eq", "value": input.case_id}],
            limit=1,
        ),
        ctx.table_registry,
    )
    async with ctx.session_factory() as db:
        rows = await run_query(db, stmt)
    if not rows:
        raise ValueError(f"no TAC case with case_id={input.case_id!r}")
    case = rows[0]

    record_email = str(
        await _setting(
            ctx.runtime,
            "notifications.tac_manager_record_email",
            "tacmanagerseengine@cisco.com",
        )
    )
    notify_email = str(
        await _setting(ctx.runtime, "notifications.tac_manager_webex_email", "")
    )

    now = datetime.now(timezone.utc)
    escalation_path = f"TAC management ({record_email})"
    changes: dict[str, Any] = {
        "escalated": True,
        "escalation_path": escalation_path,
        "last_update_date": now.date().isoformat(),
    }
    update_stmt = build_update(entry, ctx.table_registry, input.case_id, changes)

    async with ctx.session_factory() as db:
        result = await db.execute(update_stmt)
        if (result.rowcount or 0) == 0:
            raise ValueError(f"no TAC case with case_id={input.case_id!r}")
        # R3: audit row in the SAME transaction as the UPDATE; the Webex side
        # effect is recorded in this payload (delivery is async via the queue).
        await write_audit_event(
            db,
            request_id=ctx.request_id,
            service=ctx.audit_service,
            action="escalate_tac_case",
            result="ok",
            actor_email=ctx.actor_email,
            resource=f"table:{_TABLE}:write",
            payload={
                "case_id": input.case_id,
                "escalation_path": escalation_path,
                "notify_email": notify_email or None,
                "note": (input.note or "")[:256] or None,
            },
        )
        [wb_mark] = await mark_pending(ctx.redis, _TABLE, [input.case_id])
        try:
            await db.commit()
        except BaseException:
            await clear_pending(ctx.redis, _TABLE, [input.case_id], [wb_mark])
            raise

    # SharePoint writeback (same shape as update_row).
    await enqueue_writeback(
        ctx.redis, request_id=ctx.request_id, actor_email=ctx.actor_email,
        table=_TABLE, op="update", row={entry.pk_column: input.case_id, **changes},
        pk=input.case_id, maxlen=ctx.writeback_maxlen, mark=wb_mark, ts=now.isoformat(),
    )
    from se_engine.ragaas.enqueue import enqueue_row_event
    await enqueue_row_event(
        ctx.redis, ctx.session_factory,
        table=_TABLE, pk=input.case_id, op="upsert",
        request_id=ctx.request_id,
    )

    # Brief the TAC manager (real Webex account) via the outbound queue.
    briefing_sent = False
    sev = SEVERITY_DISPLAY.get(case.get("severity") or "", case.get("severity") or "")
    status = STATUS_DISPLAY.get(case.get("status") or "", case.get("status") or "")
    if notify_email:
        sev_hours = _hours_ago(case.get("severity_since"), now)
        status_hours = _hours_ago(case.get("status_since"), now)
        lines = [
            f"🚨 **TAC escalation — SR {input.case_id}** ({case.get('account_name', '')})",
            f"**{case.get('title', '')}**",
            f"- Severity: **{sev}**"
            + (f" (raised {sev_hours}h ago)" if sev_hours is not None else ""),
            f"- Status: **{status}**"
            + (f" (for the last {status_hours}h)" if status_hours is not None else ""),
            f"- Next action on record: {case.get('next_action') or '—'}",
            f"- Escalated by: {ctx.actor_email}",
        ]
        if input.note:
            lines.append(f"- Note: {input.note}")
        lines.append(
            "\nPlease acknowledge and reply with an action plan for the customer."
        )
        await ctx.redis.xadd(
            "queue:outgoing",
            {
                "request_id": ctx.request_id,
                "to_person_email": notify_email,
                "markdown": "\n".join(lines),
                "ts": now.isoformat(),
            },
            maxlen=ctx.outgoing_maxlen,
            approximate=True,
        )
        briefing_sent = True

    log.info(
        "tac_case_escalated",
        case_id=input.case_id,
        notify_email=notify_email or None,
        request_id=ctx.request_id,
    )
    return EscalateTacCaseOutput(
        case_id=input.case_id,
        escalated=True,
        severity_display=sev,
        escalation_path=escalation_path,
        notified_email=notify_email or None,
        briefing_sent=briefing_sent,
    )
