"""Changes that wait for the person's "yes" (chat only).

Policy (decided 2026-12-06): always confirm deletes, changes to several rows,
and actions that reach people outside the chat (Webex messages, new spaces,
invites); never a single complete row added or changed.

How it works:
- In the tool loop, a call that needs confirmation is checked first (valid
  input, action switched on, permission, and the target row exists) and then
  HELD, not run. The model is told it is not done.
- At the end of the turn the engine itself lists exactly what will happen,
  with what the database holds for each target (account, title, severity...),
  and asks for yes or no. The list never depends on the model's wording.
- The held batch is stored per thread AND per person (a "yes" from someone
  else in a group space confirms nothing) and taken with GETDEL, so a repeated
  or redelivered "yes" runs nothing twice.
- On the next message from that person: a plain yes runs exactly the stored
  calls through the normal dispatch (permission and switches checked again);
  no cancels; anything else drops the batch. After 15 minutes it has expired.

MCP and /v1 clients call dispatch directly and are not gated.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from se_engine.actions.registry import (
    REGISTRY,
    action_enabled,
    action_verb,
    render_permission_template,
)

CONFIRM_WINDOW_SECONDS = 15 * 60
_KEEP_SECONDS = 24 * 3600  # kept past the window, so a late "yes" can be told it expired
ROW_WRITES = frozenset({"insert_row", "update_row"})
_OUTWARD_EFFECTS = ("webex_", "email")

_YES = {
    "yes", "y", "yep", "yeah", "yes please", "confirm", "confirmed", "i confirm",
    "go ahead", "yes go ahead", "go", "do it", "yes do it", "please do", "proceed",
    "ok", "okay", "ok go ahead", "sure", "approve", "approved", "yes confirm",
}
_NO = {"no", "n", "nope", "cancel", "stop", "abort", "don't", "dont", "do not", "no thanks", "no cancel"}

# Fields that identify a row to a person, in the order they are shown.
_IDENTIFYING = (
    "account_name", "opportunity_name", "title", "event_name", "name", "full_name",
    "partner_name", "severity", "stage", "status", "activity_type", "activity_date",
    "description", "summary",
)

# Key columns of the tables the gated actions name directly (others: table registry).
PK_BY_TABLE = {"tac_cases": "case_id", "events": "event_id"}

# Where an action's target row lives: (table argument or fixed table, key argument).
_TARGETS: dict[str, tuple[str | None, str]] = {
    "delete_row": (None, "pk_value"),
    "update_row": (None, "pk_value"),
    "escalate_tac_case": ("tac_cases", "case_id"),
    "create_case_space": ("tac_cases", "case_id"),
    "approve_invite_drafts": ("events", "event_id"),
}


def always_confirm(name: str) -> bool:
    handler = REGISTRY.get(name)
    if handler is None:
        return False
    if action_verb(name) == "delete" or name == "approve_invite_drafts":
        return True
    return any(e.startswith(_OUTWARD_EFFECTS) for e in (handler.meta.side_effects or []))


def answer(text: str) -> str | None:
    """'yes', 'no', or None for anything else."""
    words = re.sub(r"[^\w' ]+", " ", text.lower()).split()
    phrase = " ".join(words)
    if phrase in _YES:
        return "yes"
    if phrase in _NO:
        return "no"
    return None


def _row_key(name: str, args: dict[str, Any]) -> tuple[str, str]:
    table = str(args.get("table", ""))
    if name == "insert_row":
        return table, "new:" + json.dumps(args.get("row") or {}, sort_keys=True, default=str)
    return table, str(args.get("pk_value"))


@dataclass
class TurnGate:
    """What one chat turn held back, and the single-row changes it made."""

    held: list[dict[str, Any]] = field(default_factory=list)
    rows_written: set[tuple[str, str]] = field(default_factory=set)
    done: list[str] = field(default_factory=list)

    def should_hold(self, name: str, args: dict[str, Any], batch_row_writes: int) -> bool:
        if always_confirm(name):
            return True
        if name not in ROW_WRITES:
            return False
        if batch_row_writes > 1 or any(h["action"] in ROW_WRITES for h in self.held):
            return True  # several rows at once
        return bool(self.rows_written) and _row_key(name, args) not in self.rows_written

    def record(self, name: str, args: dict[str, Any], result: Any) -> None:
        """A row write that ran: count it only when it succeeded."""
        if name in ROW_WRITES and isinstance(result, dict) and "error" not in result:
            self.rows_written.add(_row_key(name, args))
            self.done.append(describe(name, args, ""))


def _short(value: Any, limit: int = 60) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe(name: str, args: dict[str, Any], about: str) -> str:
    about = f" ({about})" if about else ""
    if name == "delete_row":
        return f"Delete {args.get('table')} row {args.get('pk_value')}{about}"
    if name == "update_row":
        changes = "; ".join(f"{k} → {_short(v, 40)}" for k, v in (args.get("changes") or {}).items())
        return f"Change {args.get('table')} row {args.get('pk_value')}{about}: {changes}"
    if name == "insert_row":
        row = args.get("row") or {}
        fields = "; ".join(f"{k}: {_short(v, 40)}" for k, v in list(row.items())[:5])
        return f"Add to {args.get('table')}: {fields}"
    if name == "escalate_tac_case":
        note = f" (note: {_short(args['note'], 80)})" if args.get("note") else ""
        return f"Escalate TAC case {args.get('case_id')}{about} to TAC management{note}"
    if name == "create_case_space":
        cc = args.get("cc_emails") or []
        people = f", adding {', '.join(cc)}" if cc else ""
        return f"Create a Webex space for TAC case {args.get('case_id')}{about}{people}"
    if name == "approve_invite_drafts":
        return f"Approve and add the invite drafts for event {args.get('event_id')}{about}"
    return f"{name} {_short(json.dumps(args, default=str), 150)}"


def summarize_row(row: dict[str, Any]) -> str:
    parts = [f"{_short(row[k], 50)}" for k in _IDENTIFYING if row.get(k) not in (None, "")]
    return ", ".join(parts[:4])


async def preflight(name: str, args: dict[str, Any], ctx: Any) -> str | None:
    """Why the call would fail, or None. Checked before holding, so the person
    is never asked to confirm something that cannot run."""
    handler = REGISTRY.get(name)
    if handler is None:
        return "unknown action"
    try:
        parsed = handler.meta.input_model.model_validate(args)
    except ValidationError as e:
        first = e.errors()[0] if e.errors() else {}
        return f"invalid input: {'.'.join(str(p) for p in first.get('loc', ()))} {first.get('msg', '')}".strip()
    if not await action_enabled(ctx.runtime, name):
        return "this action is switched off"
    resource = render_permission_template(handler.meta.permission_template, parsed)
    if not await ctx.authz.allows(ctx.actor_email, action_verb(name), resource):
        return f"not permitted ({resource})"
    return None


def target(name: str, args: dict[str, Any]) -> tuple[str, Any] | None:
    """(table, key) of the row an action acts on, when it has one."""
    spec = _TARGETS.get(name)
    if spec is None:
        return None
    table = spec[0] or args.get("table")
    key = args.get(spec[1])
    return (str(table), key) if table and key not in (None, "") else None


def block(held: list[dict[str, Any]], done: list[str]) -> str:
    lines = ["**Waiting for your OK.** Not done yet:"]
    lines += [f"- {h['line']}" for h in held[:20]]
    if len(held) > 20:
        lines.append(f"- … and {len(held) - 20} more")
    if done:
        lines.append("")
        lines.append("Already done in this message:")
        lines += [f"- {d}" for d in done[:10]]
    lines.append("")
    lines.append("Reply **yes** to go ahead or **no** to cancel (valid for 15 minutes).")
    return "\n".join(lines)


class PendingStore:
    """One held batch per thread and person, taken once."""

    def __init__(self, redis: Any, prefix: str) -> None:
        self.redis = redis
        self.prefix = prefix

    def _key(self, thread_id: str, actor_email: str) -> str:
        return f"{self.prefix}{thread_id}:confirm:{actor_email.lower()}"

    async def put(self, thread_id: str, actor_email: str, batch: dict[str, Any]) -> None:
        batch = {**batch, "created": time.time()}
        await self.redis.set(self._key(thread_id, actor_email), json.dumps(batch, default=str), ex=_KEEP_SECONDS)

    async def take(self, thread_id: str, actor_email: str) -> dict[str, Any] | None:
        raw = await self.redis.getdel(self._key(thread_id, actor_email))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None


def expired(batch: dict[str, Any]) -> bool:
    return time.time() - float(batch.get("created", 0)) > CONFIRM_WINDOW_SECONDS
