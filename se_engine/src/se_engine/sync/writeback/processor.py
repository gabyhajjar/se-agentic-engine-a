"""Per-event processing: re-check authz, dispatch to sharepoint-gateway."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import metrics
from se_engine.audit import AuditWriter
from se_engine.authz import AuthzClient
from se_engine.sync.schema_writer import _quote
from .errors import InputError, NotFound, Throttled, Upstream
from .sp_client import SPClient

log = structlog.get_logger(__name__)


VERB_BY_OP = {"insert": "write", "update": "write", "delete": "delete"}


def _cell(value: Any) -> Any:
    """A database value as the workbook gets it (same forms the events carried)."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


@dataclass
class WritebackEvent:
    request_id: str
    actor_email: str
    table: str
    op: str
    row: dict[str, Any]
    ts: str


@dataclass
class TableInfo:
    internal_name: str
    pk_column: str
    sharepoint_file_id: str
    sheet_name: str
    status: str
    # internal column name -> workbook header (source_header). Writeback events
    # carry internal names; the sheet is addressed by its headers (C4 fix —
    # previously identical only by accident on legacy test files).
    header_by_name: dict[str, str] = None  # type: ignore[assignment]

    def header(self, name: str) -> str:
        if self.header_by_name:
            return self.header_by_name.get(name, name)
        return name


@dataclass
class ProcessResult:
    result: str  # ok | denied | skipped | error
    error: str | None = None


class Processor:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        sp: SPClient,
        authz: AuthzClient,
        audit: AuditWriter,
    ) -> None:
        self.factory = session_factory
        self.sp = sp
        self.authz = authz
        self.audit = audit

    @staticmethod
    def parse_event(fields: dict[str, str]) -> WritebackEvent:
        op = fields.get("op", "")
        if op not in VERB_BY_OP:
            raise InputError(f"unknown op {op!r}")
        row_raw = fields.get("row", "{}")
        try:
            row = json.loads(row_raw)
        except json.JSONDecodeError as e:
            raise InputError(f"row payload not JSON: {e}") from e
        if not isinstance(row, dict):
            raise InputError("row must be a JSON object")
        return WritebackEvent(
            request_id=fields.get("request_id", ""),
            actor_email=fields.get("actor_email", ""),
            table=fields.get("table", ""),
            op=op,
            row=row,
            ts=fields.get("ts", ""),
        )

    async def process_event(self, event: WritebackEvent, retry: bool = False) -> ProcessResult:
        resource_key = f"table:{event.table}"
        start = time.perf_counter()
        try:
            table = await self._load_table_info(event.table)
            if table is None:
                metrics.events_total.labels(op=event.op, result="skipped").inc()
                await self.audit.write(
                    request_id=event.request_id, action="writeback_skipped",
                    result="ok", resource=resource_key, actor_email=event.actor_email,
                    payload={"op": event.op, "reason": "table not in registry"},
                )
                return ProcessResult("skipped", "table_not_in_registry")

            if table.status != "live":
                metrics.events_total.labels(op=event.op, result="skipped").inc()
                await self.audit.write(
                    request_id=event.request_id, action="writeback_skipped",
                    result="ok", resource=resource_key, actor_email=event.actor_email,
                    payload={"op": event.op, "reason": f"status={table.status}"},
                )
                return ProcessResult("skipped", f"status={table.status}")

            verb = VERB_BY_OP[event.op]
            resource = f"table:{event.table}:{verb}"
            if not await self.authz.allows(event.actor_email, verb, resource):
                metrics.events_total.labels(op=event.op, result="denied").inc()
                pk_value = event.row.get(table.pk_column)
                await self.audit.write(
                    request_id=event.request_id, action="writeback_denied",
                    result="denied", resource=resource_key, actor_email=event.actor_email,
                    payload={"op": event.op, "pk_value": pk_value},
                    error=f"missing {verb} on {resource}",
                )
                log.warning(
                    "writeback_denied_divergence",
                    actor=event.actor_email, op=event.op, table=event.table,
                )
                return ProcessResult("denied", f"missing permission {verb} on {resource}")

            if event.op in ("insert", "update") and table.header_by_name:
                current = await self._current_values(table, event)
                if current is None:
                    # Deleted in the database since this event was queued: its
                    # own delete event takes care of the workbook.
                    metrics.events_total.labels(op=event.op, result="skipped").inc()
                    await self.audit.write(
                        request_id=event.request_id, action="writeback_skipped",
                        result="ok", resource=resource_key, actor_email=event.actor_email,
                        payload={"op": event.op, "reason": "row no longer in database",
                                 "pk_value": event.row.get(table.pk_column)},
                    )
                    return ProcessResult("skipped", "row_deleted")
                event.row = current

            await self._dispatch_op(table, event, retry)

            pk_value = event.row.get(table.pk_column)
            metrics.events_total.labels(op=event.op, result="ok").inc()
            await self.audit.write(
                request_id=event.request_id, action="writeback_ok",
                result="ok", resource=resource_key, actor_email=event.actor_email,
                payload={"op": event.op, "pk_value": pk_value},
            )
            return ProcessResult("ok")

        except Throttled:
            metrics.events_total.labels(op=event.op, result="throttled").inc()
            # Caller handles defer + ack.
            raise
        except NotFound as e:
            metrics.events_total.labels(op=event.op, result="error").inc()
            await self.audit.write(
                request_id=event.request_id, action="writeback_failed",
                result="error", resource=resource_key, actor_email=event.actor_email,
                payload={"op": event.op, "reason": "row_or_file_not_found"},
                error=str(e),
            )
            return ProcessResult("error", "not_found")
        except (Upstream, InputError) as e:
            metrics.events_total.labels(op=event.op, result="error").inc()
            # Caller decides whether to retry (Upstream) or DLQ (InputError).
            raise
        finally:
            metrics.latency_seconds.labels(op=event.op).observe(
                time.perf_counter() - start
            )

    async def _dispatch_op(self, table: TableInfo, event: WritebackEvent, retry: bool = False) -> None:
        if event.op == "insert":
            sheet_row = {table.header(k): v for k, v in event.row.items()}
            # Keyed append on a retry: the first try may have landed before it
            # failed (a timeout, a crash before the ACK). Only retries pay for
            # the check (in table mode it reads the whole table).
            await self.sp.append_row(
                table.sharepoint_file_id, table.sheet_name, sheet_row, event.request_id,
                pk_column=table.header(table.pk_column) if retry else None,
            )
        elif event.op == "update":
            pk_value = event.row.get(table.pk_column)
            if pk_value is None:
                raise InputError(
                    f"update event missing pk column {table.pk_column!r}"
                )
            changes = {
                table.header(k): v
                for k, v in event.row.items() if k != table.pk_column
            }
            if not changes:
                raise InputError("update event has no changes")
            await self.sp.update_row(
                table.sharepoint_file_id,
                table.sheet_name,
                table.header(table.pk_column),
                pk_value,
                changes,
                event.request_id,
            )
        elif event.op == "delete":
            pk_value = event.row.get(table.pk_column)
            if pk_value is None:
                raise InputError(
                    f"delete event missing pk column {table.pk_column!r}"
                )
            await self.sp.delete_row(
                table.sharepoint_file_id,
                table.sheet_name,
                table.header(table.pk_column),
                pk_value,
                event.request_id,
            )
        else:
            raise InputError(f"unsupported op {event.op!r}")

    async def _current_values(self, table: TableInfo, event: WritebackEvent) -> dict[str, Any] | None:
        """The row as the database holds it NOW, for the columns this event
        writes (the whole row for an insert). Writing current values instead of
        the event's own makes a late retry harmless: when update A fails, update
        B succeeds and A is retried minutes later, A must not put back older
        values. None when the row is gone."""
        pk_value = event.row.get(table.pk_column)
        if pk_value is None:
            return dict(event.row)  # the op itself reports the missing key
        names = list(table.header_by_name) if event.op == "insert" else [
            c for c in event.row if c in table.header_by_name
        ]
        if table.pk_column not in names:
            names.append(table.pk_column)
        sql = text(
            f"SELECT {', '.join(_quote(c) for c in names)} "
            f"FROM data.{_quote(table.internal_name)} "
            f"WHERE {_quote(table.pk_column)}::text = :pk"
        )
        async with self.factory() as db:
            row = (await db.execute(sql, {"pk": str(pk_value)})).mappings().first()
        if row is None:
            return None
        return {k: _cell(v) for k, v in row.items()}

    async def _load_table_info(self, internal_name: str) -> TableInfo | None:
        async with self.factory() as db:
            row = (
                await db.execute(
                    text(
                        """
                        SELECT internal_name, pk_column, sharepoint_file_id,
                               sheet_name, status, columns
                        FROM app.table_registry
                        WHERE internal_name = :n
                        """
                    ),
                    {"n": internal_name},
                )
            ).first()
        if row is None:
            return None
        header_by_name = {
            c["name"]: c.get("source_header", c["name"])
            for c in (row.columns or [])
        }
        return TableInfo(
            internal_name=row.internal_name,
            pk_column=row.pk_column,
            sharepoint_file_id=row.sharepoint_file_id,
            sheet_name=row.sheet_name,
            status=row.status,
            header_by_name=header_by_name,
        )
