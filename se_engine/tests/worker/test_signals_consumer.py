"""``queue:signals`` consumer (Lane L): playbook #2 (win-story tee-up DM) and
playbook #10 (cold-deal triage post).

Seams faked, rules-conftest style: the **session factory** is a route-by-SQL
responder over a mutable :class:`SigState`; **redis** is fakeredis (real
consumer-group/ACK semantics); **audit** and **runtime** are plain recorders /
canned dicts.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import fakeredis.aioredis
import pytest
import pytest_asyncio

from se_engine.sync.importer import SIGNALS_STREAM
from se_engine.sync.signals import SIGNALS_GROUP, SignalsConsumer

from .test_kill_switches import FakeRuntime as FlagRuntime
from .test_kill_switches import RecordingRedis


class Res:
    """One result object serving .first(), .scalar(), .mappings().first()/.all()."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> "Res":
        return self

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def scalar(self) -> Any:
        if not self._rows:
            return None
        return next(iter(self._rows[0].values()))


@dataclass
class SigState:
    """Canned rows + recorders for every SQL the consumer issues."""

    win_story_deals: set[str] = field(default_factory=set)
    funnel_rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    # ("act_deal"|"asset"|"pack"|"motion", deal_id) and
    # ("act_sav"|"funnel_other"|"internal", sav_id) -> count
    counts: dict[tuple[str, str], int] = field(default_factory=dict)
    cooldown: set[tuple[str, str]] = field(default_factory=set)  # (rule, key)
    nudge_writes: list[dict[str, Any]] = field(default_factory=list)
    members_vertical: list[dict[str, Any]] = field(default_factory=list)
    members_influence: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    queries: list[str] = field(default_factory=list)

    def respond(self, sql: str, params: dict[str, Any] | None) -> Res:
        p = params or {}
        self.queries.append(sql)
        if "FROM data.win_stories" in sql:
            return Res([{"one": 1}] if p["d"] in self.win_story_deals else [])
        if sql.lstrip().startswith("SELECT") and "app.nudge_log" in sql:
            return Res([{"one": 1}] if (p["r"], p["k"]) in self.cooldown else [])
        if "INSERT INTO app.nudge_log" in sql:
            self.nudge_writes.append(dict(p))
            self.cooldown.add((p["r"], p["k"]))
            return Res([])
        if "FROM data.funnel WHERE deal_id" in sql:
            row = self.funnel_rows.get(p["d"])
            return Res([dict(row)] if row else [])
        if "count(*)" in sql:
            key = {
                ("data.activities", "deal_id"): ("act_deal", "d"),
                ("data.asset_usage", "deal_id"): ("asset", "d"),
                ("data.pack_usage", "deal_id"): ("pack", "d"),
                ("data.partner_motions", "deal_id"): ("motion", "d"),
                ("data.activities", "sav_id"): ("act_sav", "s"),
                ("data.funnel", "sav_id"): ("funnel_other", "s"),
                ("data.internal_funnel", "sav_id"): ("internal", "s"),
            }
            for (table, col), (tag, pname) in key.items():
                if table in sql and col in sql:
                    return Res([{"n": self.counts.get((tag, p[pname]), 0)}])
            raise AssertionError(f"unrouted count SQL: {sql!r}")
        if "JOIN data.influence_events" in sql:
            return Res([dict(r) for r in self.members_influence.get(p["s"], [])])
        if "FROM data.members" in sql:
            return Res([dict(r) for r in self.members_vertical])
        raise AssertionError(f"unexpected SQL in signals test: {sql!r}")


class SigDB:
    def __init__(self, state: SigState) -> None:
        self.state = state

    async def __aenter__(self) -> "SigDB":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def execute(self, stmt: Any, params: dict | None = None) -> Res:
        return self.state.respond(str(stmt), params)

    async def commit(self) -> None:
        return None


class FakeAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def write(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


class SettingsRuntime:
    """Missing keys raise -> the consumer's `_setting` falls back to defaults."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values = dict(values or {})

    async def get(self, key: str) -> Any:
        if key in self.values:
            return self.values[key]
        raise KeyError(key)


@pytest.fixture
def state() -> SigState:
    return SigState()


@pytest_asyncio.fixture
async def redis():  # type: ignore[no-untyped-def]
    client = fakeredis.aioredis.FakeRedis()
    try:
        yield client
    finally:
        await client.aclose()


def make_consumer(
    state: SigState,
    redis: Any,
    runtime: Any = None,
    audit: FakeAudit | None = None,
) -> tuple[SignalsConsumer, FakeAudit]:
    audit = audit if audit is not None else FakeAudit()
    consumer = SignalsConsumer(
        lambda: SigDB(state), redis, audit, runtime, outgoing_maxlen=100
    )
    return consumer, audit


async def emit(redis: Any, kind: str, **over: str) -> None:
    fields = {
        "kind": kind, "deal_id": "", "sav_id": "", "from_stage": "",
        "to_stage": "", "request_id": "req-sig", "ts": "2026-07-07T09:00:00+00:00",
    }
    fields.update(over)
    await redis.xadd(SIGNALS_STREAM, fields)


async def drain(consumer: SignalsConsumer) -> int:
    await consumer._ensure_group()
    return await consumer.poll_once()


async def outgoing(redis: Any) -> list[dict[str, str]]:
    out = []
    for _eid, raw in await redis.xrange("queue:outgoing"):
        out.append({k.decode(): v.decode() for k, v in raw.items()})
    return out


async def pending_count(redis: Any) -> int:
    info = await redis.xpending(SIGNALS_STREAM, SIGNALS_GROUP)
    return int(info["pending"])


def won_funnel_row() -> dict[str, Any]:
    return {
        "se_email": "sara@cisco.com", "account_name": "DEWA",
        "opportunity_name": "SD-WAN Refresh", "amount_usd": 480000,
        "vertical": "utilities",
    }


# ── playbook #2: closed_won → win-story tee-up DM ────────────────────────────


async def test_closed_won_without_story_sends_one_dm(state, redis) -> None:
    state.funnel_rows["D-100"] = won_funnel_row()
    state.counts.update({
        ("act_deal", "D-100"): 9, ("asset", "D-100"): 2,
        ("pack", "D-100"): 1, ("motion", "D-100"): 1,
    })
    consumer, audit = make_consumer(state, redis)
    await emit(redis, "closed_won", deal_id="D-100", sav_id="S-1",
               from_stage="4_negotiate", to_stage="5_closed_won")

    assert await drain(consumer) == 1

    (dm,) = await outgoing(redis)
    assert dm["to_person_email"] == "sara@cisco.com"
    assert dm["request_id"] == "req-sig"
    md = dm["markdown"]
    assert "DEWA" in md
    assert "**SD-WAN Refresh** (D-100, $480,000) just closed won." in md
    assert "- **9** activities" in md
    assert "- **2** asset uses" in md
    assert "- **1** vertical-pack pulls" in md
    assert "- **1** partner motions" in md
    # The exact call to action, as the LAST line.
    assert md.splitlines()[-1] == "Reply: **save win story for D-100**"

    assert state.nudge_writes == [{"r": "wonstory_dm", "k": "deal:D-100"}]
    (a,) = audit.calls
    assert a["action"] == "signal_dm"
    assert a["result"] == "ok"
    assert a["resource"] == "deal:D-100"
    assert await pending_count(redis) == 0  # ACKed


async def test_closed_won_with_existing_story_sends_nothing(state, redis) -> None:
    state.win_story_deals.add("D-100")
    state.funnel_rows["D-100"] = won_funnel_row()
    consumer, audit = make_consumer(state, redis)
    await emit(redis, "closed_won", deal_id="D-100", sav_id="S-1")

    assert await drain(consumer) == 1

    assert await outgoing(redis) == []
    assert state.nudge_writes == []
    assert audit.calls == []
    assert await pending_count(redis) == 0  # still ACKed


async def test_cooldown_suppresses_second_dm(state, redis) -> None:
    state.funnel_rows["D-100"] = won_funnel_row()
    consumer, audit = make_consumer(state, redis)

    await emit(redis, "closed_won", deal_id="D-100")
    await drain(consumer)
    await emit(redis, "closed_won", deal_id="D-100")  # re-import, same deal
    await drain(consumer)

    assert len(await outgoing(redis)) == 1  # only the first fired
    assert len(state.nudge_writes) == 1
    assert len(audit.calls) == 1
    assert await pending_count(redis) == 0


async def test_closed_won_without_deal_id_is_skipped(state, redis) -> None:
    consumer, audit = make_consumer(state, redis)
    await emit(redis, "closed_won", deal_id="", sav_id="S-1")
    assert await drain(consumer) == 1
    assert await outgoing(redis) == []
    assert audit.calls == []


# ── playbook #10: new_deal batch → cold-deal triage post ─────────────────────


async def test_cold_new_deals_get_one_grouped_space_post(state, redis) -> None:
    # D-201: funnel row already ingested (vertical match -> a contact).
    state.funnel_rows["D-201"] = {
        "se_email": "omar@cisco.com", "account_name": "FirstGulf",
        "opportunity_name": "Core Refresh", "amount_usd": 250000,
        "vertical": "banking",
    }
    state.members_vertical = [{"member_id": "MBR-042", "full_name": "Aisha Rahman"}]
    # D-202: not ingested yet, no members anywhere -> no community coverage.
    consumer, audit = make_consumer(
        state, redis,
        runtime=SettingsRuntime({"notifications.governance_space_id": "ROOM1"}),
    )
    await emit(redis, "new_deal", deal_id="D-201", sav_id="S-201")
    await emit(redis, "new_deal", deal_id="D-202", sav_id="S-202")

    assert await drain(consumer) == 2

    (post,) = await outgoing(redis)  # ONE grouped post for the whole batch
    assert post["to_room_id"] == "ROOM1"
    md = post["markdown"]
    assert md.splitlines()[0] == "## 🧊 Cold-deal triage"
    assert (
        "- **FirstGulf** — D-201 ($250,000) — "
        "nearest contacts: MBR-042 (Aisha Rahman)" in md
    )
    assert "- **S-202** — D-202 — no community coverage" in md

    assert state.nudge_writes == [
        {"r": "colddeal", "k": "deal:D-201"},
        {"r": "colddeal", "k": "deal:D-202"},
    ]
    (a,) = audit.calls
    assert a["action"] == "signal_triage"
    assert a["result"] == "ok"
    assert a["resource"] == "deal:D-201,deal:D-202"
    assert a["payload"]["deals"] == ["D-201", "D-202"]
    assert await pending_count(redis) == 0


async def test_warm_new_deal_sends_nothing(state, redis) -> None:
    # Recent activities on the SAV -> not cold; prior pipeline also warms.
    state.counts[("act_sav", "S-301")] = 4
    consumer, audit = make_consumer(
        state, redis,
        runtime=SettingsRuntime({"notifications.governance_space_id": "ROOM1"}),
    )
    await emit(redis, "new_deal", deal_id="D-301", sav_id="S-301")

    assert await drain(consumer) == 1
    assert await outgoing(redis) == []
    assert state.nudge_writes == []
    assert audit.calls == []
    assert await pending_count(redis) == 0


async def test_prior_pipeline_on_sav_is_not_cold(state, redis) -> None:
    state.counts[("funnel_other", "S-302")] = 1  # another deal on the SAV
    consumer, audit = make_consumer(
        state, redis,
        runtime=SettingsRuntime({"notifications.governance_space_id": "ROOM1"}),
    )
    await emit(redis, "new_deal", deal_id="D-302", sav_id="S-302")
    await drain(consumer)
    assert await outgoing(redis) == []
    assert audit.calls == []


async def test_no_channel_skips_without_burning_cooldown(state, redis) -> None:
    # Cold deal, but no governance space and DMs off -> nothing sent AND no
    # nudge_log write, so the first configured scan still fires.
    consumer, audit = make_consumer(state, redis)  # runtime=None: space "", dm off
    await emit(redis, "new_deal", deal_id="D-401", sav_id="S-401")

    assert await drain(consumer) == 1
    assert await outgoing(redis) == []
    assert state.nudge_writes == []
    assert audit.calls == []
    assert await pending_count(redis) == 0  # ACKed regardless


# ── kill switch + resilience ─────────────────────────────────────────────────


async def test_kill_switch_off_never_reads_the_stream() -> None:
    redis = RecordingRedis()
    consumer, _ = make_consumer(
        SigState(), redis, runtime=FlagRuntime({"features.signals_enabled": False})
    )
    task = asyncio.create_task(consumer._loop())
    await asyncio.sleep(0.05)
    consumer._stop.set()
    await asyncio.wait_for(task, timeout=2.0)
    # Pause semantics: no read, no ACK — signals wait in the stream.
    assert redis.xreadgroup_calls == []


@pytest.mark.parametrize("runtime", [None, FlagRuntime(boom=True)])
async def test_kill_switch_fails_open(runtime: Any) -> None:
    consumer, _ = make_consumer(SigState(), None, runtime=runtime)
    redis = RecordingRedis(stop_after_read=consumer._stop)
    consumer.redis = redis
    await asyncio.wait_for(consumer._loop(), timeout=2.0)
    assert len(redis.xreadgroup_calls) == 1


async def test_handler_exception_is_acked_and_loop_continues(state, redis) -> None:
    state.funnel_rows["D-100"] = won_funnel_row()
    consumer, audit = make_consumer(state, redis)

    orig = consumer._handle_closed_won

    async def flaky(fields: dict[str, str]) -> None:
        if fields["deal_id"] == "D-BAD":
            raise RuntimeError("boom")
        await orig(fields)

    consumer._handle_closed_won = flaky  # type: ignore[method-assign]

    await emit(redis, "closed_won", deal_id="D-BAD")
    await emit(redis, "closed_won", deal_id="D-100")
    assert await drain(consumer) == 2

    # The bad signal is ACKed (never redelivered), its neighbor still handled.
    assert await pending_count(redis) == 0
    (dm,) = await outgoing(redis)
    assert dm["to_person_email"] == "sara@cisco.com"

    # And the loop keeps consuming afterwards.
    await emit(redis, "closed_won", deal_id="D-BAD")
    assert await consumer.poll_once() == 1
    assert await pending_count(redis) == 0


async def test_stage_change_is_a_no_op(state, redis) -> None:
    consumer, audit = make_consumer(state, redis)
    await emit(redis, "stage_change", deal_id="D-500", sav_id="S-500",
               from_stage="1_prospect", to_stage="3_negotiate")
    assert await drain(consumer) == 1
    assert await outgoing(redis) == []
    assert audit.calls == []
    assert await pending_count(redis) == 0
