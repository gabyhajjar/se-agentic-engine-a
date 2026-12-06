"""GET /v1/taxonomies — active-values-only vocabulary exposure.

Real code: extapi.taxonomies.list_taxonomies + the routes. Faked: the DB
session (canned rows for the two SELECTs, in execution order) + key
resolution.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from se_engine.extapi.taxonomies import list_taxonomies

from .conftest import build_app, install_resolver


class _Cursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> "_Cursor":
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows


class _Session:
    """Pops one canned payload per execute (values SELECT first, registry second)."""

    def __init__(self, payloads: list[list[dict[str, Any]]]) -> None:
        self._payloads = payloads

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> _Cursor:
        return _Cursor(self._payloads.pop(0))


def _factory(values: list[dict[str, Any]], registry: list[dict[str, Any]]) -> Any:
    def make() -> _Session:
        return _Session([list(values), list(registry)])

    return make


_VALUES = [
    {"taxonomy": "funnel_stage", "value": "prospect", "sort": 1},
    {"taxonomy": "funnel_stage", "value": "won", "sort": 2},
    {"taxonomy": "severity", "value": "p1", "sort": 1},
]

_REGISTRY = [
    {
        "engine": "1-pipeline-activities-be",
        "columns": json.dumps([{"name": "stage", "taxonomy": "funnel_stage"}]),
    },
    {"engine": None, "columns": json.dumps([{"name": "sev", "taxonomy": "severity"}])},
]


async def test_groups_active_values_and_used_by() -> None:
    out = await list_taxonomies(_factory(_VALUES, _REGISTRY))
    assert out == {
        "funnel_stage": {
            "values": ["prospect", "won"],
            "used_by": ["1-pipeline-activities-be"],
        },
        "severity": {"values": ["p1"], "used_by": []},
    }


async def test_single_taxonomy_and_unknown() -> None:
    out = await list_taxonomies(_factory(_VALUES, _REGISTRY), "severity")
    assert out == {"severity": {"values": ["p1"], "used_by": []}}
    assert await list_taxonomies(_factory(_VALUES, _REGISTRY), "nope") is None


def test_route_serves_vocabulary(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    app = build_app()
    app.state.session_factory = _factory(_VALUES, _REGISTRY)
    client = TestClient(app)
    r = client.get(
        "/v1/taxonomies", headers={"Authorization": "Bearer read"}
    )
    assert r.status_code == 200
    assert r.json()["taxonomies"]["funnel_stage"]["values"] == ["prospect", "won"]

    r = client.get(
        "/v1/taxonomies/nope", headers={"Authorization": "Bearer read"}
    )
    assert r.status_code == 404
