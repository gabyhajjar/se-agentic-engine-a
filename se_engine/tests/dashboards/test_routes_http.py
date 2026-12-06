"""Request-level tests for the dashboard routes: auth on every endpoint,
CSP on the real HTML response, template escaping of hostile strings, the
render-time vega re-guard, and the drill endpoint's full request semantics
(temporal normalization, multi-column segment pinning, ?p_* params,
truncation + MAX_LIMIT clamp).

These run the REAL router + Jinja template against a fake loader/registry/
fetcher — no Postgres or Redis.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import se_engine.dashboards.renderer as renderer_mod
import se_engine.dashboards.routes as routes_mod
from se_engine.dashboards.errors import NotFound
from se_engine.dashboards.loader import LoadedDashboard
from se_engine.dashboards.schemas import DashboardSpec
from se_engine.secure_query.schemas import MAX_LIMIT
from se_engine.tokens import make_token

SECRET = "test-secret"
DASH_ID = "11111111-1111-1111-1111-111111111111"
OTHER_ID = "22222222-2222-2222-2222-222222222222"

FUNNEL_COLUMNS = {
    "stage": "TEXT",
    "region": "TEXT",
    "quarter": "TEXT",
    "close_date": "DATE",
    "value": "NUMERIC",
    "owner_email": "TEXT",
}


def _entry():
    return SimpleNamespace(
        columns=[
            SimpleNamespace(name=n, sql_type=t) for n, t in FUNNEL_COLUMNS.items()
        ],
        last_synced_at=None,
    )


class FakeRegistry:
    def get(self, name: str):
        if name != "funnel":
            raise KeyError(name)
        return _entry()


def _spec(**overrides) -> DashboardSpec:
    base = {
        "title": "Pipeline",
        "description": "",
        "rows": [
            {
                "blocks": [
                    {
                        "type": "chart",
                        "title": "Deals by stage",
                        "chart_spec": {
                            "chart_kind": "bar",
                            "query": {
                                "table": "funnel",
                                "group_by": ["stage"],
                                "metrics": [
                                    {"column": "value", "agg": "sum", "alias": "sum_value"}
                                ],
                            },
                            "x": "stage",
                            "y": "sum_value",
                        },
                    }
                ]
            }
        ],
        "params": [],
        "visibility": "public",
        "persistent": True,
    }
    base.update(overrides)
    return DashboardSpec.model_validate(base)


def _dash(spec: DashboardSpec, *, visibility="public", expires_at=None) -> LoadedDashboard:
    return LoadedDashboard(
        id=DASH_ID,
        owner_user_id=1,
        visibility=visibility,
        persistent=expires_at is None,
        expires_at=expires_at,
        spec=spec,
    )


@pytest.fixture
def harness(monkeypatch):
    """TestClient over the real router; yields (client, state) where state
    lets a test swap the dashboard, canned rows, and inspect captured
    queries."""
    state = SimpleNamespace(
        dash=_dash(_spec()),
        rows=[{"stage": "propose", "sum_value": 10.0}],
        queries=[],
        drill_row_limit=200,
    )

    async def fake_load(factory, dashboard_id):
        if dashboard_id != DASH_ID:
            raise NotFound(f"dashboard {dashboard_id} not found")
        return state.dash

    async def fake_fetch(factory, table_registry, query, cache):
        state.queries.append(query)
        return [dict(r) for r in state.rows]

    async def fake_refresh(factory, table_registry):
        return None

    monkeypatch.setattr(routes_mod, "load_dashboard", fake_load)
    monkeypatch.setattr(routes_mod, "_fetch_rows", fake_fetch)
    monkeypatch.setattr(routes_mod, "_refresh_registry", fake_refresh)
    monkeypatch.setattr(renderer_mod, "_fetch_rows", fake_fetch)
    monkeypatch.setattr(renderer_mod, "_refresh_registry", fake_refresh)

    app = FastAPI()
    app.state.settings = SimpleNamespace(
        DASHBOARD_URL_SECRET=SECRET,
        DASHBOARD_TOKEN_TTL_DAYS=30,
        DASHBOARDS_RENDERER="vega",
        PLOTLY_CDN_URL="https://cdn.plot.ly/plotly-2.35.2.min.js",
        RENDER_BLOCK_CONCURRENCY=4,
        DRILL_ROW_LIMIT=state.drill_row_limit,
    )
    app.state.session_factory = None
    app.state.table_registry = FakeRegistry()
    app.state.cache = None
    app.include_router(routes_mod.router)

    client = TestClient(app)
    state.app = app
    return client, state


def _token(dashboard_id: str = DASH_ID) -> str:
    return make_token(SECRET, dashboard_id=dashboard_id, owner_user_id=1)


# ── auth: private dashboards need a valid, id-bound token on EVERY route ────


def test_private_dashboard_requires_token_on_all_routes(harness) -> None:
    client, state = harness
    state.dash = _dash(_spec(visibility="private"), visibility="private")
    for path in (
        f"/dash/{DASH_ID}",
        f"/dash/{DASH_ID}/data",
        f"/dash/{DASH_ID}/block/0-0/rows",
    ):
        r = client.get(path)
        assert r.status_code == 403, path
        assert r.json()["code"] == "denied"


def test_private_dashboard_valid_token_ok_on_all_routes(harness) -> None:
    client, state = harness
    state.dash = _dash(_spec(visibility="private"), visibility="private")
    t = _token()
    assert client.get(f"/dash/{DASH_ID}?t={t}").status_code == 200
    assert client.get(f"/dash/{DASH_ID}/data?t={t}").status_code == 200
    assert client.get(f"/dash/{DASH_ID}/block/0-0/rows?t={t}").status_code == 200


def test_token_for_another_dashboard_is_rejected(harness) -> None:
    client, state = harness
    state.dash = _dash(_spec(visibility="private"), visibility="private")
    t = _token(OTHER_ID)
    for path in (
        f"/dash/{DASH_ID}?t={t}",
        f"/dash/{DASH_ID}/data?t={t}",
        f"/dash/{DASH_ID}/block/0-0/rows?t={t}",
    ):
        assert client.get(path).status_code == 403, path


def test_public_dashboard_needs_no_token(harness) -> None:
    client, _ = harness
    assert client.get(f"/dash/{DASH_ID}").status_code == 200
    assert client.get(f"/dash/{DASH_ID}/block/0-0/rows").status_code == 200


def test_expired_dashboard_is_410_on_all_routes(harness) -> None:
    client, state = harness
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    state.dash = _dash(_spec(), expires_at=past)
    for path in (
        f"/dash/{DASH_ID}",
        f"/dash/{DASH_ID}/data",
        f"/dash/{DASH_ID}/block/0-0/rows",
    ):
        r = client.get(path)
        assert r.status_code == 410, path
        assert r.json()["code"] == "expired"


def test_unknown_dashboard_is_404(harness) -> None:
    client, _ = harness
    assert client.get(f"/dash/{OTHER_ID}").status_code == 404


# ── CSP: asserted on the actual HTML response, not just the helper ──────────


def test_csp_header_on_html_response(harness) -> None:
    client, _ = harness
    r = client.get(f"/dash/{DASH_ID}")
    assert r.status_code == 200
    csp = r.headers["Content-Security-Policy"]
    assert "script-src 'self' 'unsafe-inline'" in csp
    assert "unsafe-eval" not in csp
    assert "cdn.plot.ly" not in csp
    assert "frame-ancestors 'none'" in csp
    assert r.headers["X-Content-Type-Options"] == "nosniff"


# ── template escaping of hostile chat-authored strings ──────────────────────

HOSTILE = "<script>alert(1)</script>"


def test_hostile_title_and_description_are_escaped(harness) -> None:
    client, state = harness
    spec = _spec(title=HOSTILE, description='"><img src=x onerror=alert(2)>')
    state.dash = _dash(spec)
    r = client.get(f"/dash/{DASH_ID}")
    assert r.status_code == 200
    assert HOSTILE not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text
    assert "<img src=x onerror" not in r.text


def test_hostile_block_title_and_payload_are_escaped(harness) -> None:
    client, state = harness
    spec = _spec()
    spec.rows[0].blocks[0].title = "'</div>" + HOSTILE
    state.dash = _dash(spec)
    r = client.get(f"/dash/{DASH_ID}")
    assert r.status_code == 200
    # both the <h3> interpolation and the data-block tojson attribute must
    # neutralize the markup — no raw script tag may survive anywhere
    assert HOSTILE not in r.text


# ── render-time re-guard of stored vega fragments (defense in depth) ────────


def test_stored_forbidden_vega_fragment_renders_as_error_block(harness) -> None:
    client, state = harness
    spec = _spec()
    raw = spec.model_dump()
    raw["rows"][0]["blocks"][0] = {
        "type": "chart",
        "title": "Sneaky",
        "vega_spec": {
            "query": {"table": "funnel", "filters": []},
            # bypassed create validation (e.g. edited directly in the DB):
            # the render path must still refuse to ship it to the browser
            "vega_lite": {"mark": "bar", "data": {"url": "https://evil.example/x.json"}},
        },
    }
    state.dash = _dash(DashboardSpec.model_validate(raw))
    r = client.get(f"/dash/{DASH_ID}")
    assert r.status_code == 200
    assert "evil.example" not in r.text
    assert '"error":' in r.text  # the block degraded to an error card


# ── drill request semantics ──────────────────────────────────────────────────


def _date_chart_spec() -> DashboardSpec:
    return _spec(
        rows=[
            {
                "blocks": [
                    {
                        "type": "chart",
                        "chart_spec": {
                            "chart_kind": "bar",
                            "query": {
                                "table": "funnel",
                                "group_by": ["close_date"],
                                "metrics": [
                                    {"column": "value", "agg": "sum", "alias": "sum_value"}
                                ],
                            },
                            "x": "close_date",
                            "y": "sum_value",
                        },
                    }
                ]
            }
        ]
    )


def test_drill_normalizes_epoch_ms_for_date_columns(harness) -> None:
    client, state = harness
    state.dash = _dash(_date_chart_spec())
    # 2026-07-01T00:00:00Z in epoch ms — what vega's temporal datum contains
    r = client.get(f"/dash/{DASH_ID}/block/0-0/rows?v=1782864000000")
    assert r.status_code == 200
    q = state.queries[-1]
    assert q.filters[-1].column == "close_date"
    assert q.filters[-1].value == "2026-07-01"
    assert r.json()["values"] == {"close_date": "2026-07-01"}


def test_drill_pins_all_group_by_columns_of_the_clicked_segment(harness) -> None:
    client, state = harness
    state.dash = _dash(
        _spec(
            rows=[
                {
                    "blocks": [
                        {
                            "type": "chart",
                            "chart_spec": {
                                "chart_kind": "stacked",
                                "query": {
                                    "table": "funnel",
                                    "group_by": ["region", "quarter"],
                                    "metrics": [
                                        {"column": "value", "agg": "sum", "alias": "sum_value"}
                                    ],
                                },
                                "x": "quarter",
                                "y": "sum_value",
                                "color": "region",
                            },
                        }
                    ]
                }
            ]
        )
    )
    r = client.get(f"/dash/{DASH_ID}/block/0-0/rows?v=Q3&g_region=EMEA")
    assert r.status_code == 200
    q = state.queries[-1]
    assert {(f.column, f.value) for f in q.filters} == {("region", "EMEA"), ("quarter", "Q3")}


def test_drill_rejects_g_params_outside_the_stored_group_by(harness) -> None:
    client, _ = harness
    r = client.get(f"/dash/{DASH_ID}/block/0-0/rows?v=propose&g_owner_email=x")
    assert r.status_code == 400
    assert r.json()["code"] == "not_drillable"


def test_drill_applies_active_page_params(harness) -> None:
    client, state = harness
    state.dash = _dash(
        _spec(
            params=[
                {"name": "region", "table": "funnel", "column": "region", "op": "eq"}
            ]
        )
    )
    r = client.get(f"/dash/{DASH_ID}/block/0-0/rows?v=propose&p_region=EMEA")
    assert r.status_code == 200
    q = state.queries[-1]
    assert ("region", "EMEA") in {(f.column, f.value) for f in q.filters}


def test_drill_truncation_flag(harness) -> None:
    client, state = harness
    state.app.state.settings.DRILL_ROW_LIMIT = 2
    state.rows = [{"stage": s, "sum_value": 1.0} for s in ("a", "b", "c")]
    r = client.get(f"/dash/{DASH_ID}/block/0-0/rows?v=propose")
    body = r.json()
    assert body["truncated"] is True
    assert len(body["rows"]) == 2
    assert body["limit"] == 2


def test_drill_limit_clamped_below_secure_query_max(harness) -> None:
    client, state = harness
    # if the configured limit reached MAX_LIMIT, the +1 truncation sentinel
    # could never come back and `truncated` would silently lie
    state.app.state.settings.DRILL_ROW_LIMIT = MAX_LIMIT * 2
    r = client.get(f"/dash/{DASH_ID}/block/0-0/rows?v=propose")
    assert r.status_code == 200
    assert state.queries[-1].limit == MAX_LIMIT  # (MAX_LIMIT - 1) + 1 sentinel
    assert r.json()["limit"] == MAX_LIMIT - 1


# ── runtime-settings override of renderer + drill limit ─────────────────────


class _FakeRS:
    """Minimal RuntimeSettings stand-in: a dict-backed async get()."""

    def __init__(self, values: dict) -> None:
        self.values = values

    async def get(self, key: str):
        return self.values[key]


def test_drill_limit_read_from_runtime_settings(harness) -> None:
    """dashboards.drill_row_limit override wins over the env DRILL_ROW_LIMIT."""
    client, state = harness
    state.app.state.settings.DRILL_ROW_LIMIT = 200  # env baseline
    state.app.state.runtime_settings = _FakeRS({"dashboards.drill_row_limit": 2})
    state.rows = [{"stage": s, "sum_value": 1.0} for s in ("a", "b", "c")]
    body = client.get(f"/dash/{DASH_ID}/block/0-0/rows?v=propose").json()
    assert body["limit"] == 2 and body["truncated"] is True
    assert len(body["rows"]) == 2


async def test_renderer_and_limit_helpers_prefer_runtime_settings() -> None:
    from types import SimpleNamespace as NS

    import se_engine.dashboards.routes as rt

    req = NS(app=NS(state=NS(
        settings=NS(DASHBOARDS_RENDERER="vega", DRILL_ROW_LIMIT=200),
        runtime_settings=_FakeRS(
            {"dashboards.renderer": "plotly", "dashboards.drill_row_limit": 50}
        ),
    )))
    assert await rt._renderer(req) == "plotly"
    assert await rt._drill_limit(req) == 50
    # fallback to env when no runtime_settings on state
    req2 = NS(app=NS(state=NS(
        settings=NS(DASHBOARDS_RENDERER="vega", DRILL_ROW_LIMIT=200),
    )))
    assert await rt._renderer(req2) == "vega"
    assert await rt._drill_limit(req2) == 200


def test_dashboard_runtime_setting_defs_registered() -> None:
    from se_engine.runtime_settings import DEFINITIONS

    r = DEFINITIONS["dashboards.renderer"]
    assert r.choices == ("vega", "plotly") and r.default == "vega"
    assert r.env_var == "DASHBOARDS_RENDERER"
    d = DEFINITIONS["dashboards.drill_row_limit"]
    assert d.value_type == "int" and d.default == 200 and d.max_value == 9999
