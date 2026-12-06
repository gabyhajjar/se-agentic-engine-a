"""Daily Brief dashboard seed: the spec contract + the idempotent seeder.

The spec builder is tested for REAL against the create-side Pydantic contract
(`CreateDashboardInput`) and the vega guard — no DB, no fakes: if the builder
drifts from the dashboard schemas, these tests break before the demo does. The
seeder is tested with the usual seams (fake session op-log, patched
``write_audit_event`` / ``make_dashboard_url`` / ``dispatch``) so the
existing-row short-circuit and the recreate same-tx audit rule are observable.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

import se_engine.demo.dashboard_seed as seed_mod
from se_engine.dashboards.schemas import CreateDashboardInput, DashboardBlock
from se_engine.dashboards.vega_guard import validate_vega_lite
from se_engine.demo.dashboard_seed import (
    build_daily_brief_spec,
    ensure_daily_brief_dashboard,
)


def _blocks(spec: CreateDashboardInput) -> dict[str, DashboardBlock]:
    return {b.title: b for row in spec.rows for b in row.blocks}


def _filters(query: Any) -> list[tuple[str, str, Any]]:
    return [(f.column, f.op, f.value) for f in query.filters]


# ── build_daily_brief_spec: validates against the real create contract ───────


def test_spec_is_a_valid_public_persistent_dashboard() -> None:
    spec = CreateDashboardInput.model_validate(build_daily_brief_spec())

    assert spec.visibility == "public"
    assert spec.persistent is True
    blocks = [b for row in spec.rows for b in row.blocks]
    assert len(blocks) == 11

    tiles = [b for b in blocks if b.type == "metric"]
    assert [b.title for b in tiles] == [
        "SFDC Commit (quarter)",
        "SFDC Upside (quarter)",
        "Internal Pipeline Value",
        "Open Activities",
    ]
    assert all(b.metric_spec is not None for b in tiles)
    # USD tiles render compact (1.6M); the count tile keeps the plain number.
    assert [b.metric_spec.format for b in tiles] == ["compact"] * 3 + ["number"]
    # Every non-text block resolves to exactly one concrete spec.
    assert all(b.selected_spec() is not None for b in blocks)


def test_timeline_vega_fragment_passes_the_guard() -> None:
    spec = CreateDashboardInput.model_validate(build_daily_brief_spec())
    vega_blocks = [b for row in spec.rows for b in row.blocks if b.vega_spec is not None]
    assert [b.title for b in vega_blocks] == ["Open Activities Timeline"]
    # Must not raise: view-only fragment, no data/url/datasets anywhere.
    validate_vega_lite(vega_blocks[0].vega_spec.vega_lite)


def test_quarter_and_se_email_flow_into_the_right_filters() -> None:
    spec = CreateDashboardInput.model_validate(
        build_daily_brief_spec(quarter="FY27Q3", se_email="nour@cisco.com")
    )
    blocks = _blocks(spec)

    # Quarter scopes the two SFDC tiles and the pipeline chart…
    for title in ("SFDC Commit (quarter)", "SFDC Upside (quarter)"):
        assert ("fiscal_quarter", "eq", "FY27Q3") in _filters(blocks[title].metric_spec.query)
    assert ("fiscal_quarter", "eq", "FY27Q3") in _filters(
        blocks["SFDC Pipeline for the Quarter"].chart_spec.query
    )
    # …but not the internal-funnel tile (status='active' only).
    assert _filters(blocks["Internal Pipeline Value"].metric_spec.query) == [
        ("status", "eq", "active")
    ]

    # The SE's email scopes the activity tile, the timeline, and the TAC pie.
    assert ("owning_se_email", "eq", "nour@cisco.com") in _filters(
        blocks["Open Activities"].metric_spec.query
    )
    assert ("owning_se_email", "eq", "nour@cisco.com") in _filters(
        blocks["Open Activities Timeline"].vega_spec.query
    )
    assert ("owner_email", "eq", "nour@cisco.com") in _filters(
        blocks["TAC & CX — my open cases"].chart_spec.query
    )


# ── ensure_daily_brief_dashboard: seams ──────────────────────────────────────


class _Result:
    def __init__(self, first_row: Any = None, rowcount: int = 0) -> None:
        self._first = first_row
        self.rowcount = rowcount

    def first(self) -> Any:
        return self._first


class FakeSession:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def commit(self) -> None:
        self.state["ops"].append(("commit", None, self))

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        sql = " ".join(str(stmt).split())
        if sql.startswith("DELETE FROM app.dashboards"):
            self.state["ops"].append(("delete", params, self))
            return _Result(rowcount=self.state["delete_rowcount"])
        assert sql.startswith("SELECT id::text")
        self.state["ops"].append(("select", params, self))
        return _Result(self.state["row"])


class Ctx:
    """Minimal ActionContext stand-in (seeder touches these fields only)."""

    actor_email = "mgr@cisco.com"
    actor_user_id = 3
    request_id = "req-seed-1"
    audit_service = "worker"

    def __init__(self, state: dict[str, Any]) -> None:
        self.session_factory = lambda: FakeSession(state)


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "ops": [],  # (kind, payload, session) — same-tx ordering evidence
        "row": None,
        "delete_rowcount": 0,
        "audits": [],
        "urls": [],
        "dispatches": [],
        "dispatch_out": {"id": "new-1", "url": "http://dash/new-1?t=tok"},
        "settings": object(),
    }

    async def fake_audit(session: Any, **kwargs: Any) -> None:
        state["audits"].append(kwargs)
        state["ops"].append(("audit", kwargs, session))

    def fake_url(settings: Any, *, dashboard_id: str, owner_user_id: int) -> str:
        state["urls"].append((settings, dashboard_id, owner_user_id))
        return f"http://dash/{dashboard_id}?t=minted"

    async def fake_dispatch(name: str, spec: dict[str, Any], ctx: Any) -> dict[str, Any]:
        state["dispatches"].append((name, spec, ctx))
        return dict(state["dispatch_out"])

    monkeypatch.setattr(seed_mod, "write_audit_event", fake_audit)
    monkeypatch.setattr(seed_mod, "make_dashboard_url", fake_url)
    monkeypatch.setattr(seed_mod, "get_settings", lambda: state["settings"])
    monkeypatch.setattr(seed_mod, "dispatch", fake_dispatch)
    return state


async def test_existing_row_short_circuits_to_a_minted_url(patched: dict[str, Any]) -> None:
    patched["row"] = SimpleNamespace(id="dash-42")
    out = await ensure_daily_brief_dashboard(Ctx(patched))

    assert out == {"id": "dash-42", "url": "http://dash/dash-42?t=minted", "created": False}
    # URL minted through the canonical helper, signed for the seeding actor.
    assert patched["urls"] == [(patched["settings"], "dash-42", Ctx.actor_user_id)]
    # No recreate → the lookup is the ONLY statement; nothing created/audited.
    assert [op[0] for op in patched["ops"]] == ["select"]
    assert patched["ops"][0][1] == {"t": "Daily Brief"}
    assert patched["dispatches"] == []
    assert patched["audits"] == []


async def test_recreate_deletes_audits_before_commit_then_creates(
    patched: dict[str, Any],
) -> None:
    patched["delete_rowcount"] = 2
    out = await ensure_daily_brief_dashboard(
        Ctx(patched),
        title="Daily Brief v2",
        quarter="FY27Q1",
        se_email="nour@cisco.com",
        recreate=True,
    )

    # Hard rule made observable: DELETE → audit → commit, one session, audit
    # strictly before the commit; the survivor lookup follows on that session.
    assert [op[0] for op in patched["ops"]] == ["delete", "audit", "commit", "select"]
    delete_op, audit_op, commit_op, select_op = patched["ops"]
    assert delete_op[2] is audit_op[2] is commit_op[2] is select_op[2]
    assert delete_op[1] == {"t": "Daily Brief v2"}
    audit = patched["audits"][0]
    assert audit["action"] == "demo_dashboard_recreate"
    assert audit["result"] == "ok"
    assert audit["service"] == "worker"
    assert audit["resource"] == "app.dashboards"
    assert audit["actor_email"] == Ctx.actor_email
    assert audit["payload"] == {"title": "Daily Brief v2", "deleted": 2}

    # No surviving row → created through the real action pipeline, with the
    # overridden title and the parameterized filters in the dispatched spec.
    name, spec, _ctx = patched["dispatches"][0]
    assert name == "create_dashboard"
    assert spec["title"] == "Daily Brief v2"
    commit_filters = spec["rows"][0]["blocks"][0]["metric_spec"]["query"]["filters"]
    assert {"column": "fiscal_quarter", "op": "eq", "value": "FY27Q1"} in commit_filters
    assert out == {"id": "new-1", "url": "http://dash/new-1?t=tok", "created": True}
