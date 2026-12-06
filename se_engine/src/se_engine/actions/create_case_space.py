"""create_case_space: spin up a Webex space for a TAC case.

Creates a real Webex room through the bot-adapter's internal API (the adapter
owns the bot token — the worker NEVER calls Webex directly), adds the members
(skip-and-report for emails without Webex accounts — the fictional pilot cast),
records the cc list on the case (same-tx audit + SharePoint writeback), and
posts the case summary + what's pending + an action-plan ask into the new
space. Created room ids are tracked in the Redis set ``demo:webex_spaces`` so
"prepare for the demo" can clean them up between runs.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx
import structlog
from pydantic import BaseModel, ConfigDict

from se_engine.internal_auth import internal_headers
from se_engine.audit import write_audit_event
from se_engine.config import get_settings
from se_engine.secure_query import QueryTableInput, build_update
from se_engine.secure_query.builders import build_select
from se_engine.secure_query.builders import run as run_query
from se_engine.sync.pending import clear_pending, enqueue_writeback, mark_pending
from ._shared import (
    SEVERITY_DISPLAY,
    STATUS_DISPLAY,
    days_ago as _days_ago,
    setting_or_default as _setting,
)
from .registry import ActionContext, ActionMeta, register_action

log = structlog.get_logger(__name__)

_TABLE = "tac_cases"
# Redis set of room ids the bot created — the demo-prepare cleanup sweep
# deletes these via the adapter and clears the set.
SPACES_TRACKING_KEY = "demo:webex_spaces"


class CreateCaseSpaceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str
    cc_emails: list[str] = []
    title: str | None = None
    summary_note: str | None = None


class CreateCaseSpaceOutput(BaseModel):
    case_id: str
    room_id: str
    room_title: str
    members_added: list[str]
    members_failed: list[str]
    cc_emails: list[str]
    summary_posted: bool


def _split_emails(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [e.strip().lower() for e in str(raw).replace(",", ";").split(";") if e.strip()]


@register_action(
    ActionMeta(
        name="create_case_space",
        description=(
            "Create a dedicated Webex space for a TAC case: adds the requested "
            "people (BEs etc.) plus the case owner, records them on the case's "
            "CC List (written back to the tracker), and posts the case summary, "
            "what's pending, and a request for an action plan into the new "
            "space. Members without Webex accounts are skipped and reported, "
            "not fatal. Use when the user asks to create a space / add BEs to "
            "the cc list / publish a case summary and ask for an action plan. "
            "Input: the case/SR number and the emails to add."
        ),
        permission_template=f"table:{_TABLE}:write",
        input_model=CreateCaseSpaceInput,
        output_model=CreateCaseSpaceOutput,
        side_effects=["db_write", "sharepoint_writeback", "webex_room_create", "webex_message"],
    )
)
async def create_case_space_handler(
    ctx: ActionContext, input: CreateCaseSpaceInput
) -> CreateCaseSpaceOutput:
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)
    entry = ctx.table_registry.get(_TABLE)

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

    always_include = _split_emails(
        str(await _setting(ctx.runtime, "notifications.space_always_include", ""))
    )
    record_email = str(
        await _setting(
            ctx.runtime,
            "notifications.tac_manager_record_email",
            "tacmanagerseengine@cisco.com",
        )
    )

    # Member list: requested cc's + the requester + the always-include set.
    requested = [e.strip().lower() for e in input.cc_emails if e.strip()]
    # Addresses typed in chat must be in an allowed domain or already be one
    # an admin configured: refuse before any room exists.
    domains = {
        d.strip().lower().lstrip("@")
        for d in str(await _setting(ctx.runtime, "notifications.allowed_email_domains", "cisco.com")).split(";")
        if d.strip()
    }
    webex_email = str(
        await _setting(ctx.runtime, "notifications.tac_manager_webex_email", "")
    ).strip().lower()
    configured = {*always_include, record_email.lower(), webex_email} - {""}
    outside = [
        e for e in requested
        if e not in configured and e.rpartition("@")[2] not in domains
    ]
    if outside:
        raise ValueError(
            "not added: addresses outside the allowed domains "
            f"({', '.join(sorted(domains)) or 'none'}): {', '.join(outside)}"
        )
    members: list[str] = []
    for email in [ctx.actor_email.lower(), *always_include, *requested]:
        if email and email not in members:
            members.append(email)

    title = input.title or (
        f"SR {input.case_id} — {case.get('account_name', '')} — "
        f"{(case.get('title') or '')[:48]}"
    )

    # 1) Create the room BEFORE the DB write so a Webex failure aborts cleanly
    #    (the same-tx audit row below then carries the real room id).
    adapter_url = get_settings().ADAPTER_INTERNAL_URL.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=20.0) as http:
            resp = await http.post(
                f"{adapter_url}/internal/webex/rooms",
                json={"title": title, "member_emails": members},
                headers=internal_headers(),
            )
            resp.raise_for_status()
            room = resp.json()
    except httpx.HTTPError as e:
        raise RuntimeError(f"webex room creation failed via adapter: {e}") from e
    room_id = room["room_id"]
    members_added = list(room.get("added") or [])
    members_failed = [f.get("email", "?") for f in (room.get("failed") or [])]

    # Track the room the moment it exists — BEFORE any step that can still
    # fail — so a mid-action abort never leaves an orphan the demo-reset
    # cleanup sweep cannot find.
    try:
        await ctx.redis.sadd(SPACES_TRACKING_KEY, room_id)
    except Exception as e:  # noqa: BLE001 — tracking is best-effort
        log.warning("space_tracking_failed", room_id=room_id, error=str(e))

    # 2) Record the cc list on the case (merge, don't clobber) + audit same-tx.
    merged_cc = list(
        dict.fromkeys([*_split_emails(case.get("cc_emails")), *requested, record_email])
    )
    now = datetime.now(timezone.utc)
    changes: dict[str, Any] = {
        "cc_emails": "; ".join(merged_cc),
        "last_update_date": now.date().isoformat(),
    }
    update_stmt = build_update(entry, ctx.table_registry, input.case_id, changes)
    async with ctx.session_factory() as db:
        result = await db.execute(update_stmt)
        if (result.rowcount or 0) == 0:
            raise ValueError(f"no TAC case with case_id={input.case_id!r}")
        await write_audit_event(
            db,
            request_id=ctx.request_id,
            service=ctx.audit_service,
            action="create_case_space",
            result="ok",
            actor_email=ctx.actor_email,
            resource=f"table:{_TABLE}:write",
            payload={
                "case_id": input.case_id,
                "room_id": room_id,
                "room_title": title,
                "members_added": members_added,
                "members_failed": members_failed,
                "cc_emails": merged_cc,
            },
        )
        [wb_mark] = await mark_pending(ctx.redis, _TABLE, [input.case_id])
        try:
            await db.commit()
        except BaseException:
            await clear_pending(ctx.redis, _TABLE, [input.case_id], [wb_mark])
            raise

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

    # 3) Post the summary + pending + action-plan ask into the new space.
    sev = SEVERITY_DISPLAY.get(case.get("severity") or "", case.get("severity") or "")
    status = STATUS_DISPLAY.get(case.get("status") or "", case.get("status") or "")
    opened_days = _days_ago(case.get("opened_date"), now.date())
    lines = [
        f"📋 **SR {input.case_id} — {case.get('account_name', '')}**",
        f"**{case.get('title', '')}**",
        f"- Severity: **{sev}** · Status: **{status}**"
        + (f" · Open for **{opened_days} days**" if opened_days is not None else ""),
        f"- Owner: {case.get('owner_email') or '—'}",
        f"- On CC: {', '.join(merged_cc) if merged_cc else '—'}",
        "",
        "**What's pending:**",
        f"- {case.get('next_action') or 'No next action on record'}",
    ]
    if case.get("notes"):
        lines.append(f"- Notes: {case['notes']}")
    if input.summary_note:
        lines.append(f"- {input.summary_note}")
    lines.append(
        "\n**Ask:** please review and reply here with an action plan for this case."
    )
    await ctx.redis.xadd(
        "queue:outgoing",
        {
            "request_id": ctx.request_id,
            "to_room_id": room_id,
            "markdown": "\n".join(lines),
            "ts": now.isoformat(),
        },
        maxlen=ctx.outgoing_maxlen,
        approximate=True,
    )

    log.info(
        "case_space_created",
        case_id=input.case_id,
        room_id=room_id,
        members_added=members_added,
        members_failed=members_failed,
        request_id=ctx.request_id,
    )
    return CreateCaseSpaceOutput(
        case_id=input.case_id,
        room_id=room_id,
        room_title=title,
        members_added=members_added,
        members_failed=members_failed,
        cc_emails=merged_cc,
        summary_posted=True,
    )
