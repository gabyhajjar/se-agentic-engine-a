"""Per-action kill switches on the MCP surface (W2): a disabled action vanishes
from ``tools/list`` and ``tools/call`` on it comes back as the SAME sanitized
"not permitted" shape an authz denial produces. Fail-open: a gateway without a
runtime-settings client (old stacks, these tests' default app) advertises and
dispatches everything."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from se_engine.actions import action_setting_key
from se_engine.mcp.tools import build_tool_specs, filter_enabled_specs

from .conftest import FakeAudit, FakeAuthz, build_app, patch_handler, valid_token_resolver

_BEARER_OK = {"Authorization": "Bearer good"}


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


# ── tools/list filtering ─────────────────────────────────────────────────────


def test_tools_list_omits_disabled_action(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    app = build_app()
    app.state.runtime_settings = FakeRuntime(
        {action_setting_key("query_table"): False}
    )
    client = TestClient(app)
    r = client.post("/mcp", json=_rpc("tools/list", {}), headers=_BEARER_OK)
    assert r.status_code == 200
    names = [t["name"] for t in r.json()["result"]["tools"]]
    assert "query_table" not in names
    assert names == ["list_tables", "describe_table", "aggregate", "get_dashboard"]


def test_tools_list_full_when_runtime_absent(monkeypatch: Any) -> None:
    # build_app sets no runtime_settings on state -> fail open, full surface.
    _patch_resolve(monkeypatch)
    client = TestClient(build_app())
    r = client.post("/mcp", json=_rpc("tools/list", {}), headers=_BEARER_OK)
    names = [t["name"] for t in r.json()["result"]["tools"]]
    assert names == ["list_tables", "describe_table", "query_table", "aggregate", "get_dashboard"]


async def test_filter_enabled_specs_fails_open_on_store_error() -> None:
    specs = build_tool_specs(row_cap=100)
    assert await filter_enabled_specs(specs, FakeRuntime(boom=True)) == specs
    assert await filter_enabled_specs(specs, None) == specs


# ── tools/call rejection (sanitized like an authz denial) ────────────────────


def test_call_disabled_action_not_permitted_and_audited(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    audit = FakeAudit()
    app = build_app(audit=audit, authz=FakeAuthz(allow=True))
    app.state.runtime_settings = FakeRuntime(
        {action_setting_key("list_tables"): False}
    )

    called = {"handler": False}

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        called["handler"] = True  # must NOT run when the kill switch is off
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)

    client = TestClient(app)
    r = client.post(
        "/mcp", json=_rpc("tools/call", {"name": "list_tables", "arguments": {}}), headers=_BEARER_OK
    )
    assert r.status_code == 200
    result = r.json()["result"]
    # Same sanitized shape as the authz denial in test_server.py.
    assert result["isError"] is True
    assert "not permitted" in result["content"][0]["text"]
    assert called["handler"] is False
    denied = [c for c in audit.calls if c.get("result") == "denied"]
    assert len(denied) == 1
    assert denied[0]["error"] == "action disabled"


def test_call_enabled_action_still_dispatches(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    app = build_app()
    app.state.runtime_settings = FakeRuntime()  # everything enabled

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": [{"internal_name": "projects"}]}

    patch_handler(monkeypatch, "list_tables", fake)
    client = TestClient(app)
    r = client.post(
        "/mcp", json=_rpc("tools/call", {"name": "list_tables", "arguments": {}}), headers=_BEARER_OK
    )
    assert r.json()["result"]["isError"] is False
