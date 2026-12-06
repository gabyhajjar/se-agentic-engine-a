"""Runtime settings — the config-over-code backbone (P8-10, ground rule 11).

Every *operational* knob follows one lifecycle: **seed → DB → portal**.

- The definition registry below is the closed set of runtime-tunable keys:
  type, baseline default, optional env-var baseline, bounds/choices, category.
  Dynamic producers may extend it post-import via :func:`register_definition`
  (idempotent) — e.g. the action registry's per-action kill switches. Dynamic
  keys must be registered before first use in a process (see the function doc).
- ``app.settings`` (migration 009) stores **overrides only** — one JSONB value
  per key. No row = use the baseline.
- Precedence: **DB override > env baseline > code default.**
- Writes go through :meth:`RuntimeSettings.set` (the admin portal routes), are
  validated against the definition, and publish an invalidation message on the
  ``settings:invalidated`` Redis channel so every process's cache drops the
  stale value within a heartbeat — no restarts (hot reload).
- Readers call :meth:`RuntimeSettings.get` which serves from a local cache
  (TTL fallback for processes without the pub/sub listener) and **fails open
  to the baseline** on any DB trouble: a broken settings store must never take
  a worker role down.

Wired consumers today: ``sync.poll_interval_seconds`` (detector poller reads it
every cycle); ``dashboards.renderer`` + ``dashboards.drill_row_limit`` (the
``app_ro`` dashboard render process reads them per request via its own
``RuntimeSettings`` listener — hot renderer swap + drill cap). ``chat.*`` keys
are consumed on the orchestrator's next touch;
``features.*`` flags are kill switches for the rules engine (P8-4), digests
(P8-6), RAGaaS search (P8-7), and — per worker workflow — chat consumption
(``features.chat_enabled``), scheduled sync polling (``features.sync_enabled``),
writeback consumption (``features.writeback_enabled``), the dashboard TTL sweep
(``features.dashboard_sweep_enabled``), and the MCP tool surface
(``features.mcp_enabled``). Every kill-switch reader fails open (treats the
switch as ON) when the settings store is unreachable.

Deploy-tier config (secrets, DSNs, endpoints) stays in ``.env`` on purpose and
is NOT representable here.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import text

log = structlog.get_logger(__name__)

INVALIDATE_CHANNEL = "settings:invalidated"


class SettingsError(ValueError):
    """Unknown key or value that fails the definition's validation."""


@dataclass(frozen=True)
class SettingDef:
    key: str
    value_type: str  # "int" | "float" | "bool" | "str" | "json"
    default: Any
    description: str
    category: str
    min_value: float | None = None
    max_value: float | None = None
    choices: tuple[str, ...] | None = None
    env_var: str | None = None      # baseline comes from this env var when set
    choices_env: str | None = None  # env var holding a comma-separated allow-list


_DEFS: tuple[SettingDef, ...] = (
    SettingDef(
        key="sync.poll_interval_seconds", value_type="int", default=300,
        min_value=30, max_value=3600, env_var="POLL_INTERVAL_SECONDS",
        category="sync",
        description="Seconds between SharePoint change-detection poll cycles.",
    ),
    SettingDef(
        key="sync.max_row_errors_per_file", value_type="int", default=100,
        min_value=1, max_value=10000, env_var="MAX_ROW_ERRORS_PER_FILE",
        category="sync",
        description="Row-error budget per ingested file before the whole file is rejected.",
    ),
    SettingDef(
        key="chat.max_turns", value_type="int", default=8,
        min_value=1, max_value=32, env_var="MAX_TURNS",
        category="chat",
        description="Maximum tool-loop turns the orchestrator runs per user message.",
    ),
    SettingDef(
        key="chat.memory_mode", value_type="str", default="circuit",
        choices=("circuit", "circuit_delta", "local"), env_var="CHAT_MEMORY_MODE",
        category="chat",
        description=(
            "Where the bot's conversation memory lives. circuit (original): "
            "CIRCUIT's session, with the whole request sent again on every model "
            "call; costs grow fast in long chats, and short replies like 'yes' "
            "are taken as small talk. circuit_delta: CIRCUIT's session, sending "
            "only what it has not seen; full memory at about half the tokens "
            "(a prompt change reaches only new chats). local: the recent turns "
            "are kept here, up to chat.memory_budget_chars, no CIRCUIT session; "
            "flat cost, but a long chat forgets its start. Both new modes show "
            "the router the last exchange. Safe to change while chats are open."
        ),
    ),
    SettingDef(
        key="chat.memory_budget_chars", value_type="int", default=8000,
        min_value=1000, max_value=40000, env_var="CHAT_MEMORY_BUDGET_CHARS",
        category="chat",
        description=(
            "How much of the recent conversation goes with each model call in "
            "memory mode local (about 4 characters per token), and when a new "
            "CIRCUIT session is handed the conversation. At 8000, a 15-turn chat "
            "had forgotten its first turns by turn 12."
        ),
    ),
    SettingDef(
        key="chat.default_model", value_type="str", default="gemini-3.1-flash-lite",
        env_var="DEFAULT_MODEL", choices_env="CIRCUIT_ALLOWED_MODELS",
        category="chat",
        description="CIRCUIT model used when a prompt does not pin one.",
    ),
    SettingDef(
        key="dashboards.sweep_interval_seconds", value_type="int", default=3600,
        min_value=300, max_value=86400, env_var="DASHBOARD_SWEEP_INTERVAL_SECONDS",
        category="dashboards",
        description="Seconds between expired-ephemeral-dashboard sweep passes.",
    ),
    SettingDef(
        key="dashboards.renderer", value_type="str", default="vega",
        choices=("vega", "plotly"), env_var="DASHBOARDS_RENDERER",
        category="dashboards",
        description=(
            "Dashboard chart renderer: 'vega' (self-hosted Vega-Lite, default) or "
            "'plotly' (legacy CDN rollback). Hot-swappable — the render process "
            "picks it up on the next request, no restart."
        ),
    ),
    SettingDef(
        key="dashboards.drill_row_limit", value_type="int", default=200,
        min_value=1, max_value=9999, env_var="DRILL_ROW_LIMIT",
        category="dashboards",
        description=(
            "Max rows a dashboard drill-through click returns (kept below "
            "secure_query MAX_LIMIT; the render process also clamps)."
        ),
    ),
    SettingDef(
        key="rules.scan_interval_seconds", value_type="int", default=300,
        min_value=30, max_value=3600, category="rules",
        description="Seconds between rules-engine scans (SLA stalls, overdue next steps).",
    ),
    SettingDef(
        key="rules.nudge_cooldown_hours", value_type="int", default=24,
        min_value=1, max_value=168, category="rules",
        description="Hours before the same finding is nudged again.",
    ),
    SettingDef(
        key="notifications.governance_space_id", value_type="str", default="",
        category="notifications",
        description="Webex roomId that receives governance nudges/escalations (empty = space posts off).",
    ),
    SettingDef(
        key="notifications.dm_enabled", value_type="bool", default=False,
        category="notifications",
        description="Also DM owners directly on their findings (off for the pilot — demo owners are fictional).",
    ),
    # ── Daily Brief demo (2026-07-20) ────────────────────────────────────────
    SettingDef(
        key="notifications.tac_manager_webex_email", value_type="str",
        default="gabyhajjar@gmail.com", category="notifications",
        description=(
            "Real Webex account that RECEIVES TAC escalation briefs (plays the "
            "TAC-manager persona in the demo). Empty = no DM is sent."
        ),
    ),
    SettingDef(
        key="notifications.tac_manager_record_email", value_type="str",
        default="tacmanagerseengine@cisco.com", category="notifications",
        description=(
            "Fictional TAC-manager identity RECORDED on the case "
            "(escalation_path / cc list) — never used for delivery."
        ),
    ),
    SettingDef(
        key="notifications.allowed_email_domains", value_type="str",
        default="cisco.com", category="notifications",
        description=(
            "Semicolon-separated domains that addresses typed in chat may use "
            "(e.g. people added to a case space). Addresses configured in these "
            "settings are always allowed. Keeps the assistant from adding "
            "outside people to rooms about customer cases."
        ),
    ),
    SettingDef(
        key="notifications.space_always_include", value_type="str",
        default="ghajjar@cisco.com", category="notifications",
        description=(
            "Semicolon-separated emails added to EVERY Webex space the bot "
            "creates (demo: the SE's real account so they can see the space)."
        ),
    ),
    SettingDef(
        key="brief.quarter", value_type="str", default="FY26Q4",
        category="brief",
        description="Fiscal quarter the Daily Brief's commit/upside tiles sum over.",
    ),
    SettingDef(
        key="brief.se_email", value_type="str", default="ghajjar@cisco.com",
        category="brief",
        description=(
            "The SE whose open activities / TAC cases the seeded Daily Brief "
            "dashboard is scoped to (the chat brief always scopes to the "
            "asking user)."
        ),
    ),
    SettingDef(
        key="brief.wywg_window_days", value_type="int", default=3,
        min_value=1, max_value=30, category="brief",
        description=(
            "'While you were gone' window (days): new ready demos and news "
            "published within this many days of today make the brief."
        ),
    ),
    SettingDef(
        key="brief.dashboard_title", value_type="str", default="Daily Brief",
        category="brief",
        description=(
            "Title of the persistent dashboard the daily_brief action links. "
            "The demo-prepare seeder honors this too — change it and re-run "
            "'Prepare for the demo' with recreate to move the dashboard."
        ),
    ),
    SettingDef(
        key="features.nudges_enabled", value_type="bool", default=True,
        category="features",
        description="Master kill switch for rules-engine nudges and escalations (P8-4).",
    ),
    SettingDef(
        key="features.digests_enabled", value_type="bool", default=True,
        category="features",
        description="Master kill switch for scheduled digests (P8-6).",
    ),
    SettingDef(
        key="features.ragaas_search_enabled", value_type="bool", default=False,
        category="features",
        description="Expose the RAGaaS search_knowledge action to prompts (P8-7).",
    ),
    SettingDef(
        key="features.ragaas_ingest_enabled", value_type="bool", default=False,
        category="features",
        description=(
            "Publish opted-in table rows to RAGaaS collections (P8-7). Off pauses "
            "new publishes; delete propagation continues (plan invariant 5)."
        ),
    ),
    SettingDef(
        key="ragaas.publish_rate_per_minute", value_type="int", default=60,
        min_value=1, max_value=1000,
        category="ragaas",
        description=(
            "RAGaaS publisher rate cap (docs/minute), sized against the tenant's "
            "documented peak-token limits; 429s back off exponentially (A6)."
        ),
    ),
    # Per-workflow kill switches (all fail-open true; readers pause, never drop).
    SettingDef(
        key="features.chat_enabled", value_type="bool", default=True,
        category="features",
        description=(
            "Consume Webex messages and run the chat orchestrator. Off = incoming "
            "messages queue up (nothing is lost) until re-enabled."
        ),
    ),
    SettingDef(
        key="features.sync_enabled", value_type="bool", default=True,
        category="features",
        description=(
            "Scheduled SharePoint change polling. Off = the cron loop skips "
            "cycles; manual poll-now / reingest still work."
        ),
    ),
    SettingDef(
        key="features.writeback_enabled", value_type="bool", default=True,
        category="features",
        description=(
            "Consume queue:writeback and push chat edits to SharePoint. Off = "
            "events queue up until re-enabled."
        ),
    ),
    SettingDef(
        key="features.dashboard_sweep_enabled", value_type="bool", default=True,
        category="features",
        description="Hourly deletion of expired ephemeral dashboards.",
    ),
    SettingDef(
        key="features.demo_prepare_enabled", value_type="bool", default=False,
        category="features",
        description=(
            "Allow 'Prepare for the demo'. It OVERWRITES the workbooks in the "
            "connected SharePoint site, so it is off until someone turns it on."
        ),
    ),
    SettingDef(
        key="features.mcp_enabled", value_type="bool", default=True,
        category="features",
        description=(
            "Serve the read-only MCP tool surface. Off = tools/list is empty "
            "and tools/call is refused."
        ),
    ),
    SettingDef(
        key="features.extapi_enabled", value_type="bool", default=True,
        category="features",
        description=(
            "Serve the public cross-engine /v1 REST API (api-gateway). Off = "
            "every /v1 call is refused with 503; healthz stays up."
        ),
    ),
    SettingDef(
        key="features.signals_enabled", value_type="bool", default=True,
        category="features",
        description=(
            "React to importer signals: win-story tee-up DMs and cold-deal "
            "triage posts."
        ),
    ),
    # InteractionsScanner (Lane N): master switch + interval + per-leg switches
    # for the six playbook matcher legs (#5/#7/#9/#12/#13/#8+#11).
    SettingDef(
        key="features.interactions_enabled", value_type="bool", default=True,
        category="features",
        description=(
            "Master kill switch for the InteractionsScanner's six playbook "
            "matcher legs. Off = the whole cycle is skipped; scan-now still runs."
        ),
    ),
    SettingDef(
        key="interactions.scan_interval_seconds", value_type="int", default=600,
        min_value=60, max_value=86400, category="interactions",
        description="Seconds between InteractionsScanner cycles (all six legs).",
    ),
    SettingDef(
        key="interactions.handoff_annex.enabled", value_type="bool", default=True,
        category="interactions",
        description=(
            "Leg #5: DM the risk annex (TAC cases, pack notes, prevention "
            "patterns, partner flags) on requested handoffs."
        ),
    ),
    SettingDef(
        key="interactions.insight_dispatch.enabled", value_type="bool", default=True,
        category="interactions",
        description=(
            "Leg #7: fan curated insights out to the SEs owning matching open "
            "pipeline (top pairs by deal value)."
        ),
    ),
    SettingDef(
        key="interactions.gap_matchmaker.enabled", value_type="bool", default=True,
        category="interactions",
        description=(
            "Leg #9: match open technical-skills partner gaps to planned "
            "sessions, learning paths, and mentors."
        ),
    ),
    SettingDef(
        key="interactions.expansion_radar.enabled", value_type="bool", default=True,
        category="interactions",
        description=(
            "Leg #12: nudge the account owner when delivery wrapped and the "
            "SAV has zero open pipeline anywhere."
        ),
    ),
    SettingDef(
        key="interactions.deal_guard.enabled", value_type="bool", default=True,
        category="interactions",
        description=(
            "Leg #13: flag open partner gaps on late-stage deals naming that "
            "partner (ranked by dollars at risk)."
        ),
    ),
    SettingDef(
        key="interactions.booth_gate.enabled", value_type="bool", default=True,
        category="interactions",
        description=(
            "Leg #8+#11: T-14/T-7 booth-readiness checks on featured event "
            "assets plus the invite-draft autopilot."
        ),
    ),
)

DEFINITIONS: dict[str, SettingDef] = {d.key: d for d in _DEFS}


def register_definition(defn: SettingDef) -> None:
    """Register a *dynamic* setting definition after import (idempotent).

    ``_DEFS`` above is the static seed; dynamic producers append here at their
    own import time — e.g. ``se_engine.actions`` registers a per-action
    ``actions.<name>.enabled`` kill switch as each action registers.
    Re-registering an existing key is a **no-op** (first definition wins), so
    repeated imports and duplicate registrations are safe.

    Dynamic definitions MUST be registered before first use in a process:
    the definition registry is the closed validation set, and
    :meth:`RuntimeSettings.get`/:meth:`RuntimeSettings.set` raise
    :class:`SettingsError` on an unregistered key. Registering as an import
    side effect (as the action registry does) guarantees that ordering for
    every process that can touch the key.
    """
    global _DEFS
    if defn.key in DEFINITIONS:
        return
    _DEFS = (*_DEFS, defn)
    DEFINITIONS[defn.key] = defn


# ────────── validation ──────────


def _coerce(defn: SettingDef, raw: Any) -> Any:
    t = defn.value_type
    try:
        if t == "int":
            if isinstance(raw, bool):
                raise ValueError("bool is not an int")
            return int(raw)
        if t == "float":
            if isinstance(raw, bool):
                raise ValueError("bool is not a float")
            return float(raw)
        if t == "bool":
            if isinstance(raw, bool):
                return raw
            if isinstance(raw, str) and raw.strip().lower() in ("true", "false"):
                return raw.strip().lower() == "true"
            raise ValueError("expected true/false")
        if t == "str":
            if not isinstance(raw, str):
                raise ValueError("expected a string")
            return raw
        if t == "json":
            return raw
    except (TypeError, ValueError) as e:
        raise SettingsError(f"{defn.key}: {e}") from None
    raise SettingsError(f"{defn.key}: unknown value_type {t!r}")


def validate_value(defn: SettingDef, raw: Any) -> Any:
    """Coerce ``raw`` to the definition's type and enforce bounds/choices."""
    value = _coerce(defn, raw)
    if defn.min_value is not None and value < defn.min_value:
        raise SettingsError(f"{defn.key}: {value} below minimum {defn.min_value}")
    if defn.max_value is not None and value > defn.max_value:
        raise SettingsError(f"{defn.key}: {value} above maximum {defn.max_value}")
    allowed: tuple[str, ...] | None = defn.choices
    if defn.choices_env:
        env_raw = os.getenv(defn.choices_env)
        if env_raw:
            allowed = tuple(x.strip() for x in env_raw.split(",") if x.strip())
    if allowed and value not in allowed:
        raise SettingsError(f"{defn.key}: {value!r} not in allowed set {list(allowed)}")
    return value


def effective_default(defn: SettingDef) -> Any:
    """Baseline for a key: the env var (validated) when set, else the code default."""
    if defn.env_var:
        env_raw = os.getenv(defn.env_var)
        if env_raw not in (None, ""):
            try:
                return validate_value(defn, env_raw)
            except SettingsError as e:
                log.warning("runtime_setting_env_baseline_invalid",
                            key=defn.key, env_var=defn.env_var, error=str(e))
    return defn.default


def _decode_stored(raw: Any) -> Any:
    # asyncpg may hand JSONB back as a str depending on codec registration.
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return raw
    return raw


# ────────── client ──────────


class RuntimeSettings:
    """Cached, hot-reloading view over the definitions + ``app.settings`` overrides.

    One instance per process. Call :meth:`start` in long-lived reader processes
    (worker) to subscribe to invalidations; writer processes (admin routes) may
    use it un-started — :meth:`set`/:meth:`reset` publish invalidations either way.
    """

    def __init__(
        self,
        session_factory: Any,
        redis: Any = None,
        *,
        cache_ttl_seconds: float = 30.0,
    ) -> None:
        self._factory = session_factory
        self._redis = redis
        self._ttl = cache_ttl_seconds
        self._cache: dict[str, tuple[Any, float]] = {}
        self._listener: asyncio.Task[None] | None = None

    # ── lifecycle (readers) ──

    def start(self) -> None:
        if self._redis is not None and self._listener is None:
            self._listener = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            try:
                await self._listener
            except asyncio.CancelledError:
                pass
            self._listener = None

    async def _listen(self) -> None:
        while True:
            try:
                pubsub = self._redis.pubsub()
                await pubsub.subscribe(INVALIDATE_CHANNEL)
                async for msg in pubsub.listen():
                    if msg.get("type") != "message":
                        continue
                    data = msg.get("data")
                    key = data.decode() if isinstance(data, (bytes, bytearray)) else str(data)
                    self.invalidate(None if key == "*" else key)
                    log.info("runtime_settings_invalidated", key=key)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # Redis hiccup: drop the whole cache (safe) and retry shortly.
                self.invalidate(None)
                log.warning("runtime_settings_listener_error", error=str(e))
                await asyncio.sleep(5.0)

    def invalidate(self, key: str | None) -> None:
        if key is None:
            self._cache.clear()
        else:
            self._cache.pop(key, None)

    # ── reads ──

    async def get(self, key: str) -> Any:
        defn = DEFINITIONS.get(key)
        if defn is None:
            raise SettingsError(f"unknown setting: {key}")
        hit = self._cache.get(key)
        if hit is not None and (time.monotonic() - hit[1]) < self._ttl:
            return hit[0]
        baseline = effective_default(defn)
        try:
            stored = await self._fetch_override(key)
        except Exception as e:
            # Fail open: last-known value if we have one, else the baseline.
            log.warning("runtime_setting_fetch_failed", key=key, error=str(e))
            return hit[0] if hit is not None else baseline
        if stored is _MISSING:
            value = baseline
        else:
            try:
                value = validate_value(defn, _decode_stored(stored))
            except SettingsError as e:
                log.warning("runtime_setting_stored_invalid", key=key, error=str(e))
                value = baseline
        self._cache[key] = (value, time.monotonic())
        return value

    async def _fetch_override(self, key: str) -> Any:
        async with self._factory() as db:
            res = await db.execute(
                text("SELECT value FROM app.settings WHERE key = :k"), {"k": key}
            )
            row = res.mappings().one_or_none()
        return _MISSING if row is None else row["value"]

    async def list_all(self) -> list[dict[str, Any]]:
        """Every definition with its baseline, override (if any), and provenance."""
        overrides: dict[str, dict[str, Any]] = {}
        async with self._factory() as db:
            res = await db.execute(
                text("SELECT key, value, updated_by, updated_at FROM app.settings")
            )
            for r in res.mappings().all():
                overrides[r["key"]] = dict(r)
        out: list[dict[str, Any]] = []
        for defn in _DEFS:
            baseline = effective_default(defn)
            ov = overrides.get(defn.key)
            value = baseline
            if ov is not None:
                try:
                    value = validate_value(defn, _decode_stored(ov["value"]))
                except SettingsError:
                    ov = None  # invalid stored value: report as un-overridden
            updated_at = ov.get("updated_at") if ov else None
            out.append({
                "key": defn.key,
                "category": defn.category,
                "type": defn.value_type,
                "description": defn.description,
                "default": baseline,
                "env_var": defn.env_var,
                "min": defn.min_value,
                "max": defn.max_value,
                "choices": self._choices_for(defn),
                "value": value,
                "overridden": ov is not None,
                "updated_by": ov.get("updated_by") if ov else None,
                "updated_at": (
                    updated_at.isoformat()
                    if hasattr(updated_at, "isoformat") else updated_at
                ),
            })
        return out

    @staticmethod
    def _choices_for(defn: SettingDef) -> list[str] | None:
        if defn.choices_env:
            env_raw = os.getenv(defn.choices_env)
            if env_raw:
                return [x.strip() for x in env_raw.split(",") if x.strip()]
        return list(defn.choices) if defn.choices else None

    # ── writes (admin portal only) ──

    async def set(self, key: str, raw_value: Any, updated_by: str) -> Any:
        defn = DEFINITIONS.get(key)
        if defn is None:
            raise SettingsError(f"unknown setting: {key}")
        value = validate_value(defn, raw_value)
        async with self._factory() as db:
            await db.execute(
                text(
                    "INSERT INTO app.settings (key, value, updated_by, updated_at) "
                    "VALUES (:k, CAST(:v AS jsonb), :by, now()) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
                    "updated_by = EXCLUDED.updated_by, updated_at = now()"
                ),
                {"k": key, "v": json.dumps(value), "by": updated_by},
            )
            await db.commit()
        await self._publish(key)
        self.invalidate(key)
        return value

    async def reset(self, key: str, updated_by: str) -> None:
        if key not in DEFINITIONS:
            raise SettingsError(f"unknown setting: {key}")
        async with self._factory() as db:
            await db.execute(text("DELETE FROM app.settings WHERE key = :k"), {"k": key})
            await db.commit()
        await self._publish(key)
        self.invalidate(key)

    async def _publish(self, key: str) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.publish(INVALIDATE_CHANNEL, key)
        except Exception as e:
            log.warning("runtime_settings_publish_failed", key=key, error=str(e))


class _Missing:
    __slots__ = ()


_MISSING = _Missing()
