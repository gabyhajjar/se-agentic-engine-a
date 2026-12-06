"""The ``InteractionsScanner`` (Lane N): six periodic playbook matcher legs.

A 9th supervised worker role that runs the cross-project interactions from
``architecture-portfolio/04-interaction-playbook.md`` that need a *scheduled
matcher* rather than a stream signal or a chat prompt. Six legs, run
sequentially each cycle, each fully isolated (a failing leg logs
``interactions_leg_failed`` and the cycle continues):

- ``handoff_annex``    (#5)  — requested handoffs get the risk annex DM: open
  TAC cases on the SAV, vertical-pack operational notes, prevention patterns
  matching those cases' categories, and partner-gap flags via the
  ``partners.partner_name`` → ``funnel.partner_names`` bridge.
- ``insight_dispatch`` (#7)  — curated insights fan out to the SEs owning
  matching open pipeline (funnel + internal_funnel + funnel_creation by
  vertical), capped at the top ``INSIGHT_FANOUT_CAP`` (owner, SAV) pairs by
  deal value; ONE DM per owner grouping their accounts.
- ``gap_matchmaker``   (#9)  — open technical_skills partner gaps with no
  linked session get closure options: planned enablement sessions (topic or
  linked-asset be_tags overlap), live learning paths, and mentor members.
- ``expansion_radar``  (#12) — the multi-table anti-join in code: accepted
  cx_to_renewal handoffs / completed cx_engagements whose SAV has ZERO open
  pipeline anywhere get expansion hypotheses (use-case cards + win stories).
- ``deal_guard``       (#13) — the two-hop name bridge in code: open partner
  gaps × late-stage deals naming that partner with be_tags overlap, ranked by
  dollars at risk; DM the deal SE and the PAM.
- ``booth_gate``       (#8+#11) — events inside a 45-day window: T-14 DMs the
  owners of not-ready featured assets (cc the event SE), T-7 posts the still-
  red list to the space; plus the invite autopilot — candidate invites drafted
  from commit/late-stage funnel, aging ideas, matching members, and
  unconverted prior captures, TAC-riskflagged, STASHED to Redis (the batch
  draft-insert contract another lane consumes), and announced with ONE space
  review post.

Lifecycle is the rules engine's: ``start``/``stop``/``_loop`` with an initial
5s sleep and the interval re-read every cycle from
``interactions.scan_interval_seconds``. ``features.interactions_enabled`` is
the master kill switch checked before each cycle; each leg additionally checks
``interactions.<leg>.enabled``. All switches fail OPEN. The worker endpoint
``POST /internal/interactions/scan-now`` runs legs through :meth:`run_legs`,
which ignores both switch tiers (explicit human intent).

Cooldowns go through ``app.nudge_log`` exactly like ``sync.signals`` (shared
table with the rules engine; burned only after a successful XADD). Deliveries
are ``queue:outgoing`` entries — DM ``to_person_email`` / space ``to_room_id``
from ``notifications.governance_space_id`` — and the no-channel rule (skip
without burning the cooldown) applies to EVERY space post; DMs need no channel
check. One ``audit.events`` row per delivered message
(``action="interaction_<leg>"`` with the matched ids in the payload).

SQL doctrine: code-owned, bound-parameter ``text()`` statements over
``data.*``/``app.*`` (system role — no LLM or portal-authored identifiers),
and every ``data.*`` read tolerates missing/not-yet-live tables by returning
zero rows (the ``_rows`` doctrine, same as ``sync.signals``).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

import structlog
from sqlalchemy import text

log = structlog.get_logger(__name__)

# Leg keys — settings (interactions.<leg>.enabled), audit (interaction_<leg>),
# and the scan-now endpoint's request/response all use these names.
LEGS: tuple[str, ...] = (
    "handoff_annex",
    "insight_dispatch",
    "gap_matchmaker",
    "expansion_radar",
    "deal_guard",
    "booth_gate",
)

MULTI_DELIMITER = ";"          # the dictionary's multi_value cell delimiter
OPEN_STAGES_SQL = "('5_closed_won', '6_closed_lost')"  # NOT IN → open pipeline
LATE_STAGES_SQL = "('3_proposal', '4_negotiation')"
INSIGHT_FANOUT_CAP = 5         # top (owner, sav) pairs per insight, by value
EVENT_WINDOW_DAYS = 45         # invite autopilot's forward-looking window
BOOTH_DM_DAYS = 14             # T-14: DM the red assets' owners
BOOTH_SPACE_DAYS = 7           # T-7: still-red list escalates to the space
INVITE_ROW_CAP = 40            # drafted event_invites rows per event
INVITE_STASH_TTL_SECONDS = 7 * 24 * 3600
PACK_NOTE_CHARS = 200          # vertical-pack operational_notes excerpt


@dataclass
class LegReport:
    """Per-leg scan counts: matched candidates, messages delivered, and
    candidates suppressed by an ``app.nudge_log`` cooldown."""

    candidates: int = 0
    delivered: int = 0
    suppressed: int = 0
    # Direct messages not sent because notifications.dm_enabled is off (they
    # stay due: no cooldown burned).
    dm_off: int = 0


def _tokens(value: Any) -> list[str]:
    """Split a dictionary multi_value cell ('a; b; c') into clean tokens."""
    if not value:
        return []
    return [t.strip() for t in str(value).split(MULTI_DELIMITER) if t.strip()]


def _overlap(a: Any, b: Any) -> bool:
    """Token LIKE both ways: any token of one side is a substring of a token
    of the other (case-insensitive) — the code half of the dictionary's
    'queried with LIKE' multi_value convention."""
    ta = [t.lower() for t in _tokens(a)]
    tb = [t.lower() for t in _tokens(b)]
    return any(x in y or y in x for x in ta for y in tb)


def _as_date(value: Any) -> date:
    """DATE columns may arrive as ``date`` or ``datetime`` (driver dependent)."""
    if isinstance(value, datetime):
        return value.date()
    return value


def _fmt_usd(amount: Any) -> str | None:
    try:
        return f"${float(amount):,.0f}"
    except (TypeError, ValueError):
        return None


def _amount(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class InteractionsScanner:
    """Worker role: run the six playbook matcher legs on a runtime interval."""

    def __init__(
        self,
        session_factory: Any,
        redis: Any,
        audit: Any,
        runtime: Any = None,
        *,
        outgoing_stream: str = "queue:outgoing",
        outgoing_maxlen: int = 100_000,
    ) -> None:
        self.factory = session_factory
        self.redis = redis
        self.audit = audit
        self.runtime = runtime
        self.outgoing_stream = outgoing_stream
        self.outgoing_maxlen = outgoing_maxlen
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    # ── lifecycle (same shape as the rules engine) ──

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

    async def _loop(self) -> None:
        await asyncio.sleep(5.0)  # let dependencies come up
        while not self._stop.is_set():
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("interactions_scan_unhandled", error=str(e))
            interval = float(
                await self._setting("interactions.scan_interval_seconds", 600)
            )
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except TimeoutError:
                continue

    async def _setting(self, key: str, default: Any) -> Any:
        if self.runtime is None:
            return default
        try:
            return await self.runtime.get(key)
        except Exception:
            return default

    # ── one scan ──

    async def scan_once(
        self, request_id: str = "interactions-scan"
    ) -> dict[str, dict[str, int]]:
        """One scheduled cycle: master switch, then every enabled leg."""
        if not bool(await self._setting("features.interactions_enabled", True)):
            log.info("interactions_scan_skipped_disabled")
            return {}
        report: dict[str, dict[str, int]] = {}
        for leg in LEGS:
            if not bool(await self._setting(f"interactions.{leg}.enabled", True)):
                log.info("interactions_leg_skipped_disabled", leg=leg)
                continue
            report[leg] = asdict(await self._run_leg(leg, request_id))
        log.info("interactions_scan_done", report=report)
        return report

    async def run_legs(
        self,
        legs: tuple[str, ...] | list[str] | None = None,
        request_id: str = "interactions-scan-now",
    ) -> dict[str, dict[str, int]]:
        """Run the named legs (default: all) NOW, ignoring the master and
        per-leg kill switches — the /internal/interactions/scan-now contract
        (explicit human intent overrides the pause)."""
        return {
            leg: asdict(await self._run_leg(leg, request_id))
            for leg in (legs or LEGS)
        }

    async def _run_leg(self, leg: str, request_id: str) -> LegReport:
        """One leg, fully isolated: an exception is logged, never raised."""
        handler = getattr(self, f"_leg_{leg}")
        self._dm_off = 0
        try:
            report = await handler(request_id)
            report.dm_off = self._dm_off
            return report
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("interactions_leg_failed", leg=leg, error=str(e))
            return LegReport()

    # ── leg 1 (#5): handoff annex ──

    async def _leg_handoff_annex(self, request_id: str) -> LegReport:
        report = LegReport()
        cooldown_h = await self._cooldown_hours()
        handoffs = await self._rows(
            "SELECT handoff_id, requested_date, sav_id, account_name, deal_id, "
            "from_owner_email, to_owner_email FROM data.handoffs "
            "WHERE status = 'requested' ORDER BY handoff_id",
            {},
        )
        for h in handoffs:
            report.candidates += 1
            hid = h.get("handoff_id")
            key = f"handoff:{hid}"
            if await self._in_cooldown("handoffannex", key, cooldown_h):
                report.suppressed += 1
                continue
            to_email = h.get("to_owner_email")
            if not to_email:
                log.info("interactions_handoff_no_owner", handoff=hid)
                continue

            cases = await self._rows(
                "SELECT case_id, severity, title, category FROM data.tac_cases "
                "WHERE sav_id = :s AND status NOT IN ('resolved', 'closed') "
                "ORDER BY severity, case_id LIMIT 3",
                {"s": h.get("sav_id")},
            )

            funnel: dict[str, Any] = {}
            pack: dict[str, Any] = {}
            deal_id = str(h.get("deal_id") or "").strip()
            if deal_id:
                rows = await self._rows(
                    "SELECT vertical, partner_names FROM data.funnel "
                    "WHERE deal_id = :d LIMIT 1",
                    {"d": deal_id},
                )
                funnel = rows[0] if rows else {}
                if funnel.get("vertical"):
                    packs = await self._rows(
                        "SELECT pack_id, operational_notes FROM data.vertical_packs "
                        "WHERE status = 'live' AND vertical = :v "
                        "AND operational_notes IS NOT NULL "
                        "ORDER BY pack_id LIMIT 1",
                        {"v": funnel["vertical"]},
                    )
                    pack = packs[0] if packs else {}

            # Prevention patterns for the annex: retrieval-first when the
            # RAGaaS search flag is on (P8-7 R3.5 — semantic match over
            # symptom phrasing the category filter can't see), with the
            # original LIKE/category lookup as the standing fallback until
            # R5.5 sign-off removes it.
            patterns: list[dict[str, Any]] = []
            if cases:
                patterns = await self._patterns_via_retrieval(cases)
            if not patterns:
                for cat in sorted({c["category"] for c in cases if c.get("category")}):
                    for p in await self._rows(
                        "SELECT pattern_id, title FROM data.prevention_patterns "
                        "WHERE category = :c ORDER BY pattern_id LIMIT 2",
                        {"c": cat},
                    ):
                        if p["pattern_id"] not in {x["pattern_id"] for x in patterns}:
                            patterns.append(p)
            patterns = patterns[:2]

            # Partner flags: funnel.partner_names → partners.partner_name →
            # open/in-progress partner_gaps (the two-table name bridge).
            gap_flags: list[tuple[str, dict[str, Any]]] = []
            for pname in _tokens(funnel.get("partner_names")):
                for pr in await self._rows(
                    "SELECT partner_id, partner_name, pam_email FROM data.partners "
                    "WHERE partner_name = :n LIMIT 1",
                    {"n": pname},
                ):
                    for g in await self._rows(
                        "SELECT gap_id, gap_type, description FROM data.partner_gaps "
                        "WHERE partner_id = :p AND status IN ('open', 'in_progress') "
                        "ORDER BY gap_id LIMIT 3",
                        {"p": pr["partner_id"]},
                    ):
                        gap_flags.append((str(pr.get("partner_name") or pname), g))

            parts = [
                f"## 📎 Handoff annex — {h.get('account_name') or h.get('sav_id')}",
                f"_Requested by {h.get('from_owner_email')} "
                f"on {h.get('requested_date')}._",
            ]
            if cases:
                parts.append("**Open TAC cases on this SAV**")
                parts.extend(
                    f"- **{c['case_id']}** ({c.get('severity')}) — {c.get('title')}"
                    for c in cases
                )
            if pack.get("operational_notes"):
                parts.append("**Vertical pack notes**")
                parts.append(
                    f"- {str(pack['operational_notes'])[:PACK_NOTE_CHARS]}"
                )
            if patterns:
                parts.append("**Prevention patterns**")
                parts.extend(
                    f"- #{p['pattern_id']} {p.get('title')}" for p in patterns
                )
            if gap_flags:
                parts.append("**Partner flags**")
                parts.extend(
                    f"- ⚠ {pname}: open {g.get('gap_type')} gap "
                    f"#{g['gap_id']} — {g.get('description')}"
                    for pname, g in gap_flags
                )
            parts.append("")
            parts.append(
                f"Reply: **accept handoff {hid}** "
                f"or **reject handoff {hid}: <reason>**"
            )

            if not await self._dm(to_email, "\n".join(parts), request_id):
                continue
            await self._record_nudge("handoffannex", key)
            await self.audit.write(
                request_id=request_id, action="interaction_handoff_annex",
                result="ok", resource=key,
                payload={
                    "to": to_email, "sav_id": h.get("sav_id"),
                    "deal_id": deal_id or None,
                    "tac_cases": [c["case_id"] for c in cases],
                    "pack_id": pack.get("pack_id"),
                    "patterns": [p["pattern_id"] for p in patterns],
                    "gaps": [g["gap_id"] for _n, g in gap_flags],
                },
            )
            report.delivered += 1
        return report

    # ── leg 2 (#7): insight dispatch ──

    async def _leg_insight_dispatch(self, request_id: str) -> LegReport:
        report = LegReport()
        cooldown_h = await self._cooldown_hours()
        insights = await self._rows(
            "SELECT insight_id, verticals, so_what FROM data.insights "
            "WHERE status = 'curated' ORDER BY insight_id",
            {},
        )
        for ins in insights:
            iid = ins.get("insight_id")
            # (owner, sav) targets from the three pipeline tiers, vertical
            # LIKE-matched per insight token; dedup keeps the biggest amount.
            best: dict[tuple[str, str], dict[str, Any]] = {}
            for tok in _tokens(ins.get("verticals")):
                like = f"%{tok}%"
                matched = [
                    (r.get("se_email"), r, r.get("amount_usd"))
                    for r in await self._rows(
                        "SELECT se_email, sav_id, account_name, amount_usd "
                        "FROM data.funnel WHERE vertical LIKE :v "
                        f"AND stage NOT IN {OPEN_STAGES_SQL}",
                        {"v": like},
                    )
                ] + [
                    (r.get("se_email"), r, r.get("est_amount_usd"))
                    for r in await self._rows(
                        "SELECT se_email, sav_id, account_name, est_amount_usd "
                        "FROM data.internal_funnel "
                        "WHERE status = 'active' AND vertical LIKE :v",
                        {"v": like},
                    )
                ] + [
                    (r.get("owner_se_email"), r, r.get("est_value_usd"))
                    for r in await self._rows(
                        "SELECT owner_se_email, sav_id, account_name, est_value_usd "
                        "FROM data.funnel_creation "
                        "WHERE status IN ('idea', 'qualifying') AND vertical LIKE :v",
                        {"v": like},
                    )
                ]
                for owner, row, amount in matched:
                    sav = row.get("sav_id")
                    if not owner or not sav:
                        continue
                    pair = (str(owner), str(sav))
                    if pair not in best or _amount(amount) > best[pair]["amount"]:
                        best[pair] = {
                            "account_name": row.get("account_name") or sav,
                            "amount": _amount(amount),
                        }
            # Fan-out cap: top pairs by value so a broad-vertical insight
            # doesn't DM half the team.
            top = sorted(
                best.items(), key=lambda kv: (-kv[1]["amount"], kv[0])
            )[:INSIGHT_FANOUT_CAP]
            report.candidates += len(top)

            by_owner: dict[str, list[tuple[str, dict[str, Any]]]] = {}
            for (owner, sav), info in top:
                if await self._in_cooldown(
                    "insightplay", f"insight:{iid}:{sav}", cooldown_h
                ):
                    report.suppressed += 1
                    continue
                by_owner.setdefault(owner, []).append((sav, info))

            for owner, items in by_owner.items():
                parts = [
                    "## 📰 Insight for your accounts",
                    str(ins.get("so_what") or ""),
                ]
                for sav, info in items:
                    usd = _fmt_usd(info["amount"]) if info["amount"] else None
                    tail = f" ({sav}, {usd})" if usd else f" ({sav})"
                    parts.append(f"- **{info['account_name']}**{tail}")
                first_sav = items[0][0]
                parts.append("")
                parts.append(
                    f"Reply: **new idea from insight {iid} for {first_sav}** "
                    "— or log an outreach with **log activity**."
                )
                if not await self._dm(owner, "\n".join(parts), request_id):
                    continue
                for sav, _info in items:
                    await self._record_nudge("insightplay", f"insight:{iid}:{sav}")
                await self.audit.write(
                    request_id=request_id, action="interaction_insight_dispatch",
                    result="ok", resource=f"insight:{iid}",
                    payload={
                        "insight_id": iid, "to": owner,
                        "sav_ids": [sav for sav, _i in items],
                    },
                )
                report.delivered += 1
        return report

    # ── leg 3 (#9): gap-closure matchmaker ──

    async def _leg_gap_matchmaker(self, request_id: str) -> LegReport:
        report = LegReport()
        cooldown_h = await self._cooldown_hours()
        gaps = await self._rows(
            "SELECT gap_id, partner_id, be_tags, description, owner_email "
            "FROM data.partner_gaps WHERE gap_type = 'technical_skills' "
            "AND status IN ('open', 'in_progress') AND linked_session_id IS NULL "
            "ORDER BY gap_id",
            {},
        )
        if not gaps:
            return report
        planned = await self._rows(
            "SELECT session_id, session_date, topic, asset_id "
            "FROM data.enablement_sessions WHERE status = 'planned' "
            "ORDER BY session_date, session_id LIMIT 50",
            {},
        )
        for gap in gaps:
            report.candidates += 1
            gid = gap.get("gap_id")
            key = f"gap:{gid}"
            if await self._in_cooldown("gapmatch", key, cooldown_h):
                report.suppressed += 1
                continue
            gap_tokens = _tokens(gap.get("be_tags"))

            sessions: list[dict[str, Any]] = []
            for s in planned:
                topic = str(s.get("topic") or "").lower()
                hit = any(t.lower() in topic for t in gap_tokens)
                if not hit and s.get("asset_id"):
                    # Session tags resolve via asset_id → assets.be_tags
                    # (enablement_sessions has no be_tags column).
                    rows = await self._rows(
                        "SELECT be_tags FROM data.assets "
                        "WHERE asset_id = :a LIMIT 1",
                        {"a": s["asset_id"]},
                    )
                    hit = bool(rows) and _overlap(
                        rows[0].get("be_tags"), gap.get("be_tags")
                    )
                if hit:
                    sessions.append(s)
                if len(sessions) >= 2:
                    break

            paths: list[dict[str, Any]] = []
            for tok in gap_tokens:
                for p in await self._rows(
                    "SELECT path_id, title FROM data.learning_paths "
                    "WHERE status = 'live' AND be_tag = :t "
                    "ORDER BY path_id LIMIT 2",
                    {"t": tok},
                ):
                    if p["path_id"] not in {x["path_id"] for x in paths}:
                        paths.append(p)
            paths = paths[:2]

            mentors = [
                m
                for m in await self._rows(
                    "SELECT member_id, full_name, skills_be_tags FROM data.members "
                    "WHERE partner_id = :p "
                    "OR member_type IN ('certified_expert', 'champion') "
                    "ORDER BY member_id LIMIT 50",
                    {"p": gap.get("partner_id")},
                )
                if _overlap(m.get("skills_be_tags"), gap.get("be_tags"))
            ][:2]

            if not sessions and not paths and not mentors:
                log.info("interactions_gap_no_options", gap=gid)
                continue

            parts = [
                f"## 🧩 Gap-closure options — {gap.get('partner_id')}",
                f"_Gap #{gid}: {gap.get('description')}_",
            ]
            if sessions:
                parts.append("**Planned sessions**")
                parts.extend(
                    f"- Session {s['session_id']} — {s.get('topic')} "
                    f"({s.get('session_date')})"
                    for s in sessions
                )
            if paths:
                parts.append("**Learning paths**")
                parts.extend(f"- Path {p['path_id']} — {p.get('title')}" for p in paths)
            if mentors:
                parts.append("**Mentors**")
                parts.extend(
                    f"- {m['member_id']} ({m.get('full_name')})" for m in mentors
                )
            if sessions:
                parts.append("")
                parts.append(
                    f"Reply: **link gap {gid} to session "
                    f"{sessions[0]['session_id']}**"
                )
            markdown = "\n".join(parts)

            payload = {
                "gap_id": gid, "partner_id": gap.get("partner_id"),
                "sessions": [s["session_id"] for s in sessions],
                "paths": [p["path_id"] for p in paths],
                "mentors": [m["member_id"] for m in mentors],
            }
            recipients = [gap.get("owner_email")]
            pam_rows = await self._rows(
                "SELECT pam_email FROM data.partners WHERE partner_id = :p LIMIT 1",
                {"p": gap.get("partner_id")},
            )
            pam = pam_rows[0].get("pam_email") if pam_rows else None
            if pam and pam not in recipients:
                recipients.append(pam)  # cc: second DM to the PAM

            sent = False
            for to in recipients:
                if not to:
                    continue
                if not await self._dm(to, markdown, request_id):
                    continue
                await self.audit.write(
                    request_id=request_id, action="interaction_gap_matchmaker",
                    result="ok", resource=key, payload={**payload, "to": to},
                )
                report.delivered += 1
                sent = True
            if sent:
                await self._record_nudge("gapmatch", key)
        return report

    # ── leg 4 (#12): expansion radar ──

    async def _leg_expansion_radar(self, request_id: str) -> LegReport:
        report = LegReport()
        # A re-nudge on the same quiet account within the standard window is
        # spam — delivery-to-expand moves on account timescales, so this leg
        # respects a LONG cooldown: 4× rules.nudge_cooldown_hours.
        cooldown_h = await self._cooldown_hours() * 4
        sources: dict[str, dict[str, Any]] = {}
        for h in await self._rows(
            "SELECT sav_id, account_name, from_owner_email FROM data.handoffs "
            "WHERE status = 'accepted' AND handoff_type = 'cx_to_renewal' "
            "ORDER BY handoff_id",
            {},
        ):
            if h.get("sav_id"):
                sources.setdefault(
                    str(h["sav_id"]),
                    {
                        "account_name": h.get("account_name"),
                        "owner": h.get("from_owner_email"),
                    },
                )
        for e in await self._rows(
            "SELECT sav_id, account_name, owner_am_email, owner_se_email "
            "FROM data.cx_engagements WHERE status = 'completed' "
            "ORDER BY engagement_id",
            {},
        ):
            if e.get("sav_id"):
                sources.setdefault(
                    str(e["sav_id"]),
                    {
                        "account_name": e.get("account_name"),
                        # AM first, SE fallback.
                        "owner": e.get("owner_am_email") or e.get("owner_se_email"),
                    },
                )

        for sav_id, src in sorted(sources.items()):
            report.candidates += 1
            key = f"sav:{sav_id}"
            if await self._in_cooldown("expradar", key, cooldown_h):
                report.suppressed += 1
                continue
            # Cold iff zero open pipeline in ALL three tiers (the anti-join).
            open_funnel = await self._count(
                "SELECT count(*) FROM data.funnel WHERE sav_id = :s "
                f"AND stage NOT IN {OPEN_STAGES_SQL}",
                {"s": sav_id},
            )
            open_internal = await self._count(
                "SELECT count(*) FROM data.internal_funnel "
                "WHERE sav_id = :s AND status = 'active'",
                {"s": sav_id},
            )
            open_ideas = await self._count(
                "SELECT count(*) FROM data.funnel_creation "
                "WHERE sav_id = :s AND status IN ('idea', 'qualifying')",
                {"s": sav_id},
            )
            if open_funnel or open_internal or open_ideas:
                continue
            owner = src.get("owner")
            if not owner:
                log.info("interactions_expradar_no_owner", sav=sav_id)
                continue

            vert_rows = await self._rows(
                "SELECT vertical FROM data.funnel "
                "WHERE sav_id = :s AND vertical IS NOT NULL LIMIT 1",
                {"s": sav_id},
            )
            vertical = vert_rows[0].get("vertical") if vert_rows else None
            if vertical:
                cards = await self._rows(
                    "SELECT card_id, use_case, reference_sav_id "
                    "FROM data.use_case_cards WHERE vertical = :v "
                    "ORDER BY card_id LIMIT 2",
                    {"v": vertical},
                )
                wins = await self._rows(
                    "SELECT win_id, account_name, strategy_summary "
                    "FROM data.win_stories WHERE vertical = :v "
                    "ORDER BY win_id DESC LIMIT 1",
                    {"v": vertical},
                )
            else:  # no vertical on file: skip the vertical filter
                cards = await self._rows(
                    "SELECT card_id, use_case, reference_sav_id "
                    "FROM data.use_case_cards ORDER BY card_id LIMIT 2",
                    {},
                )
                wins = []

            account = src.get("account_name") or sav_id
            parts = [
                f"## 🌱 Expansion radar — {account}",
                "_Delivery wrapped, no open pipeline on this account._",
            ]
            if cards:
                parts.append("**Use-case hypotheses**")
                for c in cards:
                    ref = (
                        f" (proven at {c['reference_sav_id']})"
                        if c.get("reference_sav_id") else ""
                    )
                    parts.append(f"- Card {c['card_id']} — {c.get('use_case')}{ref}")
            if wins:
                w = wins[0]
                parts.append("**Recent win in this vertical**")
                parts.append(
                    f"- Win {w['win_id']} at {w.get('account_name')} — "
                    f"{w.get('strategy_summary')}"
                )
            parts.append("")
            parts.append(f"Reply: **new creation idea for {sav_id}**")

            if not await self._dm(owner, "\n".join(parts), request_id):
                continue
            await self._record_nudge("expradar", key)
            await self.audit.write(
                request_id=request_id, action="interaction_expansion_radar",
                result="ok", resource=key,
                payload={
                    "sav_id": sav_id, "to": owner,
                    "cards": [c["card_id"] for c in cards],
                    "wins": [w["win_id"] for w in wins],
                },
            )
            report.delivered += 1
        return report

    # ── leg 5 (#13): gap-exposed deal guard ──

    async def _leg_deal_guard(self, request_id: str) -> LegReport:
        report = LegReport()
        cooldown_h = await self._cooldown_hours()
        gaps = await self._rows(
            "SELECT gap_id, partner_id, gap_type, be_tags, description "
            "FROM data.partner_gaps WHERE status IN ('open', 'in_progress') "
            "ORDER BY gap_id",
            {},
        )
        findings: list[dict[str, Any]] = []
        for gap in gaps:
            pr_rows = await self._rows(
                "SELECT partner_name, pam_email FROM data.partners "
                "WHERE partner_id = :p LIMIT 1",
                {"p": gap.get("partner_id")},
            )
            if not pr_rows or not pr_rows[0].get("partner_name"):
                continue
            partner_name = str(pr_rows[0]["partner_name"])
            pam = pr_rows[0].get("pam_email")
            like = f"%{partner_name}%"
            deals = [
                {**r, "deal_id": r.get("deal_id"), "amount": r.get("amount_usd")}
                for r in await self._rows(
                    "SELECT deal_id, sav_id, account_name, stage, amount_usd, "
                    "be_tags, se_email FROM data.funnel "
                    f"WHERE stage IN {LATE_STAGES_SQL} AND partner_names LIKE :n",
                    {"n": like},
                )
            ] + [
                {**r, "deal_id": r.get("internal_deal_id"),
                 "amount": r.get("est_amount_usd")}
                for r in await self._rows(
                    "SELECT internal_deal_id, sav_id, account_name, stage, "
                    "est_amount_usd, be_tags, se_email FROM data.internal_funnel "
                    "WHERE status = 'active' "
                    f"AND stage IN {LATE_STAGES_SQL} AND partner_names LIKE :n",
                    {"n": like},
                )
            ]
            for deal in deals:
                # Gap-with-no-tags is a blanket flag (treat as overlapping).
                if _tokens(gap.get("be_tags")) and not _overlap(
                    gap.get("be_tags"), deal.get("be_tags")
                ):
                    continue
                findings.append(
                    {"gap": gap, "deal": deal, "partner_name": partner_name,
                     "pam": pam}
                )

        # Rank by pipeline dollars at risk.
        findings.sort(key=lambda f: -_amount(f["deal"].get("amount")))
        for f in findings:
            report.candidates += 1
            gid = f["gap"]["gap_id"]
            did = f["deal"]["deal_id"]
            key = f"gap:{gid}:deal:{did}"
            if await self._in_cooldown("dealguard", key, cooldown_h):
                report.suppressed += 1
                continue
            deal = f["deal"]
            usd = _fmt_usd(deal.get("amount")) or "$?"
            parts = [
                "## ⚠️ Partner gap on a live deal",
                f"**{deal.get('account_name')}** — {did} "
                f"({usd}, {deal.get('stage')})",
                f"⚠ {f['partner_name']}: open {f['gap'].get('gap_type')} gap "
                f"#{gid} — {f['gap'].get('description')}",
                "",
                f"**book enablement for gap {gid}** · "
                f"**swap partner on {did}** · "
                f"**accept risk on gap {gid}**",
            ]
            markdown = "\n".join(parts)
            payload = {
                "gap_id": gid, "deal_id": did, "sav_id": deal.get("sav_id"),
                "partner_id": f["gap"].get("partner_id"),
                "amount_usd": deal.get("amount"),
            }
            recipients = [deal.get("se_email")]
            if f["pam"] and f["pam"] not in recipients:
                recipients.append(f["pam"])  # second DM to the PAM
            sent = False
            for to in recipients:
                if not to:
                    continue
                if not await self._dm(to, markdown, request_id):
                    continue
                await self.audit.write(
                    request_id=request_id, action="interaction_deal_guard",
                    result="ok", resource=key, payload={**payload, "to": to},
                )
                report.delivered += 1
                sent = True
            if sent:
                await self._record_nudge("dealguard", key)
        return report

    # ── leg 6 (#8 + #11): booth gate + invite autopilot ──

    async def _leg_booth_gate(self, request_id: str) -> LegReport:
        report = LegReport()
        cooldown_h = await self._cooldown_hours()
        today = date.today()
        events = await self._rows(
            "SELECT event_id, event_name, start_date, owner_se_email, "
            "featured_asset_ids, target_verticals FROM data.events "
            "WHERE status IN ('planned', 'confirmed') "
            "AND start_date >= :today AND start_date <= :horizon "
            "ORDER BY start_date, event_id",
            {"today": today, "horizon": today + timedelta(days=EVENT_WINDOW_DAYS)},
        )
        for ev in events:
            eid = ev.get("event_id")
            start = _as_date(ev.get("start_date"))
            days_to = (start - today).days if start else None

            # (a) T-14 / T-7 readiness gate over the featured assets.
            red: list[dict[str, Any]] = []
            if days_to is not None and days_to <= BOOTH_DM_DAYS:
                for aid in _tokens(ev.get("featured_asset_ids")):
                    rows = await self._rows(
                        "SELECT asset_id, title, readiness, owner_email "
                        "FROM data.assets WHERE asset_id = :a LIMIT 1",
                        {"a": aid},
                    )
                    if rows and rows[0].get("readiness") != "ready":
                        red.append(rows[0])
            for asset in red:
                report.candidates += 1
                aid = asset["asset_id"]
                key = f"event:{eid}:{aid}"
                if await self._in_cooldown("boothgate14", key, cooldown_h):
                    report.suppressed += 1
                    continue
                parts = [
                    f"## 🎪 Booth gate — {ev.get('event_name')}",
                    f"**{aid}** {asset.get('title')} — readiness is "
                    f"**{asset.get('readiness')}** and the event starts "
                    f"{start} (T-{days_to}).",
                    "Fix it or swap it out of the lineup before T-7.",
                ]
                markdown = "\n".join(parts)
                payload = {"event_id": eid, "asset_id": aid,
                           "readiness": asset.get("readiness")}
                recipients = [asset.get("owner_email")]
                cc = ev.get("owner_se_email")
                if cc and cc not in recipients:
                    recipients.append(cc)  # cc: the event SE
                sent = False
                for to in recipients:
                    if not to:
                        continue
                    if not await self._dm(to, markdown, request_id):
                        continue
                    await self.audit.write(
                        request_id=request_id, action="interaction_booth_gate",
                        result="ok", resource=key, payload={**payload, "to": to},
                    )
                    report.delivered += 1
                    sent = True
                if sent:
                    await self._record_nudge("boothgate14", key)

            if red and days_to is not None and days_to <= BOOTH_SPACE_DAYS:
                report.candidates += 1
                key = f"event:{eid}"
                if await self._in_cooldown("boothgate7", key, cooldown_h):
                    report.suppressed += 1
                else:
                    space_id = await self._space_id()
                    if not space_id:
                        # No-channel rule: skip WITHOUT burning the cooldown —
                        # the first configured scan must still fire.
                        log.info("interactions_no_channel", leg="booth_gate",
                                 event_id=eid)
                    else:
                        parts = [
                            f"## 🚨 Booth gate T-7 — {ev.get('event_name')}",
                            "_Still not booth-ready:_",
                        ]
                        parts.extend(
                            f"- **{a['asset_id']}** {a.get('title')} — "
                            f"{a.get('readiness')}"
                            for a in red
                        )
                        await self._post_space(space_id, "\n".join(parts),
                                               request_id)
                        await self._record_nudge("boothgate7", key)
                        await self.audit.write(
                            request_id=request_id,
                            action="interaction_booth_gate",
                            result="ok", resource=f"event:{eid}:t7",
                            payload={
                                "event_id": eid,
                                "assets": [a["asset_id"] for a in red],
                                "space_id": space_id,
                            },
                        )
                        report.delivered += 1

            # (b) Invite autopilot: at first sight inside the 45d window.
            report.candidates += 1
            invite_key = f"event:{eid}"
            if await self._in_cooldown("invitedraft", invite_key, cooldown_h):
                report.suppressed += 1
                continue
            space_id = await self._space_id()
            if not space_id:
                # No-channel rule again — and no stash either: a stash another
                # lane could insert from must never exist without the human
                # review post that approves it.
                log.info("interactions_no_channel", leg="invite_autopilot",
                         event_id=eid)
                continue
            drafted = await self._draft_invites(ev)
            if not drafted:
                continue
            dropped = max(0, len(drafted) - INVITE_ROW_CAP)
            if dropped:
                log.info("interactions_invites_capped", event_id=eid,
                         drafted=len(drafted), dropped=dropped)
            rows = drafted[:INVITE_ROW_CAP]
            # THE CONTRACT another lane consumes: the batch draft-insert
            # stash, SETEX semantics (SET with a 7-day expiry).
            await self.redis.set(
                f"invitedraft:{eid}",
                json.dumps(
                    {"table": "event_invites", "event_id": eid,
                     "count": len(rows), "rows": rows},
                    default=str,
                ),
                ex=INVITE_STASH_TTL_SECONDS,
            )
            by_segment: dict[str, int] = {}
            for r in rows:
                by_segment[r["segment"]] = by_segment.get(r["segment"], 0) + 1
            parts = [
                f"## ✉️ Invite draft ready — {ev.get('event_name')}",
                f"_{len(rows)} candidate invite(s) drafted:_",
            ]
            parts.extend(
                f"- {seg}: {n}" for seg, n in sorted(by_segment.items())
            )
            for r in rows:
                if "⚠" in (r.get("relevance_note") or ""):
                    parts.append(
                        f"⚠ {r['contact_name']} "
                        f"({r.get('account_name') or r.get('contact_org')}) — "
                        "open sev1/sev2 TAC case; brief the AM first."
                    )
            if dropped:
                parts.append(f"_({dropped} more candidate(s) dropped at the "
                             f"{INVITE_ROW_CAP}-row cap.)_")
            parts.append("")
            parts.append(f"Reply: **approve invites for {eid}**")
            await self._post_space(space_id, "\n".join(parts), request_id)
            await self._record_nudge("invitedraft", invite_key)
            await self.audit.write(
                request_id=request_id, action="interaction_booth_gate",
                result="ok", resource=f"event:{eid}:invites",
                payload={
                    "event_id": eid, "count": len(rows), "dropped": dropped,
                    "by_segment": by_segment, "stash_key": f"invitedraft:{eid}",
                    "space_id": space_id,
                },
            )
            report.delivered += 1
        return report

    async def _draft_invites(self, ev: dict[str, Any]) -> list[dict[str, Any]]:
        """Candidate ``data.event_invites``-shaped rows for one event, from the
        four playbook-#11 sources, each TAC-riskflag cross-checked."""
        eid = ev.get("event_id")
        invited_by = ev.get("owner_se_email")
        out: list[dict[str, Any]] = []
        seen: set[tuple[Any, Any]] = set()

        async def add(
            contact_name: Any, contact_org: Any, sav_id: Any, account_name: Any,
            segment: str, intent: str, note: str,
        ) -> None:
            if not contact_name:
                return
            dedup = (contact_name, sav_id)
            if dedup in seen:
                return
            seen.add(dedup)
            if sav_id and await self._count(
                "SELECT count(*) FROM data.tac_cases WHERE sav_id = :s "
                "AND severity IN ('sev1', 'sev2') "
                "AND status NOT IN ('resolved', 'closed')",
                {"s": sav_id},
            ):
                note = f"{note} ⚠ open sev1/sev2 TAC case on this account"
            out.append({
                "event_id": eid,
                "contact_name": contact_name,
                "contact_org": contact_org,
                "sav_id": sav_id,
                "account_name": account_name,
                "segment": segment,
                "intent": intent,
                "relevance_note": note,
                "invited_by_email": invited_by,
                "rsvp_status": "invited",
            })

        for tok in _tokens(ev.get("target_verticals")):
            like = f"%{tok}%"
            # Commit / late-stage deals → the deal owner as the invite contact.
            for r in await self._rows(
                "SELECT se_email, sav_id, account_name, stage, forecast_category "
                f"FROM data.funnel WHERE (stage IN {LATE_STAGES_SQL} "
                "OR forecast_category = 'commit') AND vertical LIKE :v",
                {"v": like},
            ):
                segment = (
                    "executive"
                    if r.get("forecast_category") == "commit"
                    or r.get("stage") == "4_negotiation"
                    else "technical_decision_maker"
                )
                await add(
                    r.get("se_email"), r.get("account_name"), r.get("sav_id"),
                    r.get("account_name"), segment, "pipeline_creation",
                    f"open {r.get('stage')} deal in {tok}",
                )
            # Aging ideas → architects, education intent.
            for r in await self._rows(
                "SELECT owner_se_email, sav_id, account_name "
                "FROM data.funnel_creation "
                "WHERE status IN ('idea', 'qualifying') AND vertical LIKE :v",
                {"v": like},
            ):
                await add(
                    r.get("owner_se_email"), r.get("account_name"),
                    r.get("sav_id"), r.get("account_name"),
                    "architect", "education", f"qualifying idea in {tok}",
                )
            # Community members with matching verticals.
            for r in await self._rows(
                "SELECT member_id, full_name, org_name FROM data.members "
                "WHERE active = true AND verticals LIKE :v "
                "ORDER BY member_id LIMIT 40",
                {"v": like},
            ):
                await add(
                    r.get("full_name"), r.get("org_name"), None, None,
                    "community", "relationship",
                    f"{r.get('member_id')} — community coverage in {tok}",
                )
        # Prior captures never converted (any event).
        for r in await self._rows(
            "SELECT capture_id, contact_name, contact_org, sav_id, account_name "
            "FROM data.event_captures WHERE follow_up_status <> 'converted' "
            "ORDER BY capture_id LIMIT 40",
            {},
        ):
            await add(
                r.get("contact_name"), r.get("contact_org"), r.get("sav_id"),
                r.get("account_name"), "technical_decision_maker",
                "pipeline_creation",
                f"prior capture {r.get('capture_id')} not converted",
            )
        return out

    # ── delivery + settings helpers ──

    async def _cooldown_hours(self) -> int:
        return int(await self._setting("rules.nudge_cooldown_hours", 24))

    async def _space_id(self) -> str:
        return str(
            await self._setting("notifications.governance_space_id", "") or ""
        )

    async def _dm(self, to_email: str, markdown: str, request_id: str) -> bool:
        """Queue a direct message, only when ``notifications.dm_enabled`` is on
        (default off, as for the rules engine and signals). Returns whether it
        was queued: callers burn the cooldown and audit only on True."""
        if not bool(await self._setting("notifications.dm_enabled", False)):
            log.info("interaction_dm_skipped_dm_disabled", request_id=request_id)
            self._dm_off = getattr(self, "_dm_off", 0) + 1
            return False
        await self.redis.xadd(
            self.outgoing_stream,
            {"request_id": request_id, "to_person_email": to_email,
             "markdown": markdown,
             "ts": datetime.now(timezone.utc).isoformat()},
            maxlen=self.outgoing_maxlen, approximate=True,
        )
        return True

    async def _post_space(
        self, space_id: str, markdown: str, request_id: str
    ) -> None:
        await self.redis.xadd(
            self.outgoing_stream,
            {"request_id": request_id, "to_room_id": space_id,
             "markdown": markdown,
             "ts": datetime.now(timezone.utc).isoformat()},
            maxlen=self.outgoing_maxlen, approximate=True,
        )

    # ── DB helpers (code-owned bound-param SQL; missing tables tolerated) ──

    async def _patterns_via_retrieval(
        self, cases: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Retrieval leg of the handoff annex (P8-7 R3.5).

        Only when ``features.ragaas_search_enabled`` is on: ask the
        prevention_patterns collection "have we seen this before?" with the
        open cases' titles, then map the returned references back to pattern
        rows via the deterministic ``#prevention_patterns/<pk>`` fragment.
        ANY failure or empty result returns [] — the caller falls back to the
        LIKE/category lookup. Fail-closed on the flag (off by default).
        """
        try:
            if self.runtime is None or not bool(
                await self.runtime.get("features.ragaas_search_enabled")
            ):
                return []
        except Exception:
            return []
        try:
            from se_engine.ragaas.client import get_client as _ragaas_client
            from se_engine.ragaas.schemas import SearchRequest

            titles = "; ".join(
                str(c.get("title") or "") for c in cases if c.get("title")
            )[:400]
            if not titles:
                return []
            client = await _ragaas_client()
            resp = await client.search(
                SearchRequest(
                    query=f"Have we seen failures like these before? {titles}",
                    user_id="se-engine-platform",
                    filter_object={"doctype": ["prevention_pattern"]},
                    max_solutions=3,
                )
            )
            pks: list[str] = []
            for ref in resp.references:
                _, sep, frag = ref.partition("#prevention_patterns/")
                if sep and frag and frag not in pks:
                    pks.append(frag.split("/")[0])
            out: list[dict[str, Any]] = []
            for pk in pks[:2]:
                for p in await self._rows(
                    "SELECT pattern_id, title FROM data.prevention_patterns "
                    "WHERE CAST(pattern_id AS TEXT) = :p LIMIT 1",
                    {"p": pk},
                ):
                    out.append(p)
            return out
        except Exception as e:
            log.debug("annex_retrieval_fallback", error=str(e)[:160])
            return []

    async def _rows(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            async with self.factory() as db:
                res = await db.execute(text(sql), params)
                return [dict(m) for m in res.mappings().all()]
        except Exception as e:
            log.debug("interactions_rows_failed", error=str(e)[:160])
            return []

    async def _count(self, sql: str, params: dict[str, Any]) -> int:
        """A cheap count; a missing/not-yet-live table reads as 0
        (except-and-continue, like the rules engine's ``_rows``)."""
        try:
            async with self.factory() as db:
                res = await db.execute(text(sql), params)
                return int(res.scalar() or 0)
        except Exception as e:
            log.debug("interactions_count_failed", error=str(e)[:160])
            return 0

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
            log.warning("interactions_cooldown_check_failed", error=str(e)[:160])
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
