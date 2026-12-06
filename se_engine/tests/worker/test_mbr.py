"""MBR exception ledger (Lane P): collect/compose ranking + cap, closure math
against a seeded snapshot, the no-channel and dry-run rules, the fail-open
CIRCUIT summary, and the ``/internal/mbr/run`` worker route.

Seams faked, signals-conftest style: the **session factory** is a
route-by-SQL responder over a mutable :class:`MbrState`; **redis** is
fakeredis (real stream semantics); the **rules engine** is a canned
``preview()`` stub; **audit** and **runtime** are recorders / canned dicts.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import fakeredis.aioredis
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from se_engine.sync.mbr import HEADING, MAX_EXCEPTIONS, MbrDigest
from se_engine.worker.routes import router


class Res:
    """One result object serving .scalar(), .mappings().first()/.all()."""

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


class MbrState:
    """Canned rows + recorders for every SQL the digest issues."""

    def __init__(self) -> None:
        self.enabled_rules: list[str] = []
        self.tiles: dict[str, Any] = {}
        self.snapshot: Any | None = None  # latest app.mbr_snapshots baseline
        self.snapshot_writes: list[dict[str, Any]] = []
        self.data_tables_missing = False  # simulate a pre-pilot stack

    def respond(self, sql: str, params: dict[str, Any] | None) -> Res:
        p = params or {}
        if "FROM app.rules" in sql:
            return Res([{"name": n} for n in self.enabled_rules])
        if "INSERT INTO app.mbr_snapshots" in sql:
            self.snapshot_writes.append(json.loads(p["b"]))
            return Res([])
        if "FROM app.mbr_snapshots" in sql:
            if self.snapshot is None:
                return Res([])
            return Res([{"baseline": self.snapshot}])
        if "FROM data." in sql:
            if self.data_tables_missing:
                raise RuntimeError('relation "data.x" does not exist')
            key = {
                "sum(amount_usd)": "open_funnel_usd",
                "sum(est_amount_usd)": "internal_active_usd",
                "forecast_category = 'commit'": "commit_deals",
                "status IN ('open', 'in_progress')": "partner_gaps_open",
                "closed_date >= :c": "partner_gaps_closed_30d",
                "avg(decided_date - requested_date)": "avg_handoff_cycle_days",
                "sum(time_saved_minutes)": "time_saved_minutes_30d",
            }
            for marker, tile in key.items():
                if marker in sql:
                    return Res([{"v": self.tiles.get(tile)}])
        raise AssertionError(f"unexpected SQL in mbr test: {sql!r}")


class MbrDB:
    def __init__(self, state: MbrState) -> None:
        self.state = state

    async def __aenter__(self) -> "MbrDB":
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
    """Missing keys raise -> the digest's `_setting` falls back to defaults."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values = dict(values or {})

    async def get(self, key: str) -> Any:
        if key in self.values:
            return self.values[key]
        raise KeyError(key)


class StubRulesEngine:
    """Canned ``preview()`` findings per rule; named rules raise."""

    def __init__(
        self,
        findings: dict[str, list[dict[str, Any]]],
        broken: set[str] | None = None,
    ) -> None:
        self.findings = findings
        self.broken = broken or set()
        self.previewed: list[str] = []

    async def preview(self, name: str) -> list[dict[str, Any]]:
        self.previewed.append(name)
        if name in self.broken:
            raise RuntimeError("boom")
        return [dict(f) for f in self.findings.get(name, [])]


class StubCircuit:
    def __init__(self, text: str | None = None, boom: bool = False) -> None:
        self.text = text
        self.boom = boom
        self.calls: list[dict[str, Any]] = []

    async def complete_internal(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.boom:
            raise RuntimeError("circuit down")
        return SimpleNamespace(text=self.text)


def finding(rule: str, key: str, *, escalation: bool = False) -> dict[str, Any]:
    marker = "🔴" if escalation else "⚪"
    return {
        "rule": rule, "entity_key": key, "line": f"{marker} {key} stalled",
        "owner_email": None, "escalation": escalation, "days": 3,
    }


@pytest.fixture
def state() -> MbrState:
    return MbrState()


@pytest_asyncio.fixture
async def redis():  # type: ignore[no-untyped-def]
    client = fakeredis.aioredis.FakeRedis()
    try:
        yield client
    finally:
        await client.aclose()


def make_digest(
    state: MbrState,
    redis: Any,
    *,
    runtime: Any = None,
    rules_engine: Any = None,
    circuit: Any = None,
) -> tuple[MbrDigest, FakeAudit]:
    audit = FakeAudit()
    digest = MbrDigest(
        lambda: MbrDB(state), redis, audit, runtime,
        rules_engine if rules_engine is not None else StubRulesEngine({}),
        circuit, outgoing_maxlen=100,
    )
    return digest, audit


async def outgoing(redis: Any) -> list[dict[str, str]]:
    out = []
    for _eid, raw in await redis.xrange("queue:outgoing"):
        out.append({k.decode(): v.decode() for k, v in raw.items()})
    return out


def exception_lines(markdown: str) -> list[str]:
    """The bullet lines between **Top exceptions** and **Pipeline tiles**."""
    lines = markdown.splitlines()
    start = lines.index("**Top exceptions**") + 1
    end = lines.index("**Pipeline tiles**")
    return [x for x in lines[start:end] if x.startswith("- ")]


# ── collect: findings ranking + per-rule fail-open ───────────────────────────


async def test_findings_rank_escalations_first_then_rule_sort(state, redis) -> None:
    state.enabled_rules = ["r1", "r2"]
    engine = StubRulesEngine({
        "r1": [finding("r1", f"r1:{i}") for i in range(1, 11)],
        "r2": [
            finding("r2", "r2:1", escalation=True),
            finding("r2", "r2:2"),
            finding("r2", "r2:3", escalation=True),
            finding("r2", "r2:4"),
        ],
    })
    digest, _ = make_digest(state, redis, rules_engine=engine)
    collected = await digest.collect()

    assert engine.previewed == ["r1", "r2"]  # rule sort order = load order
    keys = [f["entity_key"] for f in collected["findings"]]
    # Escalations first (their relative order kept), then rule-sort order.
    assert keys[:2] == ["r2:1", "r2:3"]
    assert keys[2:12] == [f"r1:{i}" for i in range(1, 11)]
    assert keys[12:] == ["r2:2", "r2:4"]


async def test_broken_rule_preview_is_tolerated(state, redis) -> None:
    state.enabled_rules = ["broken", "ok"]
    engine = StubRulesEngine(
        {"ok": [finding("ok", "ok:1")]}, broken={"broken"}
    )
    digest, _ = make_digest(state, redis, rules_engine=engine)
    collected = await digest.collect()
    assert [f["entity_key"] for f in collected["findings"]] == ["ok:1"]


# ── compose: cap at 12, tiles, closure line ──────────────────────────────────


async def test_compose_caps_exceptions_at_12_with_more_line(state, redis) -> None:
    state.enabled_rules = ["r1", "r2"]
    engine = StubRulesEngine({
        "r1": [finding("r1", f"r1:{i}") for i in range(1, 11)],
        "r2": [
            finding("r2", "r2:1", escalation=True),
            finding("r2", "r2:2"),
            finding("r2", "r2:3", escalation=True),
            finding("r2", "r2:4"),
        ],
    })
    digest, _ = make_digest(state, redis, rules_engine=engine)
    md = await digest.compose(await digest.collect())

    assert md.splitlines()[0].startswith(f"{HEADING} — ")
    shown = exception_lines(md)
    assert len(shown) == MAX_EXCEPTIONS
    assert shown[0] == "- 🔴 r2:1 stalled"
    assert shown[1] == "- 🔴 r2:3 stalled"
    assert "_+2 more — see the governance dashboard._" in md


async def test_compose_renders_tiles(state, redis) -> None:
    state.tiles = {
        "open_funnel_usd": 1_200_000, "internal_active_usd": 300_000,
        "commit_deals": 5, "partner_gaps_open": 7,
        "partner_gaps_closed_30d": 3, "avg_handoff_cycle_days": 6.5,
        "time_saved_minutes_30d": 420,
    }
    digest, _ = make_digest(state, redis)
    collected = await digest.collect()
    assert collected["tiles"] == state.tiles
    md = await digest.compose(collected)
    assert "- Open SFDC funnel: $1,200,000" in md
    assert "- Internal active pipeline: $300,000" in md
    assert "- Commit-forecast deals: 5" in md
    assert "- Partner gaps: 7 open / 3 closed in last 30d" in md
    assert "- Avg handoff cycle: 6.5d" in md
    assert "- Assistant time saved (last 30d): 420 min" in md
    assert "_No open exceptions — every rule came back clean._" in md


async def test_missing_data_tables_read_as_zero(state, redis) -> None:
    state.data_tables_missing = True  # fresh stack, no pilot tables yet
    digest, _ = make_digest(state, redis)
    collected = await digest.collect()
    assert collected["tiles"]["open_funnel_usd"] == 0
    assert collected["tiles"]["avg_handoff_cycle_days"] is None
    md = await digest.compose(collected)
    assert "- Open SFDC funnel: $0" in md
    assert "- Avg handoff cycle: no decided handoffs yet" in md


# ── closure math ─────────────────────────────────────────────────────────────


async def test_closure_math_against_seeded_snapshot(state, redis) -> None:
    state.snapshot = {
        "findings": [
            {"entity_key": k, "line": f"⚪ {k} stalled"}
            for k in ("a", "b", "c", "d")
        ],
        "tiles": {},
    }
    state.enabled_rules = ["r1"]
    # Only "b" is still open today -> 3 of 4 baseline exceptions resolved.
    engine = StubRulesEngine({"r1": [finding("r1", "b"), finding("r1", "new")]})
    digest, _ = make_digest(state, redis, rules_engine=engine)
    collected = await digest.collect()

    assert collected["closure"] == {
        "baseline_total": 4, "resolved": 3, "closure_rate": 0.75,
    }
    md = await digest.compose(collected)
    assert "**Decision closure**: of last MBR's 4 exceptions, 3 closed — 75%" in md


async def test_no_baseline_skips_closure_section(state, redis) -> None:
    state.snapshot = None
    digest, _ = make_digest(state, redis)
    collected = await digest.collect()
    assert collected["closure"] is None
    md = await digest.compose(collected)
    assert "Decision closure" not in md


# ── run: dry-run, real run, no-channel rule ──────────────────────────────────


async def test_dry_run_posts_nothing_and_takes_no_snapshot(state, redis) -> None:
    state.enabled_rules = ["r1"]
    engine = StubRulesEngine({"r1": [finding("r1", "x")]})
    digest, audit = make_digest(
        state, redis, rules_engine=engine,
        runtime=SettingsRuntime({"notifications.governance_space_id": "ROOM1"}),
    )
    result = await digest.run(dry_run=True, request_id="req-dry")

    assert result["posted"] is False
    assert result["markdown"].startswith(HEADING)
    assert await outgoing(redis) == []
    assert state.snapshot_writes == []
    assert audit.calls == []


async def test_run_posts_snapshots_and_audits(state, redis) -> None:
    state.enabled_rules = ["r1"]
    state.tiles = {"open_funnel_usd": 500_000}
    engine = StubRulesEngine({
        "r1": [finding("r1", "x", escalation=True), finding("r1", "y")],
    })
    digest, audit = make_digest(
        state, redis, rules_engine=engine,
        runtime=SettingsRuntime({"notifications.governance_space_id": "ROOM1"}),
    )
    result = await digest.run(request_id="req-mbr")

    assert result["posted"] is True
    (post,) = await outgoing(redis)
    assert post["to_room_id"] == "ROOM1"
    assert post["request_id"] == "req-mbr"
    assert post["markdown"] == result["markdown"]

    (snap,) = state.snapshot_writes
    assert snap["findings"] == [
        {"entity_key": "x", "line": "🔴 x stalled"},
        {"entity_key": "y", "line": "⚪ y stalled"},
    ]
    assert snap["tiles"]["open_funnel_usd"] == 500_000

    (a,) = audit.calls
    assert a["action"] == "mbr_digest"
    assert a["result"] == "ok"
    assert a["resource"] == "mbr:digest"
    assert a["request_id"] == "req-mbr"
    assert a["payload"]["findings"] == 2
    assert a["payload"]["escalations"] == 1
    assert a["payload"]["space_id"] == "ROOM1"


async def test_no_channel_returns_markdown_unposted(state, redis) -> None:
    state.enabled_rules = ["r1"]
    engine = StubRulesEngine({"r1": [finding("r1", "x")]})
    digest, audit = make_digest(state, redis, rules_engine=engine)  # no space id
    result = await digest.run(request_id="req-nochan")

    assert result["posted"] is False
    assert result["markdown"].startswith(HEADING)
    assert [f["entity_key"] for f in result["findings"]] == ["x"]
    # Nothing sent, no snapshot baseline burned, no audit.
    assert await outgoing(redis) == []
    assert state.snapshot_writes == []
    assert audit.calls == []


# ── CIRCUIT summary: one call, strictly fail-open ────────────────────────────


async def test_circuit_summary_lands_at_the_top(state, redis) -> None:
    circuit = StubCircuit(text="Risk one. Pipeline two. Closure three.")
    digest, _ = make_digest(state, redis, circuit=circuit)
    md = await digest.compose(await digest.collect(), request_id="req-c")

    lines = md.splitlines()
    assert lines[0].startswith(HEADING)
    assert lines[1] == "Risk one. Pipeline two. Closure three."
    assert lines[2] == ""
    assert len(circuit.calls) == 1  # exactly ONE complete_internal call
    assert circuit.calls[0]["request_id"] == "req-c"


async def test_circuit_error_keeps_plain_compose(state, redis) -> None:
    digest_plain, _ = make_digest(state, redis, circuit=None)
    digest_boom, _ = make_digest(state, redis, circuit=StubCircuit(boom=True))
    plain = await digest_plain.compose(await digest_plain.collect())
    boomed = await digest_boom.compose(await digest_boom.collect())
    assert boomed == plain  # fail-open: CIRCUIT is never a hard dependency


# ── POST /internal/mbr/run (worker route) ────────────────────────────────────


class _FakeDigest:
    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def run(self, *, dry_run: bool = False, request_id: str = "") -> dict[str, Any]:
        self.calls.append({"dry_run": dry_run, "request_id": request_id})
        return dict(self.result)


async def _apost(app: FastAPI, path: str, **kwargs: Any):  # type: ignore[no-untyped-def]
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        return await c.post(path, **kwargs)


async def test_route_runs_digest_and_returns_result() -> None:
    app = FastAPI()
    app.include_router(router)
    fake = _FakeDigest({
        "posted": True, "markdown": "## 📊 MBR exception ledger — 2026-07-07",
        "findings": [], "tiles": {}, "closure": None,
    })
    app.state.mbr_digest = fake

    r = await _apost(app, "/internal/mbr/run", json={"dry_run": True})
    assert r.status_code == 200
    assert r.json()["posted"] is True
    assert "X-Request-ID" in r.headers
    (call,) = fake.calls
    assert call["dry_run"] is True
    assert call["request_id"]  # the propagated/minted rid reaches the digest

    r = await _apost(app, "/internal/mbr/run")  # empty body -> real run
    assert r.status_code == 200
    assert fake.calls[1]["dry_run"] is False


async def test_route_503_when_digest_not_wired() -> None:
    app = FastAPI()
    app.include_router(router)
    r = await _apost(app, "/internal/mbr/run", json={})
    assert r.status_code == 503
