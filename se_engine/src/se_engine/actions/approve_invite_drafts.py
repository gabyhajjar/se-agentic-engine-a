"""approve_invite_drafts: batch-insert a stashed invite draft (playbook #11).

The invite draft scan (the drafting leg of Invite Autopilot) stashes its
candidate rows in Redis under ``invitedraft:<event_id>`` — JSON
``{"table": "event_invites", "event_id", "count", "rows": [...]}`` with a 7-day
TTL. This action is the approval leg: it reads that stash and runs the SAME
validation + all-or-nothing insert machinery as ``/internal/bulk-insert`` by
instantiating :class:`se_engine.sync.bulk.BulkInserter` in-process — secure_query
coercion + runtime dictionary conformance per row, ONE transaction, ONE same-tx
``bulk_insert`` audit row (so this action sits in ``SAME_TX_AUDIT_ACTIONS`` and
dispatch() writes no second "ok" row), then one ``queue:writeback`` event per
row. On success the stash is deleted; on validation errors NOTHING is written,
the stash survives (fix the taxonomy in the portal, approve again), and the
per-row errors are raised as the action error payload so the LLM can relay
which rows failed.
"""

from __future__ import annotations

import json
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict

from se_engine.dictionary import build_runtime_validator
from se_engine.sync.bulk import MAX_BULK_ROWS, BulkInserter
from .registry import ActionContext, ActionMeta, register_action

log = structlog.get_logger(__name__)

TABLE = "event_invites"
DRAFT_KEY_TEMPLATE = "invitedraft:{event_id}"
# How many per-row errors the raised message names before eliding — the full
# list rides on ActionError.payload and the dispatch() error audit row.
MAX_ERRORS_IN_MESSAGE = 5


class ActionError(Exception):
    """Handler-level failure surfaced to the LLM verbatim (the orchestrator's
    ``action_failed`` envelope) and recorded by dispatch()'s error audit row.
    ``payload`` carries the per-row validation errors, when any."""

    def __init__(
        self, message: str, payload: list[dict[str, Any]] | None = None
    ) -> None:
        self.payload = payload or []
        super().__init__(message)


class ApproveInviteDraftsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str


class ApproveInviteDraftsOutput(BaseModel):
    event_id: str
    inserted: int
    pks: list[Any]


def draft_key(event_id: str) -> str:
    """The stash key the invite draft scan writes (7-day TTL)."""
    return DRAFT_KEY_TEMPLATE.format(event_id=event_id)


def _error_message(errors: list[dict[str, Any]], total: int) -> str:
    parts = []
    for e in errors[:MAX_ERRORS_IN_MESSAGE]:
        col = f" ({e['column']})" if e.get("column") else ""
        parts.append(f"row {e['row']}{col}: {e['message']}")
    suffix = "; …" if len(errors) > MAX_ERRORS_IN_MESSAGE else ""
    return (
        f"{len(errors)} of {total} drafted row(s) failed validation; nothing "
        f"was inserted and the draft was kept — fix the data (or the taxonomy "
        f"in the portal) and approve again: {'; '.join(parts)}{suffix}"
    )


@register_action(
    ActionMeta(
        name="approve_invite_drafts",
        description=(
            "Approve the drafted invite list for one event: inserts ALL drafted "
            "rows for that event into event_invites at once, as one "
            "all-or-nothing batch, then clears the draft. Trigger this when the "
            "user says 'approve invites for <event_id>' (e.g. 'approve invites "
            "for EVT-104'). The draft must already exist — the invite draft scan "
            "prepares it and keeps it for 7 days; if it expired or was never "
            "made, this fails with a clear message instead of inserting anything."
        ),
        permission_template="table:event_invites:write",
        input_model=ApproveInviteDraftsInput,
        output_model=ApproveInviteDraftsOutput,
        side_effects=["db_write", "sharepoint_writeback"],
    )
)
async def approve_invite_drafts_handler(
    ctx: ActionContext, input: ApproveInviteDraftsInput
) -> ApproveInviteDraftsOutput:
    event_id = input.event_id.strip()
    key = draft_key(event_id)

    raw = await ctx.redis.get(key)
    if raw is None:
        raise ActionError(
            f"no invite draft found for event {event_id!r}: the draft expired "
            "(drafts are kept for 7 days) or was never made — ask me to draft "
            "invites for this event first."
        )
    if isinstance(raw, bytes):
        raw = raw.decode()
    try:
        stash = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ActionError(
            f"the invite draft for event {event_id!r} is unreadable — ask me to "
            "draft invites for this event again."
        )
    if stash.get("table") != TABLE:
        raise ActionError(
            f"the stashed draft for event {event_id!r} targets "
            f"{stash.get('table')!r}, not {TABLE!r} — ask me to draft invites "
            "for this event again."
        )
    rows = stash.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ActionError(
            f"the invite draft for event {event_id!r} contains no rows — "
            "nothing to approve."
        )
    if len(rows) > MAX_BULK_ROWS:
        raise ActionError(
            f"the invite draft for event {event_id!r} has {len(rows)} rows, "
            f"more than the batch cap of {MAX_BULK_ROWS} — re-draft a smaller "
            "list."
        )

    # Refresh registry so a newly-registered event_invites table is visible
    # (same pattern as the chat inserter); unknown/non-live raises
    # IdentifierError, which dispatch() audits and the LLM sees.
    async with ctx.session_factory() as db:
        await ctx.table_registry.refresh(db)
    entry = ctx.table_registry.get(TABLE)

    # The SAME machinery as /internal/bulk-insert (do NOT re-implement):
    # secure_query + runtime dictionary validation per row, all-or-nothing
    # insert, same-tx batch audit row, one writeback event per row. The
    # BulkInserter's audit row IS this action's audit row (SAME_TX_AUDIT).
    inserter = BulkInserter(
        ctx.session_factory,
        ctx.table_registry,
        ctx.redis,
        validator=build_runtime_validator(ctx.session_factory),
        service=ctx.audit_service,
        writeback_maxlen=ctx.writeback_maxlen,
    )
    report = await inserter.run(
        entry,
        rows,
        actor_email=ctx.actor_email,
        request_id=ctx.request_id,
        dry_run=False,
    )
    if report.result != "ok":
        # Nothing was written; the stash survives so a corrected taxonomy or
        # re-draft can be approved without redoing the scan.
        raise ActionError(_error_message(report.errors, report.rows), report.errors)

    # Only after the batch committed does the draft disappear — a crash before
    # this point leaves the stash for inspection, never a half-applied batch.
    await ctx.redis.delete(key)
    log.info(
        "invite_drafts_approved",
        event_id=event_id,
        inserted=report.rows,
        request_id=ctx.request_id,
    )
    return ApproveInviteDraftsOutput(
        event_id=event_id, inserted=report.rows, pks=report.pks
    )
