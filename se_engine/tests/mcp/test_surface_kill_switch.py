"""The whole-surface kill switch ``features.mcp_enabled``: off means ``tools/list``
advertises nothing and ``tools/call`` is refused with the SAME sanitized isError
shape an authz denial produces (message "MCP surface disabled"). Fail-open: no
``runtime_settings`` on app.state, or a broken settings store, keeps the surface
fully up. Handshake methods (initialize/ping) are unaffected either way."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from .conftest import build_app, patch_handler, valid_token_resolver

_BEARER_OK = {"Authorization": "Bearer good"}
_SURFACE_OFF = {"features.mcp_enabled": False}


class FakeRuntime:
    """RuntimeSettings stand-in: canned flags, everything else enabled."""

    def __init__(self, flags: dict[str, bool] | None = None, boom: bool = False) -> None:
        self.flags = flags or {}
        self.boom = boom

    async def get(self, key: str) -> bool:
        if self.boom:
            raise RuntimeError("settings store down")
        return self.flags.get(key, True)


def _rpc(method: str, params: dict[str, Any] | None = None, msg_id: int = 1) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return body


def _patch_resolve(monkeypatch: Any) -> None:
    monkeypatch.setattr("se_engine.mcp.routes.resolve_token", valid_token_resolver())


def test_tools_list_empty_when_surface_disabled(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    app = build_app()
    app.state.runtime_settings = FakeRuntime(_SURFACE_OFF)
    client = TestClient(app)
    r = client.post("/mcp", json=_rpc("tools/list", {}), headers=_BEARER_OK)
    assert r.status_code == 200
    assert r.json()["result"]["tools"] == []


def test_tools_call_refused_when_surface_disabled(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    app = build_app()
    app.state.runtime_settings = FakeRuntime(_SURFACE_OFF)

    called = {"handler": False}

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        called["handler"] = True  # must NOT run while the surface is off
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)
    client = TestClient(app)
    r = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "list_tables", "arguments": {}}),
        headers=_BEARER_OK,
    )
    assert r.status_code == 200
    result = r.json()["result"]
    # Same sanitized isError shape as an authz denial.
    assert result["isError"] is True
    assert result["content"][0]["text"] == "MCP surface disabled"
    assert called["handler"] is False


def test_handshake_still_works_when_surface_disabled(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    app = build_app()
    app.state.runtime_settings = FakeRuntime(_SURFACE_OFF)
    client = TestClient(app)
    r = client.post("/mcp", json=_rpc("initialize", {}), headers=_BEARER_OK)
    assert r.status_code == 200
    assert "serverInfo" in r.json()["result"]


def test_surface_fails_open_without_runtime(monkeypatch: Any) -> None:
    # build_app sets no runtime_settings on state -> the full surface stays up.
    _patch_resolve(monkeypatch)
    client = TestClient(build_app())
    r = client.post("/mcp", json=_rpc("tools/list", {}), headers=_BEARER_OK)
    assert [t["name"] for t in r.json()["result"]["tools"]] == [
        "list_tables", "describe_table", "query_table", "aggregate", "get_dashboard",
    ]


def test_surface_fails_open_on_store_error(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    app = build_app()
    app.state.runtime_settings = FakeRuntime(boom=True)

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)
    client = TestClient(app)

    r = client.post("/mcp", json=_rpc("tools/list", {}), headers=_BEARER_OK)
    assert len(r.json()["result"]["tools"]) == 5

    r = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "list_tables", "arguments": {}}),
        headers=_BEARER_OK,
    )
    assert r.json()["result"]["isError"] is False
