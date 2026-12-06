"""Rows whose chat change has not reached the workbook yet.

A chat write commits to PostgreSQL first and reaches the Excel file later,
through ``queue:writeback``. Until it does, the file's copy of that row is
stale: an ingest that trusted it would delete a row chat just added, undo a
chat update, or bring back a row chat deleted. So:

- every chat write marks its rows here BEFORE its database commit (a row that
  is visible in the database is therefore always already marked), and clears
  the marks again if the commit fails;
- the writeback consumer moves a row's mark to "recent" once the file has the
  change (the grace period covers an ingest that downloaded the file just
  before the write landed);
- the ingester leaves marked rows alone (``protected``).

Two sorted sets per table, scored by time:
  writeback:pending:<table>   one member per queued write ("<key>|<mark>"), set
                              before commit, removed when THAT write is done, so
                              a row with two writes queued stays protected until
                              both are done
  writeback:recent:<table>    "<key>": when its last writeback finished

A pending mark older than WRITEBACK_PENDING_MAX_AGE_SECONDS (a writeback lost
from a trimmed stream, or one that failed for good and was never replayed from
the DLQ) stops protecting its row and is logged: from then on the workbook's
copy wins again.

``enqueue_writeback`` is the only way to put an event on ``queue:writeback``
(tests/sync/test_pending.py fails on any other XADD to it): it carries the
row's key in a ``pk`` field, which the consumer needs to clear the mark.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import structlog

from se_engine import telemetry

log = structlog.get_logger(__name__)

WRITEBACK_STREAM = "queue:writeback"


def _seconds(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def pending_max_age() -> int:
    return _seconds("WRITEBACK_PENDING_MAX_AGE_SECONDS", 24 * 3600)


def recent_grace() -> int:
    # Must exceed the delay between a workbook write and that write showing in
    # the file the ingester downloads. 5 minutes is conservative; measure it.
    return _seconds("WRITEBACK_RECENT_GRACE_SECONDS", 300)


def _pending_key(table: str) -> str:
    return f"writeback:pending:{table}"


def _recent_key(table: str) -> str:
    return f"writeback:recent:{table}"


def _key(pk: Any) -> str:
    return str(pk)


def _member(pk: Any, mark: str) -> str:
    return f"{pk}|{mark}"


def _pk_of(member: Any) -> str:
    text = member.decode() if isinstance(member, bytes) else member
    return text.rpartition("|")[0] or text


async def mark_pending(redis: Any, table: str, pks: list[Any]) -> list[str]:
    """One mark per write; returns the marks, in the order of ``pks``. Each
    travels with its event (``enqueue_writeback(mark=...)``)."""
    marks = [uuid.uuid4().hex[:12] for _ in pks]
    members = {_member(pk, m): time.time() for pk, m in zip(pks, marks) if pk is not None}
    if members:
        await redis.zadd(_pending_key(table), members)
    return marks


async def clear_pending(redis: Any, table: str, pks: list[Any], marks: list[str]) -> None:
    """Undo ``mark_pending`` after a failed commit. Never raises: the caller is
    already handling the commit's own error."""
    members = [_member(pk, m) for pk, m in zip(pks, marks) if pk is not None]
    if not members:
        return
    try:
        await redis.zrem(_pending_key(table), *members)
    except Exception as e:  # noqa: BLE001
        log.warning("pending_clear_failed", table=table, error=str(e))


async def mark_written(redis: Any, table: str, pk: Any, mark: str | None) -> None:
    """This write reached the workbook: its mark goes; the row keeps any other
    write's mark, and the grace period protects it after the last one."""
    now = time.time()
    key = _pending_key(table)
    if mark:
        doomed = [_member(pk, mark)]
    else:  # an event queued without a mark: clear every mark of the row
        doomed = [m for m in await redis.zrange(key, 0, -1) if _pk_of(m) == _key(pk)]
    pipe = redis.pipeline(transaction=True)
    if doomed:
        pipe.zrem(key, *doomed)
    pipe.zadd(_recent_key(table), {_key(pk): now})
    pipe.zremrangebyscore(_recent_key(table), "-inf", now - 2 * recent_grace())
    await pipe.execute()


async def protected(redis: Any, table: str) -> dict[str, float]:
    """Rows the ingester must not touch: key -> when the mark was set or the
    write finished. Expired pending marks are removed here, and logged."""
    now = time.time()
    oldest = now - pending_max_age()
    expired = await redis.zrangebyscore(_pending_key(table), "-inf", f"({oldest}")
    if expired:
        await redis.zremrangebyscore(_pending_key(table), "-inf", f"({oldest}")
        log.warning(
            "pending_marks_expired",
            table=table,
            pks=[_pk_of(m) for m in expired][:20],
            count=len(expired),
        )
    out: dict[str, float] = {}
    for key, since in (
        (_pending_key(table), oldest),
        (_recent_key(table), now - recent_grace()),
    ):
        for member, score in await redis.zrangebyscore(key, since, "+inf", withscores=True):
            name = _pk_of(member)
            out[name] = max(out.get(name, 0.0), float(score))
    return out


async def enqueue_writeback(
    redis: Any,
    *,
    request_id: str,
    actor_email: str,
    table: str,
    op: str,
    row: dict[str, Any],
    pk: Any,
    maxlen: int,
    mark: str = "",
    ts: str | None = None,
) -> None:
    await redis.xadd(
        WRITEBACK_STREAM,
        telemetry.with_trace_context({
            "request_id": request_id,
            "actor_email": actor_email,
            "table": table,
            "op": op,
            "row": json.dumps(row, default=str),
            "pk": _key(pk),
            "mark": mark,
            "ts": ts or datetime.now(timezone.utc).isoformat(),
        }),
        maxlen=maxlen,
        approximate=True,
    )
