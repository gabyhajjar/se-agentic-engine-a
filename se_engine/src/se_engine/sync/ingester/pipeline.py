"""Per-event ingest pipeline."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from se_engine.audit import AuditWriter
from se_engine.sync.pending import protected as protected_rows
from se_engine.sync.schema_writer import SchemaWriter, _quote

from . import metrics
from .coercion import coerce_row
from .config import Settings
from .differ import ExistingRow, diff_rows
from .errors import IngestAborted, NotFound, SchemaMismatch, Throttled, Upstream
from .parser import load_sheet, parse_rows
from .schemas import (
    ColumnSpec,
    CoercedRow,
    ProcessResult,
    RowError,
    SyncEvent,
    TableRegistryEntry,
)
from .sp_client import SPClient

log = structlog.get_logger(__name__)

# A row held for a writeback marked within this window makes the next poll read
# the file again; older marks hold the row without forcing re-reads.
RECHECK_WINDOW_SECONDS = 900


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker,
        sp: SPClient,
        audit: AuditWriter,
        schema_writer: SchemaWriter,
        dictionary: Any = None,
        ragaas_redis: Any = None,
        redis: Any = None,
    ) -> None:
        self.settings = settings
        self.factory = session_factory
        self.sp = sp
        self.audit = audit
        self.schema_writer = schema_writer
        # Optional DictionaryValidator (P8-1). None -> conformance checks off.
        self.dictionary = dictionary
        # Optional Redis client for RAGaaS reference events (P8-7 R2.3).
        # None -> no knowledge-collection publishing from the ingest path.
        self.ragaas_redis = ragaas_redis
        # Redis holding the pending-writeback marks (se_engine/sync/pending.py).
        # None (unit tests without Redis) -> no protection.
        self.redis = redis if redis is not None else ragaas_redis
        self.tz = ZoneInfo(settings.INGEST_LOCAL_TZ)

    async def _hold_pending(self, entry: TableRegistryEntry, diff: Any) -> tuple[list[str], bool]:
        """Leave alone the rows whose chat change has not reached the workbook
        yet (or reached it moments ago): the sheet's copy of them is stale, and
        applying it would delete a row chat just added, undo a chat update or
        bring back a row chat deleted. Read AFTER the existing-rows query: a
        chat write marks its row before its commit, so every row that query
        saw is already marked.

        Returns the held keys, and whether the file must be read again: true
        when a held row was marked recently, so the sheet's version is applied
        once the writeback has landed. Old marks (a writeback that failed for
        good) still hold the row but do not force a re-read every poll."""
        if self.redis is None:
            return [], False
        marks = await protected_rows(self.redis, entry.internal_name)  # Redis down: ingest fails, retries
        if not marks:
            return [], False
        pk = entry.pk_column

        def free(value: Any) -> bool:
            return str(value) not in marks

        held = sorted(
            {str(r.values.get(pk)) for r in [*diff.inserts, *diff.updates] if not free(r.values.get(pk))}
            | {str(v) for v in diff.deletes if not free(v)}
        )
        if not held:
            return [], False
        diff.inserts = [r for r in diff.inserts if free(r.values.get(pk))]
        diff.updates = [r for r in diff.updates if free(r.values.get(pk))]
        diff.deletes = [v for v in diff.deletes if free(v)]
        now = time.time()
        reread = any(now - marks[k] < RECHECK_WINDOW_SECONDS for k in held)
        log.info("ingest_rows_held", table=entry.internal_name, held=held[:20], count=len(held), reread=reread)
        return held, reread

    async def process_event(self, event: SyncEvent) -> ProcessResult:
        resource = f"table:{event.internal_name}"
        start = time.perf_counter()
        try:
            entry = await self._load_registry_entry(event.internal_name)
            if entry is None:
                metrics.events_total.labels(result="skipped").inc()
                await self.audit.write(
                    request_id=event.request_id, action="sync_skipped",
                    result="ok", resource=resource,
                    payload={"reason": "table not in registry"},
                )
                return ProcessResult(event.internal_name, "skipped")
            if entry.status != "live":
                metrics.events_total.labels(result="skipped").inc()
                await self.audit.write(
                    request_id=event.request_id, action="sync_skipped",
                    result="ok", resource=resource,
                    payload={"reason": f"status={entry.status}"},
                )
                return ProcessResult(event.internal_name, "skipped")

            if entry.last_seen_etag and entry.last_seen_etag == event.etag:
                metrics.events_total.labels(result="no_change").inc()
                await self.audit.write(
                    request_id=event.request_id, action="sync_no_change",
                    result="ok", resource=resource,
                    payload={"etag": event.etag},
                )
                return ProcessResult(event.internal_name, "no_change", etag=event.etag)

            await self.schema_writer.ensure_table(entry)

            workbook_bytes = await self.sp.download(event.file_id, request_id=event.request_id)
            # openpyxl parsing is CPU-bound (seconds on a large workbook): off the
            # event loop, so chat, writeback and polling keep running meanwhile.
            parsed_rows = await asyncio.to_thread(
                lambda: list(parse_rows(load_sheet(workbook_bytes, entry.sheet_name), entry.columns))
            )

            coerced_rows: list[CoercedRow] = []
            unassigned_rows: list[CoercedRow] = []   # surrogate PK to assign (P8-1)
            quarantined_rows: list[CoercedRow] = []  # dictionary violations (P8-1)
            all_errors: list[RowError] = []
            rows_total = 0
            for parsed in parsed_rows:
                rows_total += 1
                row, errs = coerce_row(parsed.source_row, parsed.raw_values, entry.columns, self.tz)
                all_errors.extend(errs)
                if len(all_errors) > self.settings.MAX_ROW_ERRORS_PER_FILE:
                    raise IngestAborted(
                        f"row errors exceeded MAX_ROW_ERRORS_PER_FILE "
                        f"({self.settings.MAX_ROW_ERRORS_PER_FILE})"
                    )

                pk_missing = row.values.get(entry.pk_column) is None
                # A missing PK is fatal for natural-key tables; for surrogate
                # tables it means "assign one" (Excel-first rows, P8-1).
                if pk_missing and entry.pk_strategy != "surrogate_seq":
                    all_errors.append(
                        RowError(
                            source_row=parsed.source_row,
                            column=entry.pk_column,
                            value_repr="None",
                            message=f"pk column {entry.pk_column!r} cannot be null",
                        )
                    )
                    continue

                # Dictionary conformance (P8-1): violating rows are quarantined —
                # skipped from the upsert AND protected from the delete pass.
                if self.dictionary is not None:
                    violations = await self.dictionary.validate_row(
                        entry.internal_name, row.values
                    )
                    if violations:
                        for column, message in violations:
                            all_errors.append(
                                RowError(
                                    source_row=parsed.source_row,
                                    column=column,
                                    value_repr=repr(row.values.get(column))[:80],
                                    message=f"dictionary: {message}",
                                )
                            )
                        if len(all_errors) > self.settings.MAX_ROW_ERRORS_PER_FILE:
                            raise IngestAborted(
                                f"row errors exceeded MAX_ROW_ERRORS_PER_FILE "
                                f"({self.settings.MAX_ROW_ERRORS_PER_FILE})"
                            )
                        quarantined_rows.append(row)
                        continue

                if pk_missing:
                    unassigned_rows.append(row)
                else:
                    coerced_rows.append(row)

            result = await self._apply_diff(
                entry, coerced_rows, unassigned_rows, quarantined_rows,
                rows_total, all_errors, event,
            )

            metrics.events_total.labels(result="ok").inc()
            metrics.process_duration_seconds.labels(table=event.internal_name).observe(
                time.perf_counter() - start
            )
            return result

        except IngestAborted as e:
            metrics.events_total.labels(result="aborted").inc()
            await self.audit.write(
                request_id=event.request_id, action="sync_aborted",
                result="error", resource=resource,
                payload={"etag": event.etag},
                error=str(e),
            )
            return ProcessResult(event.internal_name, "aborted", error=str(e))
        except Throttled as e:
            metrics.events_total.labels(result="throttled").inc()
            # No audit here — caller handles retry counter + DLQ.
            raise
        except (NotFound, Upstream, SchemaMismatch) as e:
            metrics.events_total.labels(result="error").inc()
            await self.audit.write(
                request_id=event.request_id, action="sync_aborted",
                result="error", resource=resource,
                payload={"etag": event.etag}, error=str(e),
            )
            return ProcessResult(event.internal_name, "error", error=str(e))

    # ────────── helpers ──────────

    async def _load_registry_entry(self, internal_name: str) -> TableRegistryEntry | None:
        stmt = text(
            """
            SELECT id, internal_name, pk_column, pk_strategy, columns,
                   sharepoint_file_id, sharepoint_path, sheet_name,
                   last_seen_etag, last_synced_at, status
            FROM app.table_registry
            WHERE internal_name = :n
            """
        )
        async with self.factory() as db:
            row = (await db.execute(stmt, {"n": internal_name})).first()
        if row is None:
            return None
        cols = [
            ColumnSpec(
                name=c["name"], sql_type=c["sql_type"],
                nullable=c.get("nullable", True),
                source_header=c.get("source_header", c["name"]),
            )
            for c in (row.columns or [])
        ]
        return TableRegistryEntry(
            id=row.id, internal_name=row.internal_name,
            pk_column=row.pk_column, columns=cols,
            sharepoint_file_id=row.sharepoint_file_id,
            sharepoint_path=row.sharepoint_path,
            sheet_name=row.sheet_name,
            last_seen_etag=row.last_seen_etag,
            last_synced_at=row.last_synced_at,
            status=row.status,
            pk_strategy=row.pk_strategy or "natural",
        )

    async def _apply_diff(
        self,
        entry: TableRegistryEntry,
        new_rows: list[CoercedRow],
        unassigned_rows: list[CoercedRow],
        quarantined_rows: list[CoercedRow],
        rows_total: int,
        all_errors: list[RowError],
        event: SyncEvent,
    ) -> ProcessResult:
        resource = f"table:{entry.internal_name}"
        table_ddl = f"data.{_quote(entry.internal_name)}"
        pk_quoted = _quote(entry.pk_column)

        assigned_ids: list[int] = []
        async with self.factory() as db:
            # Surrogate-PK backfill (P8-1): rows added directly in Excel arrive
            # with an empty id cell. Serialize with the chat-path inserter (same
            # advisory lock as secure_query.next_surrogate_pk), assign max+1
            # sequentially, and write each id back into the sheet BEFORE the DB
            # commit — if the Graph write fails, the whole ingest aborts and
            # retries, so ids can never diverge between sheet and DB.
            if unassigned_rows:
                await db.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                    {"k": f"data.{entry.internal_name}:pk"},
                )
                current_max = (
                    await db.execute(
                        text(f"SELECT COALESCE(MAX({pk_quoted}), 0) FROM {table_ddl}")
                    )
                ).scalar_one()
                batch_max = 0
                for r in list(new_rows) + list(quarantined_rows):
                    v = r.values.get(entry.pk_column)
                    if isinstance(v, int) and v > batch_max:
                        batch_max = v
                next_id = max(int(current_max), batch_max)
                pk_header = next(
                    (c.source_header for c in entry.columns if c.name == entry.pk_column),
                    entry.pk_column,
                )
                for row in sorted(unassigned_rows, key=lambda r: r.source_row):
                    next_id += 1
                    row.values[entry.pk_column] = next_id
                    assigned_ids.append(next_id)
                    await self.sp.set_cell(
                        entry.sharepoint_file_id,
                        entry.sheet_name,
                        row.source_row,
                        pk_header,
                        next_id,
                        request_id=event.request_id,
                    )
                    new_rows.append(row)

            existing_rows = (
                await db.execute(
                    text(
                        f'SELECT {pk_quoted} AS pk_value, "_row_hash" '
                        f"FROM {table_ddl}"
                    )
                )
            ).all()
            existing = [
                ExistingRow(pk_value=r.pk_value, row_hash=r._row_hash) for r in existing_rows
            ]

            diff = diff_rows(existing, new_rows, entry.pk_column, entry.columns)
            held, reread = await self._hold_pending(entry, diff)

            # Quarantined rows are ABSENT from new_rows, so the differ would
            # schedule their DB copies for deletion. A dictionary violation
            # must never delete data — protect those PKs.
            if quarantined_rows and diff.deletes:
                protected = {
                    str(r.values.get(entry.pk_column))
                    for r in quarantined_rows
                    if r.values.get(entry.pk_column) is not None
                }
                if protected:
                    diff.deletes = [
                        pk for pk in diff.deletes if str(pk) not in protected
                    ]

            # INSERTs
            if diff.inserts:
                col_names_sql = ", ".join(
                    [_quote("_source_row"), _quote("_row_hash")] +
                    [_quote(c.name) for c in entry.columns]
                )
                placeholders = ", ".join(
                    [":_source_row", ":_row_hash"] +
                    [f":{c.name}" for c in entry.columns]
                )
                ins_stmt = text(
                    f"INSERT INTO {table_ddl} ({col_names_sql}) VALUES ({placeholders})"
                )
                for r in diff.inserts:
                    params = {"_source_row": r.source_row, "_row_hash": r.row_hash}
                    params.update({c.name: r.values.get(c.name) for c in entry.columns})
                    await db.execute(ins_stmt, params)

            # UPDATEs
            if diff.updates:
                set_clause = ", ".join(
                    [f"{_quote(c.name)} = :{c.name}" for c in entry.columns if c.name != entry.pk_column]
                    + ['"_row_hash" = :_row_hash', '"_source_row" = :_source_row',
                       '"_ingested_at" = now()']
                )
                upd_stmt = text(
                    f"UPDATE {table_ddl} SET {set_clause} WHERE {pk_quoted} = :pk_value"
                )
                for r in diff.updates:
                    params: dict[str, Any] = {
                        c.name: r.values.get(c.name)
                        for c in entry.columns if c.name != entry.pk_column
                    }
                    params["_row_hash"] = r.row_hash
                    params["_source_row"] = r.source_row
                    params["pk_value"] = r.values.get(entry.pk_column)
                    await db.execute(upd_stmt, params)

            # DELETEs
            if diff.deletes:
                del_stmt = text(
                    f"DELETE FROM {table_ddl} WHERE {pk_quoted} IN :pks"
                ).bindparams(bindparam("pks", expanding=True))
                await db.execute(del_stmt, {"pks": diff.deletes})

            # registry update
            await db.execute(
                text(
                    "UPDATE app.table_registry "
                    "SET last_seen_etag = :etag, last_synced_at = :ts "
                    "WHERE internal_name = :n"
                ),
                {
                    # A held row's sheet version is applied on a later pass: keep
                    # the old eTag so the next poll reads the file again.
                    "etag": entry.last_seen_etag if reread else event.etag,
                    "ts": datetime.now(timezone.utc),
                    "n": entry.internal_name,
                },
            )
            await db.commit()

        # P8-7 R2.3: RAGaaS reference events, strictly post-commit (invariant
        # 2). One event per changed row; deletes propagate too. No-ops unless
        # the table carries a flags row; failures log, never break an ingest.
        if self.ragaas_redis is not None and (
            diff.inserts or diff.updates or diff.deletes
        ):
            from se_engine.ragaas.enqueue import enqueue_row_event

            for r in list(diff.inserts) + list(diff.updates):
                await enqueue_row_event(
                    self.ragaas_redis, self.factory,
                    table=entry.internal_name,
                    pk=r.values.get(entry.pk_column),
                    op="upsert", request_id=event.request_id,
                )
            for pk in diff.deletes:
                await enqueue_row_event(
                    self.ragaas_redis, self.factory,
                    table=entry.internal_name, pk=pk,
                    op="delete", request_id=event.request_id,
                )

        # metrics + audit
        metrics.rows_added_total.labels(table=entry.internal_name).inc(len(diff.inserts))
        metrics.rows_changed_total.labels(table=entry.internal_name).inc(len(diff.updates))
        metrics.rows_removed_total.labels(table=entry.internal_name).inc(len(diff.deletes))
        metrics.rows_error_total.labels(table=entry.internal_name).inc(len(all_errors))

        conformance_pct = (
            round(100.0 * (1 - len(quarantined_rows) / rows_total), 1)
            if rows_total else 100.0
        )
        await self.audit.write(
            request_id=event.request_id, action="sync_ingested",
            result="ok", resource=resource,
            payload={
                "rows_added": len(diff.inserts),
                "rows_changed": len(diff.updates),
                "rows_removed": len(diff.deletes),
                "rows_error": len(all_errors),
                "rows_total": rows_total,
                "rows_quarantined": len(quarantined_rows),
                "rows_pk_assigned": len(assigned_ids),
                "rows_held_for_writeback": len(held),
                "conformance_pct": conformance_pct,
                "etag": event.etag,
            },
        )
        if assigned_ids:
            await self.audit.write(
                request_id=event.request_id, action="sync_pk_assigned",
                result="ok", resource=resource,
                payload={
                    "count": len(assigned_ids),
                    "ids": assigned_ids[:20],
                    "pk_column": entry.pk_column,
                },
            )
        for err in all_errors[:50]:
            await self.audit.write(
                request_id=event.request_id, action="sync_row_error",
                result="error", resource=resource,
                payload={
                    "row_number": err.source_row,
                    "column": err.column,
                    "value_repr": err.value_repr[:200],
                    "error_message": err.message[:200],
                },
            )

        return ProcessResult(
            entry.internal_name, "ok",
            rows_added=len(diff.inserts),
            rows_changed=len(diff.updates),
            rows_removed=len(diff.deletes),
            rows_error=len(all_errors),
            rows_quarantined=len(quarantined_rows),
            rows_pk_assigned=len(assigned_ids),
            etag=event.etag,
            row_errors=all_errors,
        )
