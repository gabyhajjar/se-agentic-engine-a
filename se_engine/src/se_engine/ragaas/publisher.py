"""Reference-event publisher core (P8-7 R1.1; queue wiring lands in R2.3).

Build-plan invariant 1 in code: an event is only a reference
``{table, pk, op, request_id}`` — the publisher re-reads the CURRENT committed
row and flags at consume time and derives publish vs delete from what it
finds. That makes live updates, backfills, retries, and DLQ replays idempotent
by construction, and makes quarantined rows unreachable (they never exist in
``data.*``).

Decision table (invariants 1/3/5):
- no spec / opted out          → delete (op-independent: stale docs must go)
- row missing (deleted)        → delete
- row fails the row_filter     → delete (predicate exit, e.g. reusable=false)
- publish gate OFF             → mark the table re-sync-required, skip publish
                                 (invariant 5: deletes above still ran; the
                                 pause degrades to a backfill marker, never a
                                 silent skip)
- otherwise                    → render + publish

The DB/audit callables are injected so R2 can wire real secure-query loaders
and the audit writer while R1 unit-tests the decision table with fakes.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Mapping

import structlog
from pydantic import BaseModel

from .client import RagaasClient
from .renderer import CollectionSpec, doc_id, render_document

log = structlog.get_logger(__name__)

SYSTEM_USER = "se-engine-platform"

SpecLoader = Callable[[str], Awaitable[CollectionSpec | None]]
RowLoader = Callable[[str, str], Awaitable[Mapping[str, Any] | None]]
RowPredicate = Callable[[CollectionSpec, Mapping[str, Any]], bool]
AuditWriter = Callable[..., Awaitable[None]]
PublishGate = Callable[[], Awaitable[bool]]
ResyncMarker = Callable[[str], Awaitable[None]]


class PublishEvent(BaseModel):
    """One ``queue:ragaas`` entry (the 02-data-model minimum: request_id, ts)."""

    request_id: str
    ts: str = ""
    table: str
    pk: str
    op: str = "upsert"  # advisory; the publisher decides from current state


def _row_matches(spec: CollectionSpec, row: Mapping[str, Any]) -> bool:
    """Evaluate the spec's row_filter (secure_query Filter-list, eq/ne/in only).

    v1 supports the closed subset the seeds use; anything unknown fails closed
    (row treated as non-matching → delete) so a bad filter can never leak rows.
    """
    for f in spec.row_filter:
        col, op, value = f.get("column"), f.get("op", "eq"), f.get("value")
        actual = row.get(col) if col else None
        if op == "eq":
            ok = actual == value
        elif op == "ne":
            ok = actual != value
        elif op == "in":
            ok = isinstance(value, list) and actual in value
        else:
            log.error("ragaas_row_filter_unknown_op", table=spec.table, op=op)
            return False
        if not ok:
            return False
    return True


class Publisher:
    def __init__(
        self,
        client: RagaasClient,
        load_spec: SpecLoader,
        load_row: RowLoader,
        audit: AuditWriter | None = None,
        row_predicate: RowPredicate = _row_matches,
        publish_gate: PublishGate | None = None,
        mark_resync: ResyncMarker | None = None,
    ) -> None:
        self.client = client
        self.load_spec = load_spec
        self.load_row = load_row
        self.audit = audit
        self.row_predicate = row_predicate
        self.publish_gate = publish_gate
        self.mark_resync = mark_resync

    async def handle(self, event: PublishEvent) -> str:
        """Process one reference event. Returns the outcome for tests/metrics:
        ``published`` | ``deleted`` | ``skipped`` | ``paused``."""
        spec = await self.load_spec(event.table)
        target = doc_id(event.table, event.pk)

        if spec is None:
            # Never opted in — nothing can be in the index under this table.
            log.debug("ragaas_publish_skip_no_spec", table=event.table)
            return "skipped"

        if not spec.opt_in:
            # Opted out after ingestion: stale docs must be removed (invariant 4).
            await self.client.delete(target, SYSTEM_USER)
            await self._audit(event, "ragaas_delete", "ok", reason="opted_out")
            return "deleted"

        row = await self.load_row(event.table, event.pk)
        if row is None or not self.row_predicate(spec, row):
            reason = "row_deleted" if row is None else "predicate_exit"
            await self.client.delete(target, SYSTEM_USER)
            await self._audit(event, "ragaas_delete", "ok", reason=reason)
            return "deleted"

        if self.publish_gate is not None and not await self._gate_open():
            # Invariant 5: ingest kill switch pauses NEW publishes only —
            # the deletes above already ran. Degrade to a re-sync marker so
            # re-enabling + backfill republishes what was skipped.
            if self.mark_resync is not None:
                await self.mark_resync(event.table)
            await self._audit(event, "ragaas_publish", "denied", reason="ingest_disabled")
            return "paused"

        await self.client.ingest(render_document(spec, row, SYSTEM_USER))
        await self._audit(event, "ragaas_publish", "ok")
        return "published"

    async def _gate_open(self) -> bool:
        """features.ragaas_ingest_enabled; the switch defaults OFF, so a
        broken settings store reads as closed (fail-safe for an off-by-default
        feature — the opposite polarity of the fail-open nudge switches)."""
        try:
            return bool(await self.publish_gate())  # type: ignore[misc]
        except Exception as e:
            log.warning("ragaas_gate_check_failed", error=str(e)[:160])
            return False

    async def _audit(self, event: PublishEvent, action: str, result: str, **extra: Any) -> None:
        """Invariant 8: every publish/delete writes audit.events (wired in R2)."""
        if self.audit is None:
            return
        await self.audit(
            request_id=event.request_id,
            action=action,
            resource=doc_id(event.table, event.pk),
            result=result,
            payload=extra or None,
        )
