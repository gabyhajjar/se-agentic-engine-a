"""``queue:signals`` consumer (Lane L): the runtime half of playbooks #2 and #10.

The importer emits one stream entry per detected change after a successful
non-dry run (``se_engine.sync.importer``): ``{kind, deal_id, sav_id,
from_stage, to_stage, request_id, ts}`` with ``kind`` in ``new_deal`` /
``stage_change`` / ``closed_won``. This worker role reacts to two of them:

- ``closed_won`` → **Win-Story Harvester tee-up** (playbook #2): if no
  ``data.win_stories`` row exists for the deal and the ``wonstory_dm``
  cooldown is clear, DM the deal's SE a congratulation with the evidence
  counts already on file and the exact call to action
  ``Reply: **save win story for <deal_id>**``.
- ``new_deal`` → **Cold-Deal Triage** (playbook #10): deals whose SAV shows
  zero activities in 90 days AND zero other funnel/internal_funnel pipeline
  are "cold"; one grouped post per read batch goes to the governance space
  with the nearest community contacts per deal.

``stage_change`` (and unknown kinds) have no consumer-side reaction in v1.

SQL doctrine: these are code-owned, bound-parameter statements over
importer-produced fields (system role — no LLM or portal-authored identifiers
anywhere near them), the same doctrine as the rules engine's code-owned
``app.*`` SQL. Every ``data.*`` read is tolerant of missing/not-yet-live
tables (except-and-continue, like the rules engine's ``_rows``).

Reliability: consumer group ``signals`` (mkstream) on ``queue:signals``;
batch reads (``count=50 block=5000``) so one import run's signals arrive
together; handler exceptions are logged and the entry is ACKed anyway — one
bad signal never wedges the stream (no DLQ in v1: signals are ancillary
nudges, the sheet write they describe already happened). Kill switch
``features.signals_enabled`` is checked before each read exactly like the
chat consumer's pause — off means no read, entries wait. Fail-open: no
runtime client, or a broken settings store, means ON.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any

import structlog
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import text

from se_engine.sync.importer import SIGNALS_STREAM

log = structlog.get_logger(__name__)

SIGNALS_GROUP = "signals"
READ_COUNT = 50           # one import run's signals arrive as one batch
BLOCK_MS = 5000
PAUSE_RECHECK_SECONDS = 3.0
ACTIVITY_WINDOW_DAYS = 90  # cold test (a): no activities on the SAV in this window
MAX_CONTACTS = 3           # nearest-community contacts per cold deal

CTA_TEMPLATE = "Reply: **save win story for {deal_id}**"
TRIAGE_HEADING = "## 🧊 Cold-deal triage"

# Evidence counts listed in the won-deal DM: (label, code-owned SQL).
_EVIDENCE_COUNTS: tuple[tuple[str, str], ...] = (
    ("activities", "SELECT count(*) FROM data.activities WHERE deal_id = :d"),
    ("asset uses", "SELECT count(*) FROM data.asset_usage WHERE deal_id = :d"),
    ("vertical-pack pulls", "SELECT count(*) FROM data.pack_usage WHERE deal_id = :d"),
    ("partner motions", "SELECT count(*) FROM data.partner_motions WHERE deal_id = :d"),
)


def _fmt_usd(amount: Any) -> str | None:
    try:
        return f"${float(amount):,.0f}"
    except (TypeError, ValueError):
        return None


class SignalsConsumer:
    """Worker role: consume ``queue:signals``, tee up win stories, triage cold deals."""

    def __init__(
        self,
        session_factory: Any,
        redis: Any,
        audit: Any,
        runtime: Any = None,
        *,
        consumer_name: str = "worker",
        outgoing_stream: str = "queue:outgoing",
        outgoing_maxlen: int = 100_000,
    ) -> None:
        self.factory = session_factory
        self.redis = redis
        self.audit = audit
        self.runtime = runtime
        self.consumer_name = consumer_name
        self.outgoing_stream = outgoing_stream
        self.outgoing_maxlen = outgoing_maxlen
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    # ── lifecycle (same shape as the other worker roles) ──

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(
                name=SIGNALS_STREAM, groupname=SIGNALS_GROUP, id="0", mkstream=True
            )
        except Exception as e:
            if "BUSYGROUP" not in str(e):
                raise

    async def _loop(self) -> None:
        try:
            await self._ensure_group()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("signals_group_create_failed", error=str(e))
        while not self._stop.is_set():
            if not await self._enabled():
                # Paused: no read, no ACK — signals wait in the stream.
                log.debug("signals_consume_paused")
                try:
                    await asyncio.wait_for(
                        self._stop.wait(), timeout=PAUSE_RECHECK_SECONDS
                    )
                except TimeoutError:
                    pass
                continue
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except RedisTimeoutError:
                log.debug("xreadgroup_idle")
            except Exception as e:
                log.warning("signals_poll_failed", error=str(e))
                if "NOGROUP" in str(e):
                    try:
                        await self._ensure_group()
                    except Exception:
                        pass
                await asyncio.sleep(1.0)

    async def _enabled(self) -> bool:
        """``features.signals_enabled``, failing OPEN (true) on any error — a
        broken settings store must never silence the signal reactions."""
        if self.runtime is None:
            return True
        try:
            return bool(await self.runtime.get("features.signals_enabled"))
        except Exception:
            return True

    async def _setting(self, key: str, default: Any) -> Any:
        if self.runtime is None:
            return default
        try:
            return await self.runtime.get(key)
        except Exception:
            return default

    # ── one read pass ──

    async def poll_once(self) -> int:
        """One xreadgroup + handle + ACK pass. Returns entries processed."""
        resp = await self.redis.xreadgroup(
            groupname=SIGNALS_GROUP,
            consumername=f"{self.consumer_name}-0",
            streams={SIGNALS_STREAM: ">"},
            count=READ_COUNT,
            block=BLOCK_MS,
        )
        handled = 0
        for _stream, entries in resp or []:
            handled += await self._handle_batch(entries)
        return handled

    async def _handle_batch(self, entries: list[Any]) -> int:
        """Handle one read batch: closed_won per entry, new_deal grouped.

        Handler exceptions are logged, never raised — every entry in the
        batch is ACKed regardless, so one bad signal never wedges the stream.
        """
        ids: list[str] = []
        new_deals: list[dict[str, str]] = []
        for entry_id, raw_fields in entries:
            eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
            ids.append(eid)
            fields = {
                (k.decode() if isinstance(k, bytes) else k):
                (v.decode() if isinstance(v, bytes) else v)
                for k, v in raw_fields.items()
            }
            kind = fields.get("kind", "")
            # Receipt log: every consumed signal leaves a trace, so a
            # silently-skipped entry (empty deal_id, unknown kind) can be
            # reconstructed from the logs afterwards.
            log.info("signal_received", kind=kind or "?",
                     deal=fields.get("deal_id", ""), entry=eid)
            try:
                if kind == "closed_won":
                    await self._handle_closed_won(fields)
                elif kind == "new_deal":
                    new_deals.append(fields)
                # stage_change / unknown: no consumer-side reaction (v1).
            except Exception as e:
                log.exception("signal_handler_failed", kind=kind, error=str(e))
        if new_deals:
            try:
                await self._handle_new_deals(new_deals)
            except Exception as e:
                log.exception("signal_triage_failed", error=str(e))
        if ids:
            try:
                await self.redis.xack(SIGNALS_STREAM, SIGNALS_GROUP, *ids)
            except Exception as e:
                log.warning("signals_ack_failed", error=str(e))
        return len(ids)

    # ── playbook #2: win-story tee-up ──

    async def _handle_closed_won(self, fields: dict[str, str]) -> None:
        deal_id = (fields.get("deal_id") or "").strip()
        if not deal_id:
            log.info("signal_wonstory_no_deal_id")
            return
        request_id = fields.get("request_id") or "signals"

        # Anti-join win_stories on deal_id: already harvested → nothing to do.
        try:
            if await self._exists(
                "SELECT 1 FROM data.win_stories WHERE deal_id = :d LIMIT 1",
                {"d": deal_id},
            ):
                log.info("signal_wonstory_exists", deal=deal_id)
                return
        except Exception as e:
            # No win_stories table yet = no story on file; keep going.
            log.warning(
                "signal_wonstory_check_failed", deal=deal_id, error=str(e)[:160]
            )

        cooldown_h = int(await self._setting("rules.nudge_cooldown_hours", 24))
        if await self._in_cooldown("wonstory_dm", f"deal:{deal_id}", cooldown_h):
            log.info("signal_wonstory_cooldown", deal=deal_id)
            return

        funnel = await self._funnel_row(deal_id)
        se_email = (funnel or {}).get("se_email")
        if not se_email:
            log.info("signal_wonstory_no_owner", deal=deal_id)
            return

        counts = {
            label: await self._count(sql, {"d": deal_id})
            for label, sql in _EVIDENCE_COUNTS
        }
        markdown = self._won_markdown(deal_id, funnel or {}, counts)
        await self.redis.xadd(
            self.outgoing_stream,
            {"request_id": request_id, "to_person_email": se_email,
             "markdown": markdown,
             "ts": datetime.now(timezone.utc).isoformat()},
            maxlen=self.outgoing_maxlen, approximate=True,
        )
        # Only after a successful XADD does the cooldown get burned.
        await self._record_nudge("wonstory_dm", f"deal:{deal_id}")
        await self.audit.write(
            request_id=request_id, action="signal_dm", result="ok",
            resource=f"deal:{deal_id}",
            payload={"kind": "closed_won", "to": se_email, "evidence": counts},
        )
        log.info("signal_wonstory_dm_sent", deal=deal_id, to=se_email)

    @staticmethod
    def _won_markdown(
        deal_id: str, funnel: dict[str, Any], counts: dict[str, int]
    ) -> str:
        account = funnel.get("account_name") or deal_id
        opp = funnel.get("opportunity_name")
        bits = [deal_id] if opp else []
        usd = _fmt_usd(funnel.get("amount_usd"))
        if usd:
            bits.append(usd)
        suffix = f" ({', '.join(bits)})" if bits else ""
        parts = [
            f"## 🎉 Congrats — you won {account}!",
            f"**{opp or deal_id}**{suffix} just closed won.",
            "",
            "I can draft the win story from the evidence already on file:",
        ]
        parts.extend(f"- **{n}** {label}" for label, n in counts.items())
        parts.append("")
        parts.append(CTA_TEMPLATE.format(deal_id=deal_id))
        return "\n".join(parts)

    # ── playbook #10: cold-deal triage ──

    async def _handle_new_deals(self, entries: list[dict[str, str]]) -> None:
        request_id = entries[0].get("request_id") or "signals"
        cooldown_h = int(await self._setting("rules.nudge_cooldown_hours", 24))
        window_start = date.today() - timedelta(days=ACTIVITY_WINDOW_DAYS)

        cold: list[dict[str, str]] = []
        for f in entries:
            deal_id = (f.get("deal_id") or "").strip()
            sav_id = (f.get("sav_id") or "").strip()
            if not deal_id or not sav_id:
                continue
            if await self._in_cooldown("colddeal", f"deal:{deal_id}", cooldown_h):
                continue
            recent_activities = await self._count(
                "SELECT count(*) FROM data.activities "
                "WHERE sav_id = :s AND activity_date >= :c",
                {"s": sav_id, "c": window_start},
            )
            other_funnel = await self._count(
                "SELECT count(*) FROM data.funnel "
                "WHERE sav_id = :s AND deal_id <> :d",
                {"s": sav_id, "d": deal_id},
            )
            internal = await self._count(
                "SELECT count(*) FROM data.internal_funnel WHERE sav_id = :s",
                {"s": sav_id},
            )
            if recent_activities or other_funnel or internal:
                continue
            cold.append(f)
        if not cold:
            return

        space_id = str(
            await self._setting("notifications.governance_space_id", "") or ""
        )
        dm_enabled = bool(await self._setting("notifications.dm_enabled", False))
        if not space_id:
            # No delivery channel for the grouped post: skip without burning
            # the cooldown — the first configured scan must still fire (same
            # no-channel rule as the rules engine; dm_enabled has no per-owner
            # leg here, the triage post is space-only).
            log.info(
                "signals_triage_no_channel", cold=len(cold), dm_enabled=dm_enabled
            )
            return

        lines: list[str] = []
        deal_ids: list[str] = []
        for f in cold:
            deal_id = (f.get("deal_id") or "").strip()
            sav_id = (f.get("sav_id") or "").strip()
            funnel = await self._funnel_row(deal_id) or {}
            contacts = await self._nearest_members(sav_id, funnel.get("vertical"))
            name = funnel.get("account_name") or sav_id
            usd = _fmt_usd(funnel.get("amount_usd"))
            amount_part = f" ({usd})" if usd else ""
            who = (
                f"nearest contacts: {', '.join(contacts)}"
                if contacts else "no community coverage"
            )
            lines.append(f"- **{name}** — {deal_id}{amount_part} — {who}")
            deal_ids.append(deal_id)

        markdown = "\n".join(
            [
                TRIAGE_HEADING,
                f"_{len(cold)} new deal(s) arrived with no recent activity and "
                "no prior pipeline on the account._",
                *lines,
            ]
        )
        await self.redis.xadd(
            self.outgoing_stream,
            {"request_id": request_id, "to_room_id": space_id,
             "markdown": markdown,
             "ts": datetime.now(timezone.utc).isoformat()},
            maxlen=self.outgoing_maxlen, approximate=True,
        )
        # Cooldown per deal, only after the successful XADD.
        for deal_id in deal_ids:
            await self._record_nudge("colddeal", f"deal:{deal_id}")
        await self.audit.write(
            request_id=request_id, action="signal_triage", result="ok",
            resource=",".join(f"deal:{d}" for d in deal_ids),
            payload={"deals": deal_ids, "space_id": space_id},
        )
        log.info("signal_triage_posted", deals=deal_ids, space=space_id)

    async def _nearest_members(
        self, sav_id: str, vertical: Any
    ) -> list[str]:
        """Top-``MAX_CONTACTS`` community contacts as ``MBR-xxx (name)``:
        active members whose verticals cover the deal's vertical (when set),
        plus members already referenced by influence_events on the SAV."""
        out: list[str] = []
        seen: set[str] = set()

        def add(rows: list[dict[str, Any]]) -> None:
            for r in rows:
                mid = r.get("member_id")
                if mid is None or mid in seen:
                    continue
                seen.add(mid)
                name = r.get("full_name")
                out.append(f"{mid} ({name})" if name else str(mid))

        if vertical:
            add(await self._rows(
                "SELECT member_id, full_name FROM data.members "
                "WHERE active = true AND verticals LIKE :v "
                "ORDER BY member_id LIMIT 10",
                {"v": f"%{vertical}%"},
            ))
        add(await self._rows(
            "SELECT DISTINCT m.member_id, m.full_name FROM data.members m "
            "JOIN data.influence_events e ON e.member_id = m.member_id "
            "WHERE e.sav_id = :s ORDER BY m.member_id LIMIT 10",
            {"s": sav_id},
        ))
        return out[:MAX_CONTACTS]

    # ── DB helpers (code-owned bound-param SQL; missing tables tolerated) ──

    async def _exists(self, sql: str, params: dict[str, Any]) -> bool:
        async with self.factory() as db:
            res = await db.execute(text(sql), params)
            return res.first() is not None

    async def _count(self, sql: str, params: dict[str, Any]) -> int:
        """A cheap count; a missing/not-yet-live table reads as 0
        (except-and-continue, like the rules engine's ``_rows``)."""
        try:
            async with self.factory() as db:
                res = await db.execute(text(sql), params)
                return int(res.scalar() or 0)
        except Exception as e:
            log.debug("signals_count_failed", error=str(e)[:160])
            return 0

    async def _rows(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            async with self.factory() as db:
                res = await db.execute(text(sql), params)
                return [dict(m) for m in res.mappings().all()]
        except Exception as e:
            log.debug("signals_rows_failed", error=str(e)[:160])
            return []

    async def _funnel_row(self, deal_id: str) -> dict[str, Any] | None:
        try:
            async with self.factory() as db:
                res = await db.execute(
                    text(
                        "SELECT se_email, account_name, opportunity_name, "
                        "amount_usd, vertical "
                        "FROM data.funnel WHERE deal_id = :d LIMIT 1"
                    ),
                    {"d": deal_id},
                )
                row = res.mappings().first()
            return dict(row) if row is not None else None
        except Exception as e:
            # The just-imported row may not be ingested yet — degrade, don't die.
            log.warning("signals_funnel_lookup_failed", deal=deal_id,
                        error=str(e)[:160])
            return None

    async def _in_cooldown(self, rule: str, entity_key: str, hours: int) -> bool:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
        try:
            async with self.factory() as db:
                res = await db.execute(
                    text(
                        "SELECT 1 FROM app.nudge_log "
                        "WHERE rule = :r AND entity_key = :k AND sent_at > :cutoff"
                    ),
                    {"r": rule, "k": entity_key, "cutoff": cutoff},
                )
                return res.first() is not None
        except Exception as e:
            log.warning("signals_cooldown_check_failed", error=str(e)[:160])
            return False  # fail open: a duplicate nudge beats a silent one

    async def _record_nudge(self, rule: str, entity_key: str) -> None:
        """Same upsert as the rules engine (shared cooldown table)."""
        async with self.factory() as db:
            await db.execute(
                text(
                    "INSERT INTO app.nudge_log (rule, entity_key, sent_at) "
                    "VALUES (:r, :k, now()) "
                    "ON CONFLICT (rule, entity_key) DO UPDATE SET sent_at = now()"
                ),
                {"r": rule, "k": entity_key},
            )
            await db.commit()
