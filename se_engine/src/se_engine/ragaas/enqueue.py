"""``queue:ragaas`` producer side (P8-7 R2.3).

Every mutation path calls :func:`enqueue_row_event` post-commit (build-plan
invariant 2) with a REFERENCE — ``{request_id, ts, table, pk, op}`` — never a
rendered snapshot (invariant 1). ``op`` is advisory; the consumer re-reads
current state and decides publish vs delete.

Producers stay lean two ways:
- a TTL-cached set of tables that have an ``app.ragaas_flags`` row filters
  events at the source (35 tables ingest constantly; only flagged ones emit);
- enqueue failures are logged, never raised — a Redis blip must not break an
  ingest or a chat write. The drift checker (``ops/ragaas-verify``) is the
  backstop for anything missed.

Stream conventions per ``architecture/02-data-model.md``: producer-enforced
``XADD MAXLEN ~ REDIS_STREAM_RAGAAS_MAXLEN`` (default 10 000), consumer group
``ragaas_publisher``, DLQ ``dlq:queue:ragaas`` capped at 10 000.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any

import structlog
from sqlalchemy import text

from se_engine import telemetry

log = structlog.get_logger(__name__)

STREAM = "queue:ragaas"
GROUP = "ragaas_publisher"
DLQ_STREAM = "dlq:queue:ragaas"
DLQ_MAXLEN = 10_000

FLAGGED_TABLES_TTL_SECONDS = 60.0

_flagged_cache: tuple[float, frozenset[str]] | None = None


def _maxlen() -> int:
    return int(os.getenv("REDIS_STREAM_RAGAAS_MAXLEN", "10000"))


async def _flagged_tables(session_factory: Any) -> frozenset[str]:
    """Tables with ANY flags row (opted out included — their deletes must
    still propagate, invariant 4). 60s TTL, fail-CLOSED to the last-known set
    (an unreadable flags table must not spray events for 35 tenants)."""
    global _flagged_cache
    now = time.monotonic()
    if _flagged_cache is not None and now - _flagged_cache[0] < FLAGGED_TABLES_TTL_SECONDS:
        return _flagged_cache[1]
    try:
        async with session_factory() as db:
            rows = (
                await db.execute(text("SELECT table_name FROM app.ragaas_flags"))
            ).all()
        flagged = frozenset(r[0] for r in rows)
        _flagged_cache = (now, flagged)
        return flagged
    except Exception as e:
        log.warning("ragaas_flagged_tables_load_failed", error=str(e)[:160])
        return _flagged_cache[1] if _flagged_cache is not None else frozenset()


def reset_flagged_cache() -> None:
    """Test isolation."""
    global _flagged_cache
    _flagged_cache = None


async def enqueue_row_event(
    redis: Any,
    session_factory: Any,
    *,
    table: str,
    pk: Any,
    op: str,
    request_id: str,
) -> bool:
    """XADD one reference event if ``table`` carries a flags row.

    Returns True when an event was enqueued. Never raises.
    """
    try:
        if table not in await _flagged_tables(session_factory):
            return False
        await redis.xadd(
            STREAM,
            telemetry.with_trace_context({
                "request_id": request_id,
                "ts": datetime.now(timezone.utc).isoformat(),
                "table": table,
                "pk": str(pk),
                "op": op,
            }),
            maxlen=_maxlen(),
            approximate=True,
        )
        return True
    except Exception as e:
        log.warning(
            "ragaas_enqueue_failed", table=table, pk=str(pk), error=str(e)[:160]
        )
        return False
