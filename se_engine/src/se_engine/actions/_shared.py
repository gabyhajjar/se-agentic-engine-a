"""Helpers shared by the governance/brief actions and the demo seeder.

One home for the fail-open runtime-settings read, the date/hour age math, the
severity/status display vocabulary, and the "what counts as open" constants —
so the chat brief, the imperative TAC actions, and the seeded dashboard can
never disagree about them.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

import structlog

log = structlog.get_logger(__name__)

OPEN_STAGES = ["1_prospect", "2_qualification", "3_proposal", "4_negotiation"]
OPEN_CAPTURE_STATUSES = ["new", "contacted", "workshop_scheduled", "pov"]
OPEN_CASE_STATUSES = [
    "open", "in_progress", "pending_customer", "pending_cisco",
    "pending_partner", "escalated",
]

SEVERITY_DISPLAY = {"sev1": "P1", "sev2": "P2", "sev3": "P3", "sev4": "P4"}
STATUS_DISPLAY = {
    "open": "Open",
    "in_progress": "In Progress",
    "pending_customer": "Customer Pending",
    "pending_cisco": "Cisco Pending",
    "pending_partner": "Partner Pending",
    "escalated": "Escalated",
    "resolved": "Resolved",
    "closed": "Closed",
}


async def setting_or_default(runtime: Any, key: str, default: Any) -> Any:
    """Resolve a runtime setting, failing open to the default (no client in
    tests / older call sites, a settings-store hiccup, or an empty value)."""
    if runtime is None:
        return default
    try:
        value = await runtime.get(key)
    except Exception as e:  # noqa: BLE001 — fail open by design
        log.warning("setting_read_failed", key=key, error=str(e))
        return default
    return default if value in (None, "") else value


def hours_ago(value: Any, now: datetime) -> int | None:
    """Whole hours between a TIMESTAMPTZ column value and now (UTC)."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return max(0, int((now - value).total_seconds() // 3600))


def days_ago(value: Any, today: date) -> int | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return None
    if not isinstance(value, date):
        return None
    return (today - value).days
