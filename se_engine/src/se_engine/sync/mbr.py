"""MBR Exception Ledger with Decision Closure (Lane P): playbook #14.

Monday before MBR, the leadership space gets ONE post: the top exceptions
across every enabled rule, the team-level pipeline tiles, and a closure
scorecard against the previous MBR's snapshot ("of last MBR's N exceptions,
M closed"). Triggered via ``POST /internal/mbr/run`` (worker) or the portal's
``POST /api/mbr/run`` — a scheduled cadence can call the same entry point.

Three parts, assembled by :meth:`MbrDigest.collect`:

- **Findings** — every enabled ``app.rules`` row is executed through the
  running rules engine's ``preview`` (no cooldown, no delivery, no nudge_log),
  so the ledger and the day-to-day nudges can never disagree on what counts
  as an exception. Per-rule failures are tolerated: one broken rule (or a
  not-yet-live pilot table) must not kill the MBR post. Findings are ranked
  escalations first, then rule ``sort`` order (the preview iteration order).
- **Tiles** — team-level measures via code-owned bound-parameter aggregates
  (system role — no LLM or portal-authored identifiers anywhere near them,
  the same doctrine as the signals consumer): open funnel $, internal active
  $, commit-forecast deal count, partner-gap open/closed-30d counts, average
  handoff cycle days, and the assistant time-saved sum (the killed SE
  Time-Regained Meter's defensible team-level residue — never per-person).
  Every ``data.*`` read tolerates missing/not-yet-live tables
  (except-and-continue, like the signals consumer's ``_count``).
- **Closure** — the LATEST ``app.mbr_snapshots`` baseline is diffed against
  today's findings: a baseline entity_key ABSENT today is resolved.
  ``closure_rate = resolved / total``; the section is skipped when there is
  no baseline yet (first MBR).

:meth:`MbrDigest.compose` renders the markdown. When a CIRCUIT client is
provided, ONE ``complete_internal`` call tightens the narrative with a
3-sentence executive summary at the top — strictly fail-open: any CIRCUIT
error keeps the plain compose, and ``circuit=None`` (the default) skips the
call entirely, so CIRCUIT is never a hard dependency of the MBR post.

:meth:`MbrDigest.run` posts to ``notifications.governance_space_id`` via
``queue:outgoing``, INSERTs the new snapshot baseline, and writes an
``action="mbr_digest"`` audit row. No-channel rule (same as the rules
engine): with no governance space configured the digest is returned with
``posted=false`` and NO snapshot is taken — the first configured run must
still baseline against the last MBR that actually posted. ``dry_run``
composes only: nothing posted, no snapshot, no audit.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

import structlog
from sqlalchemy import text

log = structlog.get_logger(__name__)

HEADING = "## 📊 MBR exception ledger"
MAX_EXCEPTIONS = 12       # top exceptions in the post; the rest fold to "+N more"
WINDOW_DAYS = 30          # tiles' trailing window (gap closures, time saved)

_SUMMARY_SYSTEM = (
    "You draft the executive summary for a monthly business review post. "
    "Given the MBR exception ledger below, reply with EXACTLY three sentences "
    "of plain business prose: the single biggest risk, the pipeline picture, "
    "and the decision-closure trend. No markdown headings, no bullets, no "
    "preamble — just the three sentences."
)


def _fmt_usd(amount: Any) -> str | None:
    try:
        return f"${float(amount):,.0f}"
    except (TypeError, ValueError):
        return None


def _num(value: Any) -> float | int | None:
    """JSON-safe number: driver NUMERICs (Decimal) become float."""
    if value is None or isinstance(value, (int, float)):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _jsonb(value: Any, default: Any) -> Any:
    """JSONB columns may arrive decoded or as strings (driver/stub dependent)."""
    if value is None:
        return default
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return default
    return value


class MbrDigest:
    """Collect, compose, and post the MBR exception ledger (see module docstring)."""

    def __init__(
        self,
        session_factory: Any,
        redis: Any,
        audit: Any,
        runtime: Any = None,
        rules_engine: Any = None,
        circuit: Any = None,
        *,
        outgoing_stream: str = "queue:outgoing",
        outgoing_maxlen: int = 100_000,
    ) -> None:
        self.factory = session_factory
        self.redis = redis
        self.audit = audit
        self.runtime = runtime
        self.rules_engine = rules_engine
        self.circuit = circuit
        self.outgoing_stream = outgoing_stream
        self.outgoing_maxlen = outgoing_maxlen

    async def _setting(self, key: str, default: Any) -> Any:
        if self.runtime is None:
            return default
        try:
            return await self.runtime.get(key)
        except Exception:
            return default

    # ── collect ──

    async def collect(self) -> dict[str, Any]:
        """Findings (ranked) + tiles + closure — everything compose() needs."""
        findings = await self._findings()
        return {
            "findings": findings,
            "tiles": await self._tiles(),
            "closure": await self._closure(findings),
        }

    async def _findings(self) -> list[dict[str, Any]]:
        """Every enabled rule through the engine's preview, per-rule fail-open,
        ranked escalations first then rule sort (the iteration order)."""
        out: list[dict[str, Any]] = []
        for name in await self._enabled_rule_names():
            try:
                out.extend(await self.rules_engine.preview(name))
            except Exception as e:
                # One broken rule (or a not-yet-live table) never kills the MBR.
                log.warning("mbr_rule_preview_failed", rule=name,
                            error=str(e)[:160])
        # Stable sort: escalations float to the top, rule-sort order preserved.
        out.sort(key=lambda f: not bool(f.get("escalation")))
        return out

    async def _enabled_rule_names(self) -> list[str]:
        async with self.factory() as db:
            res = await db.execute(
                text("SELECT name FROM app.rules WHERE enabled ORDER BY sort, name")
            )
            return [r["name"] for r in res.mappings().all()]

    async def _tiles(self) -> dict[str, Any]:
        """Team-level measure tiles (code-owned bound-param aggregates)."""
        cutoff = date.today() - timedelta(days=WINDOW_DAYS)
        return {
            "open_funnel_usd": _num(await self._scalar(
                "SELECT coalesce(sum(amount_usd), 0) FROM data.funnel "
                "WHERE stage NOT IN ('5_closed_won', '6_closed_lost')", {},
            )) or 0,
            "internal_active_usd": _num(await self._scalar(
                "SELECT coalesce(sum(est_amount_usd), 0) "
                "FROM data.internal_funnel WHERE status = 'active'", {},
            )) or 0,
            "commit_deals": int(await self._scalar(
                "SELECT count(*) FROM data.funnel "
                "WHERE forecast_category = 'commit' "
                "AND stage NOT IN ('5_closed_won', '6_closed_lost')", {},
            ) or 0),
            "partner_gaps_open": int(await self._scalar(
                "SELECT count(*) FROM data.partner_gaps "
                "WHERE status IN ('open', 'in_progress')", {},
            ) or 0),
            "partner_gaps_closed_30d": int(await self._scalar(
                "SELECT count(*) FROM data.partner_gaps "
                "WHERE closed_date >= :c", {"c": cutoff},
            ) or 0),
            "avg_handoff_cycle_days": _num(await self._scalar(
                "SELECT avg(decided_date - requested_date) FROM data.handoffs "
                "WHERE decided_date IS NOT NULL", {},
            )),
            "time_saved_minutes_30d": int(await self._scalar(
                "SELECT coalesce(sum(time_saved_minutes), 0) "
                "FROM data.assistant_feedback WHERE feedback_date >= :c",
                {"c": cutoff},
            ) or 0),
        }

    async def _closure(
        self, findings: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Diff the latest snapshot's entity keys against today's findings.
        ``None`` when there is no baseline yet (first MBR — section skipped)."""
        baseline = await self._latest_baseline()
        if baseline is None:
            return None
        base_keys = [
            f.get("entity_key")
            for f in _jsonb(baseline, {}).get("findings", [])
            if f.get("entity_key")
        ]
        today = {f.get("entity_key") for f in findings}
        resolved = sum(1 for k in base_keys if k not in today)
        total = len(base_keys)
        return {
            "baseline_total": total,
            "resolved": resolved,
            "closure_rate": (resolved / total) if total else None,
        }

    async def _latest_baseline(self) -> Any | None:
        try:
            async with self.factory() as db:
                res = await db.execute(
                    text(
                        "SELECT baseline FROM app.mbr_snapshots "
                        "ORDER BY taken_at DESC, id DESC LIMIT 1"
                    )
                )
                row = res.mappings().first()
            return row["baseline"] if row is not None else None
        except Exception as e:
            # Pre-migration stack = no baseline yet; degrade, don't die.
            log.warning("mbr_baseline_load_failed", error=str(e)[:160])
            return None

    # ── compose ──

    async def compose(
        self, collected: dict[str, Any], *, request_id: str = "mbr"
    ) -> str:
        parts = [f"{HEADING} — {date.today().isoformat()}"]

        findings = collected["findings"]
        if findings:
            parts.append("**Top exceptions**")
            shown = findings[:MAX_EXCEPTIONS]
            parts.extend(f"- {f['line']}" for f in shown)
            more = len(findings) - len(shown)
            if more > 0:
                parts.append(f"_+{more} more — see the governance dashboard._")
        else:
            parts.append("_No open exceptions — every rule came back clean._")

        t = collected["tiles"]
        parts.append("**Pipeline tiles**")
        parts.append(f"- Open SFDC funnel: {_fmt_usd(t['open_funnel_usd']) or '$0'}")
        parts.append(
            f"- Internal active pipeline: {_fmt_usd(t['internal_active_usd']) or '$0'}"
        )
        parts.append(f"- Commit-forecast deals: {t['commit_deals']}")
        parts.append(
            f"- Partner gaps: {t['partner_gaps_open']} open / "
            f"{t['partner_gaps_closed_30d']} closed in last {WINDOW_DAYS}d"
        )
        cycle = t["avg_handoff_cycle_days"]
        parts.append(
            f"- Avg handoff cycle: {cycle:.1f}d" if cycle is not None
            else "- Avg handoff cycle: no decided handoffs yet"
        )
        parts.append(
            f"- Assistant time saved (last {WINDOW_DAYS}d): "
            f"{t['time_saved_minutes_30d']} min"
        )

        closure = collected["closure"]
        if closure and closure["baseline_total"]:
            pct = round(100 * closure["resolved"] / closure["baseline_total"])
            parts.append(
                f"**Decision closure**: of last MBR's "
                f"{closure['baseline_total']} exceptions, "
                f"{closure['resolved']} closed — {pct}%"
            )

        markdown = "\n".join(parts)
        summary = await self._executive_summary(markdown, request_id)
        if summary:
            markdown = "\n".join([parts[0], summary, "", *parts[1:]])
        return markdown

    async def _executive_summary(self, markdown: str, request_id: str) -> str | None:
        """ONE fail-open CIRCUIT call; ``None`` keeps the plain compose."""
        if self.circuit is None:
            return None
        try:
            resp = await self.circuit.complete_internal(
                messages=[
                    {"role": "system", "content": _SUMMARY_SYSTEM},
                    {"role": "user", "content": markdown},
                ],
                request_id=request_id,
            )
            return (resp.text or "").strip() or None
        except Exception as e:
            log.warning("mbr_circuit_summary_failed", error=str(e)[:160])
            return None

    # ── run ──

    async def run(
        self, *, dry_run: bool = False, request_id: str = "mbr-run"
    ) -> dict[str, Any]:
        """Collect + compose; unless ``dry_run``, post to the governance space,
        snapshot the baseline, and audit. See module docstring for the
        no-channel rule."""
        collected = await self.collect()
        markdown = await self.compose(collected, request_id=request_id)
        result: dict[str, Any] = {"posted": False, "markdown": markdown, **collected}
        if dry_run:
            return result

        space_id = str(
            await self._setting("notifications.governance_space_id", "") or ""
        )
        if not space_id:
            # No delivery channel: return the digest unposted and take NO
            # snapshot — the first configured run must still baseline against
            # the last MBR that actually posted (no-channel rule).
            log.info("mbr_no_channel", findings=len(collected["findings"]))
            return result

        await self.redis.xadd(
            self.outgoing_stream,
            {"request_id": request_id, "to_room_id": space_id,
             "markdown": markdown,
             "ts": datetime.now(timezone.utc).isoformat()},
            maxlen=self.outgoing_maxlen, approximate=True,
        )
        await self._record_snapshot(collected)
        await self.audit.write(
            request_id=request_id, action="mbr_digest", result="ok",
            resource="mbr:digest",
            payload={
                "findings": len(collected["findings"]),
                "escalations": sum(
                    1 for f in collected["findings"] if f.get("escalation")
                ),
                "tiles": collected["tiles"],
                "closure": collected["closure"],
                "space_id": space_id,
            },
        )
        result["posted"] = True
        log.info("mbr_digest_posted", findings=len(collected["findings"]),
                 space=space_id)
        return result

    async def _record_snapshot(self, collected: dict[str, Any]) -> None:
        baseline = {
            "findings": [
                {"entity_key": f.get("entity_key"), "line": f.get("line")}
                for f in collected["findings"]
            ],
            "tiles": collected["tiles"],
        }
        async with self.factory() as db:
            await db.execute(
                text(
                    "INSERT INTO app.mbr_snapshots (baseline) "
                    "VALUES (CAST(:b AS jsonb))"
                ),
                {"b": json.dumps(baseline, default=str)},
            )
            await db.commit()

    # ── DB helper (code-owned bound-param SQL; missing tables tolerated) ──

    async def _scalar(self, sql: str, params: dict[str, Any]) -> Any:
        """One scalar; a missing/not-yet-live table reads as None
        (except-and-continue, like the signals consumer's ``_count``)."""
        try:
            async with self.factory() as db:
                res = await db.execute(text(sql), params)
                return res.scalar()
        except Exception as e:
            log.debug("mbr_scalar_failed", error=str(e)[:160])
            return None
