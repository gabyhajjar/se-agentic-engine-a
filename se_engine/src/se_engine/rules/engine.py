"""The rules & nudges engine (P8-4 v2): "no silent stalls" as a platform primitive.

A background worker role that scans the pilot tables on a runtime-tunable
interval and turns SLA breaches into Webex nudges. The rules themselves are
**DB rows** (``app.rules``, seeded from ``dictionary/rules.yaml`` per ground
rule 11 — seed → DB → portal): one generic executor replaces the old
hardcoded ``_r1/_r2/_r3`` families.

Three rule families, discriminated by the ``family`` column (default
``date_threshold`` — every pre-015 row keeps exactly its v1 behavior):

- ``date_threshold`` (v1): findings are rows of ``data.<source_table>``
  matching the rule's ``filters`` whose ``date_column`` is more than
  <threshold> days in the past. The threshold comes from ``threshold_days``
  or ``app.sla_settings[sla_ref]``; when the SLA resolves to a per-severity
  map and ``severity_column`` is set, the threshold is per-row. ``inclusive``
  fires at exactly <threshold> days (>=), else strictly (>).
- ``anti_join``: source rows LACKING a matching row in ``anti_table``
  (``anti_join_source_column`` = ``anti_join_target_column``, ``anti_filters``
  applied on the anti side). Two aging modes: with ``anti_date_column`` set
  the threshold is an anti-side recency window — only anti rows at most
  <threshold> days old suppress, the source is not aged (mode a); with it
  NULL the source ages on ``date_column`` exactly like v1 and ANY matching
  anti row suppresses (mode b).
- ``join``: source rows that DO have a matching row in ``join_table``
  (source side exactly v1; ``join_filters`` applied on the match). The
  matched row's ``join_display_column`` renders as ``{jdisplay}``.

The anti/join side is ONE extra secure_query read per rule: an ``in`` filter
over the candidates' join values, chunked at 500 to respect input limits.

Findings are batched into ONE markdown post to the governance space
(``notifications.governance_space_id``) per scan, deduped through
``app.nudge_log`` with a ``rules.nudge_cooldown_hours`` cooldown, and each
owner can additionally be DM'd when ``notifications.dm_enabled`` is on.
``features.nudges_enabled`` is the master kill switch — flip it in the portal
mid-demo and the engine goes quiet, no restart.

Data reads go through **secure_query** (``build_select`` against the live
table registry): rule rows are portal-authored, i.e. user input, so their
identifiers and filters get the same closed-set validation as LLM output.
Rules naming tables that are not live yet are skipped, not fatal — a fresh
stack must survive a full seed of rules with zero pilot tables.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

import structlog
from sqlalchemy import text

from se_engine.secure_query import (
    Filter,
    IdentifierError,
    QueryTableInput,
    TableRegistry,
    build_select,
)

log = structlog.get_logger(__name__)

ESCALATION_MARKER = "🔴"
DEFAULT_MARKER = "⚪"
DEFAULT_SEVERITY_THRESHOLD_DAYS = 7  # per-severity map miss (old R1 behavior)
FAMILIES = {"date_threshold", "anti_join", "join"}
IN_CHUNK = 500  # anti/join in-list chunk size (well under secure_query's cap)

# line_template fields → the rule column they resolve from (also the SELECT
# list order).
_TEMPLATE_FIELDS = (
    ("id", "id_column"),
    ("display", "display_column"),
    ("account", "account_column"),
    ("owner", "owner_column"),
    ("date", "date_column"),
    ("severity", "severity_column"),
    ("extra", "extra_column"),
)


class _SafeDict(dict):
    """format_map helper: missing template fields render as empty string."""

    def __missing__(self, key: str) -> str:
        return ""


@dataclass
class Finding:
    rule: str
    entity_key: str
    line: str                 # markdown bullet for the space post
    owner_email: str | None = None
    escalation: bool = False


@dataclass
class ScanReport:
    scanned_at: str = ""
    enabled: bool = True
    findings: int = 0
    nudged: int = 0
    suppressed_cooldown: int = 0
    space_posted: bool = False
    dms_sent: int = 0
    by_rule: dict[str, int] = field(default_factory=dict)


def _as_date(value: Any) -> date:
    """DATE columns may arrive as ``date`` or ``datetime`` (driver dependent)."""
    if isinstance(value, datetime):
        return value.date()
    return value


def _jsonb(value: Any, default: Any) -> Any:
    """JSONB columns may arrive as already-decoded objects or as strings
    (driver/stub dependent) — decode defensively, like ``_load_slas``."""
    if value is None:
        return default
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return default
    return value


class RulesEngine:
    def __init__(
        self,
        session_factory: Any,
        redis: Any,
        audit: Any,
        runtime: Any,
        *,
        outgoing_stream: str = "queue:outgoing",
        outgoing_maxlen: int = 100_000,
        table_registry: TableRegistry | None = None,
    ) -> None:
        self.factory = session_factory
        self.redis = redis
        self.audit = audit
        self.runtime = runtime
        self.outgoing_stream = outgoing_stream
        self.outgoing_maxlen = outgoing_maxlen
        self.registry = table_registry if table_registry is not None else TableRegistry()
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

    async def _loop(self) -> None:
        await asyncio.sleep(5.0)  # let dependencies come up
        while not self._stop.is_set():
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("rules_scan_unhandled", error=str(e))
            interval = float(await self._setting("rules.scan_interval_seconds", 300))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except TimeoutError:
                continue

    # ── one scan ──

    async def _setting(self, key: str, default: Any) -> Any:
        if self.runtime is None:
            return default
        try:
            return await self.runtime.get(key)
        except Exception:
            return default

    async def scan_once(self, request_id: str = "rules-scan") -> ScanReport:
        report = ScanReport(scanned_at=datetime.now(timezone.utc).isoformat())
        if not bool(await self._setting("features.nudges_enabled", True)):
            report.enabled = False
            log.info("rules_scan_skipped_disabled")
            return report

        slas = await self._load_slas()
        await self._refresh_registry()
        today = date.today()
        findings: list[Finding] = []
        for rule in await self._load_rules():
            name = str(rule.get("name", "?"))
            try:
                findings += [f for f, _days in await self._execute_rule(rule, slas, today)]
            except IdentifierError as e:
                # Rule references a table/column that is not live yet — a
                # missing pilot table must not kill the scan.
                log.info("rules_rule_skipped", rule=name, error=str(e)[:160])
            except Exception as e:
                # Per-rule fail-open, like the old per-family `_rows`.
                log.warning("rules_rule_failed", rule=name, error=str(e)[:160])
        report.findings = len(findings)
        for f in findings:
            report.by_rule[f.rule] = report.by_rule.get(f.rule, 0) + 1

        if not findings:
            return report

        cooldown_h = int(await self._setting("rules.nudge_cooldown_hours", 24))
        due = await self._filter_cooldown(findings, cooldown_h)
        report.nudged = len(due)
        report.suppressed_cooldown = len(findings) - len(due)
        if not due:
            return report

        space_id = str(
            await self._setting("notifications.governance_space_id", "") or ""
        )
        dm_enabled = bool(await self._setting("notifications.dm_enabled", False))
        if not space_id and not dm_enabled:
            # No delivery channel configured: report findings but neither send
            # nor burn the cooldown — the first configured scan must still fire.
            report.nudged = 0
            report.suppressed_cooldown = len(findings) - len(due)
            log.info("rules_scan_no_channel", findings=report.findings)
            return report

        if space_id:
            await self._post_space(space_id, due, request_id)
            report.space_posted = True
        if dm_enabled:
            report.dms_sent = await self._send_dms(due, request_id)

        await self._record_nudges(due)
        await self.audit.write(
            request_id=request_id, action="nudges_sent", result="ok",
            resource="rules:scan",
            payload={
                "findings": report.findings, "nudged": report.nudged,
                "suppressed_cooldown": report.suppressed_cooldown,
                "by_rule": report.by_rule, "space_posted": report.space_posted,
                "dms_sent": report.dms_sent,
            },
        )
        log.info("rules_scan_done", findings=report.findings, nudged=report.nudged,
                 suppressed=report.suppressed_cooldown, space=report.space_posted)
        return report

    # ── preview (portal: run ONE rule, send nothing) ──

    async def preview(self, rule_name: str) -> list[dict[str, Any]]:
        """Execute a single rule (enabled or not) and return its findings as
        plain dicts. Never touches cooldown, ``app.nudge_log``, delivery, or
        audit — this is the portal's dry-run. Raises ``KeyError`` when the
        rule does not exist."""
        rule = await self._load_rule(rule_name)
        slas = await self._load_slas()
        await self._refresh_registry()
        today = date.today()
        return [
            {
                "rule": f.rule,
                "entity_key": f.entity_key,
                "line": f.line,
                "owner_email": f.owner_email,
                "escalation": f.escalation,
                "days": days,
            }
            for f, days in await self._execute_rule(rule, slas, today)
        ]

    # ── rule loading ──

    async def _load_slas(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        async with self.factory() as db:
            res = await db.execute(text("SELECT name, params FROM app.sla_settings"))
            for r in res.mappings().all():
                v = r["params"]
                if isinstance(v, str):
                    v = json.loads(v)
                out[r["name"]] = v
        return out

    async def _load_rules(self) -> list[dict[str, Any]]:
        async with self.factory() as db:
            res = await db.execute(
                text("SELECT * FROM app.rules WHERE enabled ORDER BY sort, name")
            )
            return [dict(m) for m in res.mappings().all()]

    async def _load_rule(self, rule_name: str) -> dict[str, Any]:
        async with self.factory() as db:
            res = await db.execute(
                text("SELECT * FROM app.rules WHERE name = :name"),
                {"name": rule_name},
            )
            rows = [dict(m) for m in res.mappings().all()]
        if not rows:
            raise KeyError(rule_name)
        return rows[0]

    async def _refresh_registry(self) -> None:
        async with self.factory() as db:
            await self.registry.refresh(db)

    # ── the generic executor ──

    async def _execute_rule(
        self, rule: dict[str, Any], slas: dict[str, Any], today: date
    ) -> list[tuple[Finding, int | str]]:
        """Run one rule per its family; return ``(finding, days)`` pairs
        (``days`` is ``""`` when the rule has no source date clock).

        Raises ``IdentifierError`` when a referenced table (or column) is not
        live — the caller decides whether that skips (scan) or surfaces
        (preview). An unknown family is skipped, never fatal."""
        family = str(rule.get("family") or "date_threshold")
        if family not in FAMILIES:
            log.info(
                "rules_rule_skipped",
                rule=str(rule.get("name", "?")),
                error=f"unknown family: {family}",
            )
            return []
        self.registry.get(str(rule["source_table"]))  # IdentifierError when not live
        if family == "anti_join":
            return await self._execute_anti_join(rule, slas, today)
        if family == "join":
            return await self._execute_join(rule, slas, today)
        return [
            self._render(rule, row, days, limit)
            for row, days, limit in await self._aged_source_rows(rule, slas, today)
        ]

    async def _execute_anti_join(
        self, rule: dict[str, Any], slas: dict[str, Any], today: date
    ) -> list[tuple[Finding, int | str]]:
        """Source rows LACKING a matching row in ``anti_table``. Mode (a) —
        ``anti_date_column`` set — ages the ANTI side: only anti rows at most
        <threshold> days old suppress, the source is not aged. Mode (b) ages
        the source exactly like v1 and ANY matching anti row suppresses."""
        anti_table = str(rule["anti_table"])
        self.registry.get(anti_table)  # IdentifierError when not live
        src_col = str(rule["anti_join_source_column"])
        tgt_col = str(rule["anti_join_target_column"])
        anti_filters = list(_jsonb(rule.get("anti_filters"), []))
        anti_date_column = rule.get("anti_date_column")

        if anti_date_column:
            # Mode (a): the threshold is an anti-side recency window.
            threshold, per_severity = self._resolve_threshold(rule, slas)
            if threshold is None:
                if per_severity is not None:
                    log.warning(
                        "rules_rule_threshold_unresolved",
                        rule=str(rule.get("name", "?")),
                        sla_ref=rule.get("sla_ref"),
                    )
                return []  # unresolvable — already warned
            cutoff = (today - timedelta(days=int(threshold))).isoformat()
            candidates = await self._source_rows(rule, extra_select=(src_col,))
            suppressed = await self._match_map(
                anti_table,
                anti_filters
                + [{"column": str(anti_date_column), "op": "gte", "value": cutoff}],
                tgt_col,
                {r[src_col] for r in candidates if r.get(src_col) is not None},
            )
            date_column = rule.get("date_column")
            out: list[tuple[Finding, int | str]] = []
            for row in candidates:
                if row.get(src_col) in suppressed:
                    continue
                days: int | str = ""
                if date_column and row.get(str(date_column)) is not None:
                    days = (today - _as_date(row[str(date_column)])).days
                out.append(self._render(rule, row, days, int(threshold)))
            return out

        # Mode (b): source-side aging exactly like v1; any anti row suppresses.
        cands = await self._aged_source_rows(
            rule, slas, today, extra_select=(src_col,)
        )
        suppressed = await self._match_map(
            anti_table,
            anti_filters,
            tgt_col,
            {row[src_col] for row, _d, _l in cands if row.get(src_col) is not None},
        )
        return [
            self._render(rule, row, days, limit)
            for row, days, limit in cands
            if row.get(src_col) not in suppressed
        ]

    async def _execute_join(
        self, rule: dict[str, Any], slas: dict[str, Any], today: date
    ) -> list[tuple[Finding, int | str]]:
        """Source rows that DO have a matching row in ``join_table``. Source
        side exactly v1 (threshold 0 + inclusive = every passing row fires);
        the first match's ``join_display_column`` renders as ``{jdisplay}``."""
        join_table = str(rule["join_table"])
        self.registry.get(join_table)  # IdentifierError when not live
        src_col = str(rule["join_source_column"])
        tgt_col = str(rule["join_target_column"])
        display_col = rule.get("join_display_column")

        cands = await self._aged_source_rows(
            rule, slas, today, extra_select=(src_col,)
        )
        matches = await self._match_map(
            join_table,
            list(_jsonb(rule.get("join_filters"), [])),
            tgt_col,
            {row[src_col] for row, _d, _l in cands if row.get(src_col) is not None},
            display_column=str(display_col) if display_col else None,
        )
        return [
            self._render(
                rule, row, days, limit,
                extra_fields={"jdisplay": matches[row[src_col]]},
            )
            for row, days, limit in cands
            if row.get(src_col) is not None and row[src_col] in matches
        ]

    # ── executor building blocks ──

    def _select_columns(
        self, rule: dict[str, Any], extra: tuple[str, ...] = ()
    ) -> list[str]:
        """Template columns (deduped, order-preserving) + join columns."""
        cols: list[str] = []
        for _field, rule_col in _TEMPLATE_FIELDS:
            col = rule.get(rule_col)
            if col and col not in cols:
                cols.append(str(col))
        for col in extra:
            if col not in cols:
                cols.append(str(col))
        return cols

    async def _source_rows(
        self, rule: dict[str, Any], extra_select: tuple[str, ...] = ()
    ) -> list[dict[str, Any]]:
        """The unaged source fetch: the rule's ``filters`` only."""
        filters = [Filter(**f) for f in _jsonb(rule.get("filters"), [])]
        return await self._fetch_rows(
            QueryTableInput(
                table=str(rule["source_table"]),
                select=self._select_columns(rule, extra_select),
                filters=filters,
                limit=10_000,
            )
        )

    async def _aged_source_rows(
        self,
        rule: dict[str, Any],
        slas: dict[str, Any],
        today: date,
        extra_select: tuple[str, ...] = (),
    ) -> list[tuple[dict[str, Any], int, int]]:
        """The v1 source pipeline: ``filters`` + ``date_column`` aging against
        the resolved threshold. Returns ``(row, days, limit)`` triples."""
        threshold, per_severity = self._resolve_threshold(rule, slas)
        if threshold is None and per_severity is None:
            return []  # unresolvable — already warned

        inclusive = bool(rule.get("inclusive"))
        date_column = str(rule["date_column"])
        prefilter_days = (
            threshold if per_severity is None else min(per_severity.values())
        )
        cutoff = (today - timedelta(days=int(prefilter_days))).isoformat()

        filters = [Filter(**f) for f in _jsonb(rule.get("filters"), [])]
        filters.append(Filter(column=date_column, op="is_not_null"))
        filters.append(
            Filter(column=date_column, op="lte" if inclusive else "lt", value=cutoff)
        )
        rows = await self._fetch_rows(
            QueryTableInput(
                table=str(rule["source_table"]),
                select=self._select_columns(rule, extra_select),
                filters=filters,
                limit=10_000,
            )
        )

        severity_column = rule.get("severity_column")
        out: list[tuple[dict[str, Any], int, int]] = []
        for row in rows:
            days = (today - _as_date(row[date_column])).days
            if per_severity is not None:
                limit = int(
                    per_severity.get(
                        row.get(str(severity_column)), DEFAULT_SEVERITY_THRESHOLD_DAYS
                    )
                )
            else:
                limit = int(threshold)  # type: ignore[arg-type]
            if not (days >= limit if inclusive else days > limit):
                continue
            out.append((row, days, limit))
        return out

    async def _match_map(
        self,
        table: str,
        raw_filters: list[dict[str, Any]],
        target_column: str,
        values: set[Any],
        *,
        display_column: str | None = None,
    ) -> dict[Any, Any]:
        """ONE extra secure_query read for the anti/join side: rows of
        ``table`` passing ``raw_filters`` whose ``target_column`` is among the
        candidates' join ``values`` (in-list chunked at ``IN_CHUNK``). Returns
        ``{matched value: first match's display value}`` (``None`` display
        when no ``display_column`` — callers using it as a set)."""
        out: dict[Any, Any] = {}
        if not values:
            return out
        select = [target_column]
        if display_column and display_column != target_column:
            select.append(display_column)
        base = [Filter(**f) for f in raw_filters]
        ordered = sorted(values)
        for i in range(0, len(ordered), IN_CHUNK):
            chunk = ordered[i : i + IN_CHUNK]
            rows = await self._fetch_rows(
                QueryTableInput(
                    table=table,
                    select=select,
                    filters=base + [Filter(column=target_column, op="in", value=chunk)],
                    limit=10_000,
                )
            )
            for m in rows:
                out.setdefault(
                    m[target_column],
                    m.get(display_column) if display_column else None,
                )
        return out

    def _render(
        self,
        rule: dict[str, Any],
        row: dict[str, Any],
        days: int | str,
        limit: int,
        extra_fields: dict[str, Any] | None = None,
    ) -> tuple[Finding, int | str]:
        """Escalation + template rendering for one finding row."""
        name = str(rule["name"])
        severity_column = rule.get("severity_column")
        escalate_values = {str(v) for v in _jsonb(rule.get("escalate_values"), [])}
        escalation = bool(rule.get("escalate")) or (
            bool(severity_column)
            and str(row.get(str(severity_column))) in escalate_values
        )
        id_value = row.get(str(rule["id_column"]))
        fields = {
            f: row.get(str(rule[c])) for f, c in _TEMPLATE_FIELDS if rule.get(c)
        }
        fields["days"] = days
        fields["limit"] = limit
        if extra_fields:
            fields.update(extra_fields)
        marker = str(rule.get("marker") or DEFAULT_MARKER)
        line_marker = ESCALATION_MARKER if escalation else marker
        template = str(rule.get("line_template") or "")
        try:
            body = template.format_map(_SafeDict(fields))
        except Exception:
            body = (
                f"**{rule['source_table']} {id_value}** — "
                f"**{days}d** past {rule.get('date_column')}"
            )
        owner_col = rule.get("owner_column")
        return (
            Finding(
                rule=name,
                entity_key=f"{str(rule.get('entity_prefix') or name)}:{id_value}",
                owner_email=row.get(str(owner_col)) if owner_col else None,
                escalation=escalation,
                line=f"{line_marker} {body}",
            ),
            days,
        )

    def _resolve_threshold(
        self, rule: dict[str, Any], slas: dict[str, Any]
    ) -> tuple[int | None, dict[Any, int] | None]:
        """Return ``(scalar_threshold, per_severity_map)`` — exactly one set.
        ``(None, None)`` means the rule is unresolvable (warned, skip)."""
        name = str(rule.get("name", "?"))
        sla_ref = rule.get("sla_ref")
        threshold_days = rule.get("threshold_days")
        if sla_ref:
            value = _jsonb(slas.get(sla_ref), None)
            if isinstance(value, dict) and rule.get("severity_column") and value:
                return None, {k: int(v) for k, v in value.items()}
            if isinstance(value, (int, float, str)) and not isinstance(value, bool):
                return int(value), None
            # sla_ref missing (or a map with no severity_column to key on):
            # fall back to threshold_days when set, else skip with a warning.
            if threshold_days is not None:
                return int(threshold_days), None
            log.warning("rules_rule_threshold_unresolved", rule=name, sla_ref=sla_ref)
            return None, None
        if threshold_days is None:
            log.warning("rules_rule_threshold_unresolved", rule=name, sla_ref=None)
            return None, None
        return int(threshold_days), None

    async def _fetch_rows(self, qinput: QueryTableInput) -> list[dict[str, Any]]:
        """Row-fetch seam: secure_query SELECT against the live registry."""
        stmt = build_select(qinput, self.registry)
        async with self.factory() as db:
            res = await db.execute(stmt)
            return [dict(m) for m in res.mappings().all()]

    # ── cooldown, sending, bookkeeping ──

    async def _filter_cooldown(
        self, findings: list[Finding], cooldown_hours: int
    ) -> list[Finding]:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=cooldown_hours)
        recent: set[str] = set()
        async with self.factory() as db:
            res = await db.execute(
                text(
                    "SELECT rule || '|' || entity_key AS k FROM app.nudge_log "
                    "WHERE sent_at > :cutoff"
                ),
                {"cutoff": cutoff},
            )
            recent = {r[0] for r in res.all()}
        return [f for f in findings if f"{f.rule}|{f.entity_key}" not in recent]

    async def _post_space(
        self, space_id: str, findings: list[Finding], request_id: str
    ) -> None:
        esc = [f.line for f in findings if f.escalation]
        rest = [f.line for f in findings if not f.escalation]
        parts = ["## ⏰ SE Engine governance scan"]
        if esc:
            parts.append("**Escalations**")
            parts.extend(f"- {line}" for line in esc)
        if rest:
            parts.append("**Needs attention**")
            parts.extend(f"- {line}" for line in rest)
        parts.append("_Thresholds are runtime settings — tune them in the portal._")
        await self.redis.xadd(
            self.outgoing_stream,
            {"request_id": request_id, "to_room_id": space_id,
             "markdown": "\n".join(parts),
             "ts": datetime.now(timezone.utc).isoformat()},
            maxlen=self.outgoing_maxlen, approximate=True,
        )

    async def _send_dms(self, findings: list[Finding], request_id: str) -> int:
        by_owner: dict[str, list[str]] = {}
        for f in findings:
            if f.owner_email:
                by_owner.setdefault(f.owner_email, []).append(f.line)
        for owner, lines in by_owner.items():
            md = "## ⏰ Your items need attention\n" + "\n".join(f"- {x}" for x in lines)
            await self.redis.xadd(
                self.outgoing_stream,
                {"request_id": request_id, "to_person_email": owner,
                 "markdown": md, "ts": datetime.now(timezone.utc).isoformat()},
                maxlen=self.outgoing_maxlen, approximate=True,
            )
        return len(by_owner)

    async def _record_nudges(self, findings: list[Finding]) -> None:
        async with self.factory() as db:
            for f in findings:
                await db.execute(
                    text(
                        "INSERT INTO app.nudge_log (rule, entity_key, sent_at) "
                        "VALUES (:r, :k, now()) "
                        "ON CONFLICT (rule, entity_key) DO UPDATE SET sent_at = now()"
                    ),
                    {"r": f.rule, "k": f.entity_key},
                )
            await db.commit()
