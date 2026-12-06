"""``InteractionsScanner`` (Lane N): the six periodic playbook matcher legs
(#5 handoff annex, #7 insight dispatch, #9 gap matchmaker, #12 expansion
radar, #13 deal guard, #8+#11 booth gate + invite autopilot).

Seams faked, signals-conftest style: the **session factory** is a
route-by-SQL responder over a mutable :class:`IxState`; **redis** is fakeredis
(real XADD/SETEX semantics); **audit** and **runtime** are plain recorders /
canned dicts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import fakeredis.aioredis
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from se_engine.sync.interactions import (
    INVITE_ROW_CAP,
    INVITE_STASH_TTL_SECONDS,
    LEGS,
    InteractionsScanner,
)
from se_engine.worker.routes import router

from .test_signals_consumer import FakeAudit, Res, SettingsRuntime


@dataclass
class IxState:
    """Canned rows + recorders for every SQL the scanner issues. Unrouted
    ``data.*`` reads return zero rows (the missing-table doctrine) and are
    recorded in ``unrouted`` for debugging."""

    # leg 1 — handoff annex
    handoffs_requested: list[dict[str, Any]] = field(default_factory=list)
    tac_by_sav: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    funnel_by_deal: dict[str, dict[str, Any]] = field(default_factory=dict)
    packs_by_vertical: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    patterns_by_category: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    partner_by_name: dict[str, dict[str, Any]] = field(default_factory=dict)
    gaps_by_partner: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # leg 2 — insight dispatch (keyed by the LIKE token, % stripped)
    insights: list[dict[str, Any]] = field(default_factory=list)
    funnel_by_vertical: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    internal_by_vertical: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    creation_by_vertical: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # leg 3 — gap matchmaker
    tech_gaps: list[dict[str, Any]] = field(default_factory=list)
    planned_sessions: list[dict[str, Any]] = field(default_factory=list)
    asset_tags: dict[str, str] = field(default_factory=dict)
    paths_by_tag: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    mentor_pool: list[dict[str, Any]] = field(default_factory=list)
    partner_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    # leg 4 — expansion radar
    handoffs_accepted: list[dict[str, Any]] = field(default_factory=list)
    cx_completed: list[dict[str, Any]] = field(default_factory=list)
    vertical_by_sav: dict[str, str] = field(default_factory=dict)
    cards_by_vertical: dict[str | None, list[dict[str, Any]]] = field(default_factory=dict)
    wins_by_vertical: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # ("open_funnel"|"internal_active"|"ideas"|"tac_risk", sav_id) -> count
    counts: dict[tuple[str, str], int] = field(default_factory=dict)
    # leg 5 — deal guard (keyed by the LIKE token = partner name)
    open_gaps: list[dict[str, Any]] = field(default_factory=list)
    funnel_by_partner: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    internal_by_partner: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # leg 6 — booth gate + invite autopilot
    events: list[dict[str, Any]] = field(default_factory=list)
    assets: dict[str, dict[str, Any]] = field(default_factory=dict)
    funnel_invites: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    members_by_vertical: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    captures: list[dict[str, Any]] = field(default_factory=list)
    # cooldowns + recorders
    cooldown: set[tuple[str, str]] = field(default_factory=set)  # (rule, key)
    nudge_writes: list[dict[str, Any]] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    unrouted: list[str] = field(default_factory=list)

    def respond(self, sql: str, params: dict[str, Any] | None) -> Res:
        p = params or {}
        self.queries.append(sql)
        untoken = str(p.get("v") or "").strip("%")

        if "app.nudge_log" in sql:
            if sql.lstrip().startswith("SELECT"):
                return Res([{"one": 1}] if (p["r"], p["k"]) in self.cooldown else [])
            self.nudge_writes.append(dict(p))
            self.cooldown.add((p["r"], p["k"]))
            return Res([])

        # counts (route before the row reads on the same tables)
        if "count(*)" in sql:
            for table, tag, pname in (
                ("data.funnel", "open_funnel", "s"),
                ("data.internal_funnel", "internal_active", "s"),
                ("data.funnel_creation", "ideas", "s"),
                ("data.tac_cases", "tac_risk", "s"),
            ):
                if table in sql:
                    return Res([{"n": self.counts.get((tag, p[pname]), 0)}])
            raise AssertionError(f"unrouted count SQL: {sql!r}")

        # leg 1
        if "FROM data.handoffs WHERE status = 'requested'" in sql:
            return Res([dict(r) for r in self.handoffs_requested])
        if "FROM data.tac_cases" in sql:
            return Res([dict(r) for r in self.tac_by_sav.get(p["s"], [])])
        if "FROM data.funnel WHERE deal_id = :d" in sql:
            row = self.funnel_by_deal.get(p["d"])
            return Res([dict(row)] if row else [])
        if "FROM data.vertical_packs" in sql:
            return Res([dict(r) for r in self.packs_by_vertical.get(p["v"], [])])
        if "FROM data.prevention_patterns" in sql:
            return Res([dict(r) for r in self.patterns_by_category.get(p["c"], [])])
        if "FROM data.partners WHERE partner_name = :n" in sql:
            row = self.partner_by_name.get(p["n"])
            return Res([dict(row)] if row else [])
        if "SELECT partner_name, pam_email FROM data.partners" in sql:
            row = self.partner_by_id.get(p["p"])
            return Res([dict(row)] if row else [])
        if "SELECT pam_email FROM data.partners" in sql:
            row = self.partner_by_id.get(p["p"])
            return Res([{"pam_email": row.get("pam_email")}] if row else [])
        if "FROM data.partner_gaps WHERE gap_type = 'technical_skills'" in sql:
            return Res([dict(r) for r in self.tech_gaps])
        if "FROM data.partner_gaps WHERE partner_id = :p" in sql:
            return Res([dict(r) for r in self.gaps_by_partner.get(p["p"], [])])
        if "FROM data.partner_gaps WHERE status IN ('open', 'in_progress')" in sql:
            return Res([dict(r) for r in self.open_gaps])

        # leg 2 (+ leg 6 shares the creation-by-vertical rows)
        if "FROM data.insights" in sql:
            return Res([dict(r) for r in self.insights])
        if "FROM data.funnel WHERE vertical LIKE :v" in sql:
            return Res([dict(r) for r in self.funnel_by_vertical.get(untoken, [])])
        if "FROM data.internal_funnel" in sql and "vertical LIKE :v" in sql:
            return Res([dict(r) for r in self.internal_by_vertical.get(untoken, [])])
        if "FROM data.funnel_creation" in sql and "vertical LIKE :v" in sql:
            return Res([dict(r) for r in self.creation_by_vertical.get(untoken, [])])

        # leg 3
        if "FROM data.enablement_sessions" in sql:
            return Res([dict(r) for r in self.planned_sessions])
        if "SELECT be_tags FROM data.assets" in sql:
            tags = self.asset_tags.get(p["a"])
            return Res([{"be_tags": tags}] if tags is not None else [])
        if "FROM data.learning_paths" in sql:
            return Res([dict(r) for r in self.paths_by_tag.get(p["t"], [])])
        if "FROM data.members WHERE partner_id = :p" in sql:
            return Res([dict(r) for r in self.mentor_pool])

        # leg 4
        if "FROM data.handoffs WHERE status = 'accepted'" in sql:
            return Res([dict(r) for r in self.handoffs_accepted])
        if "FROM data.cx_engagements" in sql:
            return Res([dict(r) for r in self.cx_completed])
        if "SELECT vertical FROM data.funnel WHERE sav_id = :s" in sql:
            v = self.vertical_by_sav.get(p["s"])
            return Res([{"vertical": v}] if v else [])
        if "FROM data.use_case_cards" in sql:
            key = p["v"] if "vertical = :v" in sql else None
            return Res([dict(r) for r in self.cards_by_vertical.get(key, [])])
        if "FROM data.win_stories" in sql:
            return Res([dict(r) for r in self.wins_by_vertical.get(p["v"], [])])

        # leg 5 (partner_names LIKE '%<name>%')
        if "FROM data.funnel" in sql and "partner_names LIKE :n" in sql:
            name = str(p["n"]).strip("%")
            return Res([dict(r) for r in self.funnel_by_partner.get(name, [])])
        if "FROM data.internal_funnel" in sql and "partner_names LIKE :n" in sql:
            name = str(p["n"]).strip("%")
            return Res([dict(r) for r in self.internal_by_partner.get(name, [])])

        # leg 6
        if "FROM data.events" in sql:
            return Res([dict(r) for r in self.events])
        if "FROM data.assets WHERE asset_id = :a" in sql:
            row = self.assets.get(p["a"])
            return Res([dict(row)] if row else [])
        if "FROM data.funnel WHERE (stage IN" in sql:
            return Res([dict(r) for r in self.funnel_invites.get(untoken, [])])
        if "FROM data.members WHERE active = true" in sql:
            return Res([dict(r) for r in self.members_by_vertical.get(untoken, [])])
        if "FROM data.event_captures" in sql:
            return Res([dict(r) for r in self.captures])

        # Anything else reads as a missing/not-yet-live table: zero rows.
        self.unrouted.append(sql)
        return Res([])


class IxDB:
    def __init__(self, state: IxState) -> None:
        self.state = state

    async def __aenter__(self) -> "IxDB":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def execute(self, stmt: Any, params: dict | None = None) -> Res:
        return self.state.respond(str(stmt), params)

    async def commit(self) -> None:
        return None


@pytest.fixture
def state() -> IxState:
    return IxState()


@pytest_asyncio.fixture
async def redis():  # type: ignore[no-untyped-def]
    client = fakeredis.aioredis.FakeRedis()
    try:
        yield client
    finally:
        await client.aclose()


def make_scanner(
    state: IxState,
    redis: Any,
    runtime: Any = None,
    audit: FakeAudit | None = None,
    dms: bool = True,
) -> tuple[InteractionsScanner, FakeAudit]:
    """``dms``: notifications.dm_enabled (default off in production; on here,
    so the legs' DM behaviour is what these tests exercise)."""
    audit = audit if audit is not None else FakeAudit()
    values = dict(runtime.values) if runtime is not None else {}
    if dms:
        values.setdefault("notifications.dm_enabled", True)
    runtime = SettingsRuntime(values)
    scanner = InteractionsScanner(
        lambda: IxDB(state), redis, audit, runtime, outgoing_maxlen=100
    )
    return scanner, audit


async def outgoing(redis: Any) -> list[dict[str, str]]:
    out = []
    for _eid, raw in await redis.xrange("queue:outgoing"):
        out.append({k.decode(): v.decode() for k, v in raw.items()})
    return out


SPACE = SettingsRuntime({"notifications.governance_space_id": "ROOM1"})


# ── leg 1 (#5): handoff annex ────────────────────────────────────────────────


def seed_handoff(state: IxState) -> None:
    state.handoffs_requested = [{
        "handoff_id": 7, "requested_date": "2026-07-01", "sav_id": "S-1",
        "account_name": "DEWA", "deal_id": "D-1",
        "from_owner_email": "umair@cisco.com",
        "to_owner_email": "jawad@cisco.com",
    }]
    state.tac_by_sav["S-1"] = [{
        "case_id": "691234821", "severity": "sev2",
        "title": "Staging VLAN mismatch", "category": "configuration",
    }]
    state.funnel_by_deal["D-1"] = {"vertical": "energy", "partner_names": "AlphaData"}
    state.packs_by_vertical["energy"] = [{
        "pack_id": 3, "operational_notes": "Verify staging VLANs before cutover.",
    }]
    state.patterns_by_category["configuration"] = [{
        "pattern_id": 7, "title": "Staging VLAN mismatch — verify before cutover",
    }]
    state.partner_by_name["AlphaData"] = {
        "partner_id": "PTR-001", "partner_name": "AlphaData",
        "pam_email": "pam@cisco.com",
    }
    state.gaps_by_partner["PTR-001"] = [{
        "gap_id": 14, "gap_type": "execution_quality",
        "description": "Delivery staffing unconfirmed",
    }]


async def test_handoff_annex_dm_carries_the_full_annex(state, redis) -> None:
    seed_handoff(state)
    scanner, audit = make_scanner(state, redis)

    report = await scanner.run_legs(("handoff_annex",))

    assert report == {"handoff_annex": {"candidates": 1, "delivered": 1,
                                        "suppressed": 0, "dm_off": 0}}
    (dm,) = await outgoing(redis)
    assert dm["to_person_email"] == "jawad@cisco.com"
    md = dm["markdown"]
    assert md.splitlines()[0] == "## 📎 Handoff annex — DEWA"
    assert "_Requested by umair@cisco.com on 2026-07-01._" in md
    assert "- **691234821** (sev2) — Staging VLAN mismatch" in md
    assert "- Verify staging VLANs before cutover." in md
    assert "- #7 Staging VLAN mismatch — verify before cutover" in md
    assert ("- ⚠ AlphaData: open execution_quality gap #14 — "
            "Delivery staffing unconfirmed") in md
    # The exact call to action, as the LAST line.
    assert md.splitlines()[-1] == (
        "Reply: **accept handoff 7** or **reject handoff 7: <reason>**"
    )

    assert state.nudge_writes == [{"r": "handoffannex", "k": "handoff:7"}]
    (a,) = audit.calls
    assert a["action"] == "interaction_handoff_annex"
    assert a["result"] == "ok"
    assert a["resource"] == "handoff:7"
    assert a["payload"]["tac_cases"] == ["691234821"]
    assert a["payload"]["pack_id"] == 3
    assert a["payload"]["patterns"] == [7]
    assert a["payload"]["gaps"] == [14]


async def test_handoff_annex_omits_empty_sections(state, redis) -> None:
    state.handoffs_requested = [{
        "handoff_id": 8, "requested_date": "2026-07-02", "sav_id": "S-2",
        "account_name": "FGB", "deal_id": None,
        "from_owner_email": "a@cisco.com", "to_owner_email": "b@cisco.com",
    }]
    scanner, _audit = make_scanner(state, redis)
    await scanner.run_legs(("handoff_annex",))
    (dm,) = await outgoing(redis)
    md = dm["markdown"]
    for heading in ("TAC", "Vertical pack", "Prevention", "Partner flags"):
        assert heading not in md
    assert md.splitlines()[-1] == (
        "Reply: **accept handoff 8** or **reject handoff 8: <reason>**"
    )


# ── leg 2 (#7): insight dispatch ─────────────────────────────────────────────


def seed_insight(state: IxState) -> None:
    state.insights = [{
        "insight_id": 23, "verticals": "banking",
        "so_what": "New central-bank cloud-residency rules.",
    }]
    state.funnel_by_vertical["banking"] = [
        {"se_email": "omar@cisco.com", "sav_id": "S-10",
         "account_name": "FirstGulf", "amount_usd": 400000},
        {"se_email": "omar@cisco.com", "sav_id": "S-11",
         "account_name": "NBD", "amount_usd": 100000},
    ]


async def test_insight_dispatch_groups_one_dm_per_owner(state, redis) -> None:
    seed_insight(state)
    scanner, audit = make_scanner(state, redis)

    report = await scanner.run_legs(("insight_dispatch",))

    assert report == {"insight_dispatch": {"candidates": 2, "delivered": 1,
                                           "suppressed": 0, "dm_off": 0}}
    (dm,) = await outgoing(redis)
    assert dm["to_person_email"] == "omar@cisco.com"
    md = dm["markdown"]
    assert md.splitlines()[0] == "## 📰 Insight for your accounts"
    assert "New central-bank cloud-residency rules." in md
    assert "- **FirstGulf** (S-10, $400,000)" in md
    assert "- **NBD** (S-11, $100,000)" in md
    # CTA names the top-value SAV.
    assert md.splitlines()[-1] == (
        "Reply: **new idea from insight 23 for S-10** "
        "— or log an outreach with **log activity**."
    )
    assert state.nudge_writes == [
        {"r": "insightplay", "k": "insight:23:S-10"},
        {"r": "insightplay", "k": "insight:23:S-11"},
    ]
    (a,) = audit.calls
    assert a["action"] == "interaction_insight_dispatch"
    assert a["resource"] == "insight:23"
    assert a["payload"]["sav_ids"] == ["S-10", "S-11"]


async def test_insight_dispatch_caps_fanout_at_top_five_by_value(
    state, redis
) -> None:
    state.insights = [{"insight_id": 9, "verticals": "banking", "so_what": "x"}]
    state.funnel_by_vertical["banking"] = [
        {"se_email": f"se{i}@cisco.com", "sav_id": f"S-{i}",
         "account_name": f"A{i}", "amount_usd": i * 1000}
        for i in range(1, 8)  # 7 pairs, values ascending
    ]
    scanner, _audit = make_scanner(state, redis)
    report = await scanner.run_legs(("insight_dispatch",))
    assert report["insight_dispatch"]["candidates"] == 5
    assert report["insight_dispatch"]["delivered"] == 5
    # The two lowest-value pairs fell off the cap.
    keys = {w["k"] for w in state.nudge_writes}
    assert keys == {f"insight:9:S-{i}" for i in range(3, 8)}


# ── leg 3 (#9): gap matchmaker ───────────────────────────────────────────────


def seed_gap(state: IxState) -> None:
    state.tech_gaps = [{
        "gap_id": 12, "partner_id": "PTR-001", "be_tags": "security",
        "description": "No SASE delivery skills",
        "owner_email": "abdallah@cisco.com",
    }]
    state.planned_sessions = [{
        "session_id": 5, "session_date": "2026-07-14",
        "topic": "SASE security enablement", "asset_id": None,
    }]
    state.paths_by_tag["security"] = [{"path_id": 2, "title": "Security zero-to-hero"}]
    state.mentor_pool = [{
        "member_id": "MBR-021", "full_name": "Expert One",
        "skills_be_tags": "security; sdwan",
    }]
    state.partner_by_id["PTR-001"] = {
        "partner_name": "AlphaData", "pam_email": "pam@cisco.com",
    }


async def test_gap_matchmaker_dms_owner_and_pam(state, redis) -> None:
    seed_gap(state)
    scanner, audit = make_scanner(state, redis)

    report = await scanner.run_legs(("gap_matchmaker",))

    # One candidate, two deliveries (owner + PAM cc).
    assert report == {"gap_matchmaker": {"candidates": 1, "delivered": 2,
                                         "suppressed": 0, "dm_off": 0}}
    dms = await outgoing(redis)
    assert [d["to_person_email"] for d in dms] == [
        "abdallah@cisco.com", "pam@cisco.com",
    ]
    md = dms[0]["markdown"]
    assert dms[1]["markdown"] == md
    assert md.splitlines()[0] == "## 🧩 Gap-closure options — PTR-001"
    assert "_Gap #12: No SASE delivery skills_" in md
    assert "- Session 5 — SASE security enablement (2026-07-14)" in md
    assert "- Path 2 — Security zero-to-hero" in md
    assert "- MBR-021 (Expert One)" in md
    assert md.splitlines()[-1] == "Reply: **link gap 12 to session 5**"

    # ONE cooldown for the pair of DMs, burned after sending.
    assert state.nudge_writes == [{"r": "gapmatch", "k": "gap:12"}]
    assert [a["action"] for a in audit.calls] == ["interaction_gap_matchmaker"] * 2
    assert {a["payload"]["to"] for a in audit.calls} == {
        "abdallah@cisco.com", "pam@cisco.com",
    }
    assert audit.calls[0]["payload"]["sessions"] == [5]
    assert audit.calls[0]["payload"]["paths"] == [2]
    assert audit.calls[0]["payload"]["mentors"] == ["MBR-021"]


async def test_gap_matchmaker_resolves_session_tags_via_asset(state, redis) -> None:
    seed_gap(state)
    # Topic no longer matches; the linked asset's be_tags must.
    state.planned_sessions = [{
        "session_id": 6, "session_date": "2026-07-21",
        "topic": "Partner bootcamp", "asset_id": "AST-041",
    }]
    state.asset_tags["AST-041"] = "security; datacenter"
    scanner, _audit = make_scanner(state, redis)
    await scanner.run_legs(("gap_matchmaker",))
    md = (await outgoing(redis))[0]["markdown"]
    assert "- Session 6 — Partner bootcamp (2026-07-21)" in md
    assert md.splitlines()[-1] == "Reply: **link gap 12 to session 6**"


# ── leg 4 (#12): expansion radar ─────────────────────────────────────────────


def seed_radar(state: IxState) -> None:
    state.cx_completed = [{
        "sav_id": "S-20", "account_name": "Emirates Steel",
        "owner_am_email": "am@cisco.com", "owner_se_email": "se@cisco.com",
    }]
    state.vertical_by_sav["S-20"] = "energy"
    state.cards_by_vertical["energy"] = [{
        "card_id": 4, "use_case": "Observability expansion",
        "reference_sav_id": "S-99",
    }]
    state.wins_by_vertical["energy"] = [{
        "win_id": 8, "account_name": "PeerCo",
        "strategy_summary": "Expanded right after delivery",
    }]


async def test_expansion_radar_nudges_am_with_long_cooldown(state, redis) -> None:
    seed_radar(state)
    scanner, audit = make_scanner(state, redis)
    windows: dict[tuple[str, str], int] = {}
    orig = scanner._in_cooldown

    async def spy(rule: str, key: str, hours: int) -> bool:
        windows[(rule, key)] = hours
        return await orig(rule, key, hours)

    scanner._in_cooldown = spy  # type: ignore[method-assign]

    report = await scanner.run_legs(("expansion_radar",))

    assert report == {"expansion_radar": {"candidates": 1, "delivered": 1,
                                          "suppressed": 0, "dm_off": 0}}
    (dm,) = await outgoing(redis)
    assert dm["to_person_email"] == "am@cisco.com"  # AM first, SE fallback
    md = dm["markdown"]
    assert md.splitlines()[0] == "## 🌱 Expansion radar — Emirates Steel"
    assert "_Delivery wrapped, no open pipeline on this account._" in md
    assert "- Card 4 — Observability expansion (proven at S-99)" in md
    assert "- Win 8 at PeerCo — Expanded right after delivery" in md
    assert md.splitlines()[-1] == "Reply: **new creation idea for S-20**"
    assert state.nudge_writes == [{"r": "expradar", "k": "sav:S-20"}]
    # The LONG window: 4x the standard 24h cooldown — account-level radar.
    assert windows[("expradar", "sav:S-20")] == 96
    (a,) = audit.calls
    assert a["action"] == "interaction_expansion_radar"
    assert a["resource"] == "sav:S-20"
    assert a["payload"]["cards"] == [4]


async def test_expansion_radar_skips_savs_with_open_pipeline(state, redis) -> None:
    seed_radar(state)
    state.counts[("internal_active", "S-20")] = 1  # not cold
    scanner, audit = make_scanner(state, redis)
    report = await scanner.run_legs(("expansion_radar",))
    assert report["expansion_radar"] == {"candidates": 1, "delivered": 0,
                                         "suppressed": 0, "dm_off": 0}
    assert await outgoing(redis) == []
    assert state.nudge_writes == []
    assert audit.calls == []


# ── leg 5 (#13): deal guard ──────────────────────────────────────────────────


def seed_guard(state: IxState) -> None:
    state.open_gaps = [{
        "gap_id": 12, "partner_id": "PTR-001", "gap_type": "technical_skills",
        "be_tags": "security", "description": "No SASE delivery skills",
    }]
    state.partner_by_id["PTR-001"] = {
        "partner_name": "AlphaData", "pam_email": "pam@cisco.com",
    }
    state.funnel_by_partner["AlphaData"] = [
        {"deal_id": "D-70", "sav_id": "S-70", "account_name": "BigBank",
         "stage": "3_proposal", "amount_usd": 1200000,
         "be_tags": "security; routing", "se_email": "rania@cisco.com"},
        # Disjoint be_tags -> no overlap -> not flagged.
        {"deal_id": "D-71", "sav_id": "S-71", "account_name": "OtherCo",
         "stage": "4_negotiation", "amount_usd": 900000,
         "be_tags": "collab", "se_email": "x@cisco.com"},
    ]


async def test_deal_guard_flags_overlapping_late_stage_deal(state, redis) -> None:
    seed_guard(state)
    scanner, audit = make_scanner(state, redis)

    report = await scanner.run_legs(("deal_guard",))

    assert report == {"deal_guard": {"candidates": 1, "delivered": 2,
                                     "suppressed": 0, "dm_off": 0}}
    dms = await outgoing(redis)
    assert [d["to_person_email"] for d in dms] == [
        "rania@cisco.com", "pam@cisco.com",
    ]
    md = dms[0]["markdown"]
    assert md.splitlines()[0] == "## ⚠️ Partner gap on a live deal"
    assert "**BigBank** — D-70 ($1,200,000, 3_proposal)" in md
    assert ("⚠ AlphaData: open technical_skills gap #12 — "
            "No SASE delivery skills") in md
    # The three options, verbatim, as the LAST line.
    assert md.splitlines()[-1] == (
        "**book enablement for gap 12** · **swap partner on D-70** · "
        "**accept risk on gap 12**"
    )
    assert state.nudge_writes == [{"r": "dealguard", "k": "gap:12:deal:D-70"}]
    assert [a["action"] for a in audit.calls] == ["interaction_deal_guard"] * 2
    assert audit.calls[0]["resource"] == "gap:12:deal:D-70"
    assert audit.calls[0]["payload"]["amount_usd"] == 1200000


async def test_deal_guard_null_gap_tags_flag_everything(state, redis) -> None:
    seed_guard(state)
    state.open_gaps[0]["be_tags"] = None  # blanket gap: overlap assumed
    scanner, _audit = make_scanner(state, redis)
    report = await scanner.run_legs(("deal_guard",))
    # Both deals flagged now, ranked by dollars: D-70 ($1.2M) before D-71.
    assert report["deal_guard"]["candidates"] == 2
    keys = [w["k"] for w in state.nudge_writes]
    assert keys == ["gap:12:deal:D-70", "gap:12:deal:D-71"]


# ── leg 6 (#8 + #11): booth gate + invite autopilot ──────────────────────────


def seed_event(state: IxState, days_out: int, **over: Any) -> dict[str, Any]:
    ev = {
        "event_id": "EVT-014", "event_name": "GITEX",
        "start_date": date.today() + timedelta(days=days_out),
        "owner_se_email": "karim@cisco.com",
        "featured_asset_ids": "AST-077; AST-100", "target_verticals": None,
    }
    ev.update(over)
    state.events = [ev]
    state.assets["AST-077"] = {
        "asset_id": "AST-077", "title": "IoT OT demo",
        "readiness": "needs_refresh", "owner_email": "mohamad@cisco.com",
    }
    state.assets["AST-100"] = {
        "asset_id": "AST-100", "title": "EVPN fabric demo",
        "readiness": "ready", "owner_email": "x@cisco.com",
    }
    return ev


async def test_booth_gate_t14_dms_asset_owner_and_event_se(state, redis) -> None:
    seed_event(state, days_out=10)  # inside T-14, outside T-7
    scanner, audit = make_scanner(state, redis)

    report = await scanner.run_legs(("booth_gate",))

    # 1 red asset + 1 invite unit examined; invite has no channel -> skipped
    # without cooldown burn (DMs need no channel check).
    assert report == {"booth_gate": {"candidates": 2, "delivered": 2,
                                     "suppressed": 0, "dm_off": 0}}
    dms = await outgoing(redis)
    assert [d["to_person_email"] for d in dms] == [
        "mohamad@cisco.com", "karim@cisco.com",
    ]
    md = dms[0]["markdown"]
    assert md.splitlines()[0] == "## 🎪 Booth gate — GITEX"
    assert "**AST-077** IoT OT demo — readiness is **needs_refresh**" in md
    assert "(T-10)." in md
    # Only the T-14 cooldown burned — never boothgate7/invitedraft.
    assert state.nudge_writes == [
        {"r": "boothgate14", "k": "event:EVT-014:AST-077"},
    ]
    assert [a["action"] for a in audit.calls] == ["interaction_booth_gate"] * 2
    assert audit.calls[0]["resource"] == "event:EVT-014:AST-077"


async def test_booth_gate_t7_posts_red_list_to_space(state, redis) -> None:
    seed_event(state, days_out=5)  # inside T-7
    scanner, audit = make_scanner(state, redis, runtime=SPACE)

    report = await scanner.run_legs(("booth_gate",))

    msgs = await outgoing(redis)
    # Two T-14 DMs + the T-7 space post (invite drafts nothing: no verticals,
    # no captures).
    assert report["booth_gate"]["delivered"] == 3
    post = [m for m in msgs if "to_room_id" in m]
    assert len(post) == 1 and post[0]["to_room_id"] == "ROOM1"
    md = post[0]["markdown"]
    assert md.splitlines()[0] == "## 🚨 Booth gate T-7 — GITEX"
    assert "- **AST-077** IoT OT demo — needs_refresh" in md
    assert {(w["r"], w["k"]) for w in state.nudge_writes} == {
        ("boothgate14", "event:EVT-014:AST-077"),
        ("boothgate7", "event:EVT-014"),
    }
    t7 = [a for a in audit.calls if a["resource"] == "event:EVT-014:t7"]
    assert len(t7) == 1
    assert t7[0]["payload"]["assets"] == ["AST-077"]


async def test_invite_autopilot_stash_contract_ttl_and_cap(state, redis) -> None:
    seed_event(
        state, days_out=40, event_id="EVT-020", event_name="Q2 Roadshow",
        featured_asset_ids=None, target_verticals="banking",
    )
    state.funnel_invites["banking"] = [{
        "se_email": "omar@cisco.com", "sav_id": "S-10",
        "account_name": "FirstGulf", "stage": "4_negotiation",
        "forecast_category": "commit",
    }]
    state.creation_by_vertical["banking"] = [{
        "owner_se_email": "aisha@cisco.com", "sav_id": "S-11",
        "account_name": "NBD",
    }]
    state.members_by_vertical["banking"] = [{
        "member_id": "MBR-042", "full_name": "Aisha Rahman",
        "org_name": "ConsultCo",
    }]
    state.captures = [
        {"capture_id": i, "contact_name": f"Guest {i}", "contact_org": "ExpoCo",
         "sav_id": None, "account_name": None}
        for i in range(1, 46)  # 45 -> 48 drafted -> capped at 40
    ]
    state.counts[("tac_risk", "S-10")] = 1  # riskflag the commit deal's account
    scanner, audit = make_scanner(state, redis, runtime=SPACE)

    report = await scanner.run_legs(("booth_gate",))
    assert report == {"booth_gate": {"candidates": 1, "delivered": 1,
                                     "suppressed": 0, "dm_off": 0}}

    # THE CONTRACT another lane consumes: SETEX invitedraft:<event_id>.
    raw = await redis.get("invitedraft:EVT-020")
    assert raw is not None
    stash = json.loads(raw)
    assert stash["table"] == "event_invites"
    assert stash["event_id"] == "EVT-020"
    assert stash["count"] == INVITE_ROW_CAP == len(stash["rows"]) == 40
    ttl = await redis.ttl("invitedraft:EVT-020")
    assert 0 < ttl <= INVITE_STASH_TTL_SECONDS == 7 * 24 * 3600

    first = stash["rows"][0]
    assert set(first) == {
        "event_id", "contact_name", "contact_org", "sav_id", "account_name",
        "segment", "intent", "relevance_note", "invited_by_email", "rsvp_status",
    }
    assert first["segment"] == "executive"          # commit deal
    assert first["intent"] == "pipeline_creation"
    assert first["invited_by_email"] == "karim@cisco.com"
    assert first["rsvp_status"] == "invited"
    assert "⚠" in first["relevance_note"]           # the TAC riskflag
    segments = {r["segment"] for r in stash["rows"]}
    assert {"executive", "architect", "community",
            "technical_decision_maker"} <= segments

    # ONE space review post — never per-row DMs.
    (post,) = await outgoing(redis)
    assert post["to_room_id"] == "ROOM1"
    md = post["markdown"]
    assert md.splitlines()[0] == "## ✉️ Invite draft ready — Q2 Roadshow"
    assert "- executive: 1" in md
    assert ("⚠ omar@cisco.com (FirstGulf) — open sev1/sev2 TAC case; "
            "brief the AM first.") in md
    assert "_(8 more candidate(s) dropped at the 40-row cap.)_" in md
    assert md.splitlines()[-1] == "Reply: **approve invites for EVT-020**"

    assert state.nudge_writes == [{"r": "invitedraft", "k": "event:EVT-020"}]
    (a,) = audit.calls
    assert a["action"] == "interaction_booth_gate"
    assert a["resource"] == "event:EVT-020:invites"
    assert a["payload"]["count"] == 40
    assert a["payload"]["dropped"] == 8
    assert a["payload"]["stash_key"] == "invitedraft:EVT-020"


# ── cooldown suppression ─────────────────────────────────────────────────────


async def test_cooldown_suppresses_without_resending(state, redis) -> None:
    seed_handoff(state)
    scanner, audit = make_scanner(state, redis)

    await scanner.run_legs(("handoff_annex",))
    report = await scanner.run_legs(("handoff_annex",))  # second pass

    assert report == {"handoff_annex": {"candidates": 1, "delivered": 0,
                                        "suppressed": 1, "dm_off": 0}}
    assert len(await outgoing(redis)) == 1  # only the first pass fired
    assert len(state.nudge_writes) == 1
    assert len(audit.calls) == 1


async def test_insight_cooldown_is_per_insight_sav_pair(state, redis) -> None:
    seed_insight(state)
    state.cooldown.add(("insightplay", "insight:23:S-11"))
    scanner, _audit = make_scanner(state, redis)
    report = await scanner.run_legs(("insight_dispatch",))
    assert report["insight_dispatch"] == {"candidates": 2, "delivered": 1,
                                          "suppressed": 1, "dm_off": 0}
    (dm,) = await outgoing(redis)
    assert "S-10" in dm["markdown"] and "S-11" not in dm["markdown"]


# ── kill switches ────────────────────────────────────────────────────────────


async def test_per_leg_switch_off_skips_only_that_leg(state, redis) -> None:
    seed_handoff(state)
    seed_insight(state)
    scanner, _audit = make_scanner(
        state, redis,
        runtime=SettingsRuntime({"interactions.handoff_annex.enabled": False}),
    )
    report = await scanner.scan_once()
    assert "handoff_annex" not in report
    assert report["insight_dispatch"]["delivered"] == 1
    (dm,) = await outgoing(redis)  # only the insight DM went out
    assert dm["to_person_email"] == "omar@cisco.com"


async def test_master_switch_pauses_the_whole_cycle(state, redis) -> None:
    seed_handoff(state)
    seed_insight(state)
    scanner, audit = make_scanner(
        state, redis,
        runtime=SettingsRuntime({"features.interactions_enabled": False}),
    )
    assert await scanner.scan_once() == {}
    assert await outgoing(redis) == []
    assert state.nudge_writes == []
    assert audit.calls == []


async def test_switches_fail_open_without_runtime(state, redis) -> None:
    seed_handoff(state)
    scanner, _audit = make_scanner(state, redis)  # runtime=None
    report = await scanner.scan_once()
    assert set(report) == set(LEGS)
    assert report["handoff_annex"]["delivered"] == 1


# ── no-channel rule (space posts only; DMs unaffected) ───────────────────────


async def test_no_channel_skips_space_posts_without_burning_cooldown(
    state, redis
) -> None:
    seed_event(state, days_out=5, target_verticals="banking")
    state.funnel_invites["banking"] = [{
        "se_email": "omar@cisco.com", "sav_id": "S-10",
        "account_name": "FirstGulf", "stage": "4_negotiation",
        "forecast_category": "commit",
    }]
    scanner, _audit = make_scanner(state, redis)  # runtime=None: no space id

    await scanner.run_legs(("booth_gate",))

    # T-14 DMs still go (DMs need no channel check)…
    dms = await outgoing(redis)
    assert all("to_person_email" in m for m in dms)
    # …but neither space post fired, no stash, and neither space cooldown
    # burned — the first configured scan must still fire.
    assert await redis.keys("invitedraft:*") == []
    burned = {w["r"] for w in state.nudge_writes}
    assert burned == {"boothgate14"}


# ── leg isolation ────────────────────────────────────────────────────────────


async def test_leg_exception_is_isolated(state, redis) -> None:
    seed_handoff(state)
    scanner, _audit = make_scanner(state, redis)

    async def boom(request_id: str) -> None:
        raise RuntimeError("boom")

    scanner._leg_insight_dispatch = boom  # type: ignore[method-assign]
    report = await scanner.scan_once()

    # The broken leg reports zeros; every other leg still ran.
    assert report["insight_dispatch"] == {"candidates": 0, "delivered": 0,
                                          "suppressed": 0, "dm_off": 0}
    assert report["handoff_annex"]["delivered"] == 1
    assert set(report) == set(LEGS)


# ── /internal/interactions/scan-now ──────────────────────────────────────────


async def _scan_now(app: FastAPI, json_body: dict[str, Any]):  # type: ignore[no-untyped-def]
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        return await c.post("/internal/interactions/scan-now", json=json_body)


async def test_scan_now_runs_one_leg_ignoring_switches(state, redis) -> None:
    seed_handoff(state)
    # Both switch tiers OFF: scan-now is explicit human intent and overrides.
    scanner, _audit = make_scanner(
        state, redis,
        runtime=SettingsRuntime({
            "features.interactions_enabled": False,
            "interactions.handoff_annex.enabled": False,
        }),
    )
    app = FastAPI()
    app.include_router(router)
    app.state.supervisor = SimpleNamespace(interactions_scanner=scanner)

    r = await _scan_now(app, {"leg": "handoff_annex"})

    assert r.status_code == 200
    assert r.json() == {
        "handoff_annex": {"candidates": 1, "delivered": 1, "suppressed": 0, "dm_off": 0}
    }
    assert len(await outgoing(redis)) == 1


async def test_scan_now_rejects_unknown_leg(state, redis) -> None:
    scanner, _audit = make_scanner(state, redis)
    app = FastAPI()
    app.include_router(router)
    app.state.supervisor = SimpleNamespace(interactions_scanner=scanner)
    r = await _scan_now(app, {"leg": "nope"})
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "validation"


async def test_scan_now_without_leg_runs_all_six(state, redis) -> None:
    scanner, _audit = make_scanner(state, redis)
    app = FastAPI()
    app.include_router(router)
    app.state.supervisor = SimpleNamespace(interactions_scanner=scanner)
    r = await _scan_now(app, {})
    assert r.status_code == 200
    assert set(r.json()) == set(LEGS)


# ── direct messages need notifications.dm_enabled ────────────────────────────


async def test_dms_are_not_sent_while_dm_enabled_is_off(state, redis) -> None:
    seed_handoff(state)
    scanner, audit = make_scanner(state, redis, dms=False)
    report = await scanner.scan_once()
    assert report["handoff_annex"]["delivered"] == 0
    assert report["handoff_annex"]["dm_off"] == 1  # the portal shows why nothing went out
    assert await outgoing(redis) == []
    assert not [c for c in audit.calls if c.get("action") == "interaction_handoff_annex"]
    # Nothing burned: once DMs are switched on, the nudge still goes out.
    scanner, _audit = make_scanner(state, redis)
    assert (await scanner.scan_once())["handoff_annex"]["delivered"] == 1
