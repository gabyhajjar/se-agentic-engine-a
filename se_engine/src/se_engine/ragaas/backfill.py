"""Backfill / purge / drift-verify over the tenant ledger (P8-7 R2.4/R2.4a/R2.7).

All three walk the same two sets:

- **DB side** — the current pks of each flagged table (what SHOULD be
  published, given ``opt_in`` + ``row_filter``);
- **Ledger side** — the tenant's ``ragaas_ingest_status`` docids under our
  deterministic ``se-engine://<table>/`` prefixes (what the vendor has ever
  accepted; there is no vendor purge API, so delete-by-id sweeps ARE the
  purge — R0 finding).

``backfill_table`` enqueues reference events (never publishes inline — the
consumer owns pacing, the gate, and audit), covering both directions:
re-publish every current row AND delete every stray ledger doc. An opted-out
table backfills to pure deletion (invariant 4's bulk path).

``verify_tables`` is the ``ops/ragaas-verify`` core: PASS/FAIL per table in
the ``verify_matrix.sql`` tradition — a pipeline whose acks say "success"
while retrieval says "nothing" is exactly what this catches (R0 lesson).
"""

from __future__ import annotations

from typing import Any

import structlog

from . import loaders
from .client import RagaasClient
from .enqueue import enqueue_row_event
from .publisher import _row_matches
from .renderer import doc_id

log = structlog.get_logger(__name__)

_PREFIX = "se-engine://"


def _ledger_pks_for_table(ledger: list[Any], table: str) -> dict[str, str]:
    """docid → last status, for our deterministic ids of one table.

    The ledger is a JOURNAL, not an index inventory: each docid keeps its
    LAST action. Entries whose last action is ``delete`` are no longer in the
    index (verified live: deleted docs show action=delete) — excluded here so
    verify/backfill treat them as absent."""
    prefix = f"{_PREFIX}{table}/"
    out: dict[str, str] = {}
    for entry in ledger:
        def _get(name: str) -> str:
            v = getattr(entry, name, None)
            if v is None and isinstance(entry, dict):
                v = entry.get(name)
            return v or ""
        docid = _get("docid")
        if not docid or not docid.startswith(prefix):
            continue
        if _get("action") == "delete":
            out.pop(docid, None)
            continue
        out[docid] = _get("status")
    return out


async def backfill_table(
    session_factory: Any,
    redis: Any,
    client: RagaasClient,
    table: str,
    *,
    request_id: str,
) -> dict[str, Any]:
    """Enqueue a full reconcile for one flagged table. Returns counts."""
    spec = await loaders.load_spec(session_factory, table)
    if spec is None:
        return {"table": table, "error": "no flags row (or no live registry entry)"}

    db_pks = await loaders.iter_pks(session_factory, spec) if spec.opt_in else []
    try:
        ledger = await client.ingest_status()
    except Exception as e:
        log.warning("ragaas_backfill_ledger_failed", table=table, error=str(e)[:160])
        ledger = []
    ledger_docs = _ledger_pks_for_table(ledger, table)

    enqueued = 0
    # Direction 1: every current row (the consumer re-checks row_filter/gate).
    for pk in db_pks:
        if await enqueue_row_event(
            redis, session_factory, table=table, pk=pk, op="upsert",
            request_id=request_id,
        ):
            enqueued += 1
    # Direction 2: ledger docs with no current row (strays / opted-out purge).
    current_ids = {doc_id(table, pk) for pk in db_pks}
    strays = [d for d in ledger_docs if d not in current_ids]
    for docid in strays:
        pk = docid.removeprefix(f"{_PREFIX}{table}/")
        if await enqueue_row_event(
            redis, session_factory, table=table, pk=pk, op="delete",
            request_id=request_id,
        ):
            enqueued += 1

    await loaders.mark_synced(session_factory, table)
    return {
        "table": table,
        "opt_in": spec.opt_in,
        "db_rows": len(db_pks),
        "ledger_docs": len(ledger_docs),
        "stray_deletes": len(strays),
        "enqueued": enqueued,
    }


async def verify_tables(
    session_factory: Any, client: RagaasClient
) -> dict[str, Any]:
    """Drift check: DB pks vs ledger docids per flagged table.

    PASS per table when every expected row has a ledger entry with no error
    status and no strays exist. Final line mirrors verify_matrix.sql.
    """
    tables = await loaders.list_flagged_tables(session_factory)
    try:
        ledger = await client.ingest_status()
    except Exception as e:
        return {"result": "FAIL", "error": f"ledger unavailable: {e}"}

    report: list[dict[str, Any]] = []
    all_ok = True
    for table in tables:
        spec = await loaders.load_spec(session_factory, table)
        if spec is None:
            report.append({"table": table, "result": "FAIL",
                           "error": "flags row unreadable"})
            all_ok = False
            continue
        db_pks = await loaders.iter_pks(session_factory, spec) if spec.opt_in else []
        expected: set[str] = set()
        for pk in db_pks:
            row = await loaders.load_row(session_factory, spec, pk)
            if row is not None and _row_matches(spec, row):
                expected.add(doc_id(table, pk))
        ledger_docs = _ledger_pks_for_table(ledger, table)

        missing = sorted(expected - set(ledger_docs))
        strays = sorted(set(ledger_docs) - expected)
        errored = sorted(
            d for d, status in ledger_docs.items()
            if "error" in (status or "").lower()
        )
        ok = not missing and not strays and not errored
        all_ok = all_ok and ok
        report.append(
            {
                "table": table,
                "result": "PASS" if ok else "FAIL",
                "opt_in": spec.opt_in,
                "expected": len(expected),
                "in_ledger": len(ledger_docs),
                "missing": missing[:20],
                "strays": strays[:20],
                "errored": errored[:20],
            }
        )

    return {
        "result": "PASS" if all_ok else "FAIL",
        "line": (
            f"RAGAAS: ALL {len(tables)} TABLES IN SYNC"
            if all_ok
            else "RAGAAS: DRIFT DETECTED"
        ),
        "tables": report,
    }
