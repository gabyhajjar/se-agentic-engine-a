"""Batch validated inserts (Lane L): the core behind ``/internal/bulk-insert``.

Applies the same per-row contract the chat inserter enforces — ``secure_query``
coercion (:func:`validate_row`) plus the runtime dictionary validator (the
combo the ingester applies) — to a batch of up to :data:`MAX_BULK_ROWS` rows,
then writes ALL of them in ONE transaction: all-or-nothing. Surrogate PKs are
assigned with the SAME advisory-lock helper the chat path uses
(:func:`secure_query.next_surrogate_pk`); each INSERT is visible to the next
``max(pk)`` read inside the transaction, so ids stay dense across the batch
and the lock (re-entrant per transaction) serializes against concurrent chat
inserts until commit.

Contract mirror of ``actions/insert_row.py``, batched:

- the batch audit row (``action="bulk_insert"``, payload ``{table, rows,
  pks}``) is written via :func:`write_audit_event` in the SAME transaction as
  the inserts (hard rule: a mutation never persists without its audit row);
- after commit, ONE ``queue:writeback`` event is emitted PER ROW — the
  writeback processor is row-oriented — carrying the coerced-input row
  (including any server-assigned surrogate PK, so it lands in the sheet cell).

``dry_run`` validates everything and writes nothing — no transaction, no
audit, no writeback events.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import async_sessionmaker

from se_engine.audit import write_audit_event
from .pending import clear_pending, enqueue_writeback, mark_pending
from se_engine.secure_query import (
    CoercionError,
    IdentifierError,
    InputError,
    RegistryEntry,
    TableRegistry,
    build_insert,
    next_surrogate_pk,
    validate_row,
)

log = structlog.get_logger(__name__)

MAX_BULK_ROWS = 200
WRITEBACK_STREAM = "queue:writeback"


@dataclass
class BulkReport:
    result: str  # 'dry_run' | 'ok' | 'error'
    rows: int
    valid: int = 0
    errors: list[dict[str, Any]] = field(default_factory=list)
    pks: list[Any] = field(default_factory=list)


class BulkInserter:
    """Validate a batch, then insert it all-or-nothing (see module docstring)."""

    def __init__(
        self,
        session_factory: async_sessionmaker,
        registry: TableRegistry,
        redis: Any,
        *,
        validator: Any = None,  # runtime dictionary validator (may be None)
        service: str = "worker",
        writeback_maxlen: int = 10_000,
    ) -> None:
        self.factory = session_factory
        self.registry = registry
        self.redis = redis
        self.validator = validator
        self.service = service
        self.writeback_maxlen = writeback_maxlen

    async def run(
        self,
        entry: RegistryEntry,
        rows: list[dict[str, Any]],
        *,
        actor_email: str,
        request_id: str,
        dry_run: bool = False,
    ) -> BulkReport:
        errors = await self._validate(entry, rows)
        valid = len(rows) - len({e["row"] for e in errors})
        if dry_run:
            return BulkReport("dry_run", rows=len(rows), valid=valid, errors=errors)
        if errors:
            return BulkReport("error", rows=len(rows), valid=valid, errors=errors)
        pks = await self._insert_all(
            entry, rows, actor_email=actor_email, request_id=request_id
        )
        return BulkReport("ok", rows=len(rows), valid=len(rows), pks=pks)

    # ── internals ──

    async def _validate(
        self, entry: RegistryEntry, rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Per-row errors ``{row, column, message}`` — secure_query coercion +
        dictionary conformance (the same combo the ingester applies), plus a
        within-batch duplicate-PK check so all-or-nothing fails before the DB
        would reject the batch mid-transaction."""
        errors: list[dict[str, Any]] = []
        seen_pks: dict[Any, int] = {}
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                errors.append(
                    {"row": i, "column": "", "message": "row must be an object"}
                )
                continue
            try:
                coerced = validate_row(entry, row, mode="insert")
            except (IdentifierError, InputError, CoercionError) as e:
                errors.append({"row": i, "column": "", "message": str(e)})
                continue
            pk = coerced.get(entry.pk_column)
            if pk is not None:
                if pk in seen_pks:
                    errors.append(
                        {
                            "row": i,
                            "column": entry.pk_column,
                            "message": (
                                f"duplicate {entry.pk_column} {pk!r} "
                                f"(also in row {seen_pks[pk]})"
                            ),
                        }
                    )
                else:
                    seen_pks[pk] = i
            if self.validator is not None:
                violations = await self.validator.validate_row(
                    entry.internal_name, coerced
                )
                errors.extend(
                    {"row": i, "column": c, "message": f"dictionary: {m}"}
                    for c, m in violations
                )
        return errors

    async def _insert_all(
        self,
        entry: RegistryEntry,
        rows: list[dict[str, Any]],
        *,
        actor_email: str,
        request_id: str,
    ) -> list[Any]:
        pks: list[Any] = []
        out_rows: list[dict[str, Any]] = []
        async with self.factory() as db:
            for row in rows:
                # `row` is what we both persist and write back (insert_row's
                # contract): a server-assigned surrogate PK must reach the
                # SharePoint cell too.
                row = dict(row)
                if entry.is_surrogate_pk() and entry.pk_column not in row:
                    row[entry.pk_column] = await next_surrogate_pk(
                        db, entry, self.registry
                    )
                coerced = validate_row(entry, row, mode="insert")
                await db.execute(build_insert(entry, self.registry, row))
                pks.append(coerced.get(entry.pk_column))
                out_rows.append(row)
            # ONE audit row for the whole batch, committed WITH the inserts.
            await write_audit_event(
                db,
                request_id=request_id,
                service=self.service,
                action="bulk_insert",
                result="ok",
                actor_email=actor_email,
                resource=f"table:{entry.internal_name}:write",
                payload={"table": entry.internal_name, "rows": len(rows), "pks": pks},
            )
            wb_marks = await mark_pending(self.redis, entry.internal_name, pks)
            try:
                await db.commit()
            except BaseException:
                await clear_pending(self.redis, entry.internal_name, pks, wb_marks)
                raise

        # Emit writeback events AFTER commit succeeds — one per row, because
        # the writeback processor (sync/writeback/processor.py) is row-oriented.
        ts = datetime.now(timezone.utc).isoformat()
        for row, pk, mark in zip(out_rows, pks, wb_marks):
            await enqueue_writeback(
                self.redis, request_id=request_id, actor_email=actor_email,
                table=entry.internal_name, op="insert", row=row, pk=pk,
                maxlen=self.writeback_maxlen, mark=mark, ts=ts,
            )
        log.info(
            "bulk_insert_committed",
            table=entry.internal_name,
            rows=len(rows),
            request_id=request_id,
        )
        return pks
