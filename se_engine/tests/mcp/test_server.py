"""End-to-end MCP endpoint tests over the REAL dispatch (validation + authz +
audit), faking only the DB (patched handler), authz decision, audit writer, and
token resolution — as the other se_engine tests fake their leaves.

Covers the P5 VERIFY matrix: valid token → tool JSON; unknown/expired → 401;
missing scope → 403; authz-glob denial → dispatch denies + audited; over-cap
`limit` clamped; write tool absent from the surface; every call audited.
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from .conftest import (
    FakeAudit,
    FakeAuthz,
    build_app,
    make_settings,
    patch_handler,
    valid_token_resolver,
)

_BEARER_OK = {"Authorization": "Bearer good"}


def _rpc(method: str, params: dict[str, Any] | None = None, msg_id: int = 1) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return body


def _patch_resolve(monkeypatch: Any, **kw: Any) -> None:
    monkeypatch.setattr("se_engine.mcp.routes.resolve_token", valid_token_resolver(**kw))


# ── handshake + discovery ────────────────────────────────────────────────────


def test_initialize_returns_server_info(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    client = TestClient(build_app())
    r = client.post("/mcp", json=_rpc("initialize", {}), headers=_BEARER_OK)
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["serverInfo"]["name"] == "se-engine-mcp"
    assert result["protocolVersion"]
    assert "tools" in result["capabilities"]


def test_tools_list_is_read_only_surface(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    client = TestClient(build_app())
    r = client.post("/mcp", json=_rpc("tools/list", {}), headers=_BEARER_OK)
    assert r.status_code == 200
    names = [t["name"] for t in r.json()["result"]["tools"]]
    assert names == ["list_tables", "describe_table", "query_table", "aggregate", "get_dashboard"]
    # No mutating tool is advertised.
    assert {"insert_row", "update_row", "delete_row", "create_dashboard"}.isdisjoint(names)
    for t in r.json()["result"]["tools"]:
        assert t["inputSchema"]["type"] == "object"


def test_tools_list_requires_auth() -> None:
    # No resolve patch needed: real resolve_token short-circuits on a missing bearer.
    client = TestClient(build_app())
    r = client.post("/mcp", json=_rpc("tools/list", {}))
    assert r.status_code == 401
    assert r.headers.get("WWW-Authenticate") == "Bearer"


# ── tools/call happy paths (return the action JSON) + audit ──────────────────


def test_call_list_tables_returns_action_json_and_audits(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    audit = FakeAudit()
    app = build_app(audit=audit, authz=FakeAuthz(allow=True))

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": [{"internal_name": "projects", "column_count": 3}]}

    patch_handler(monkeypatch, "list_tables", fake)

    client = TestClient(app)
    r = client.post(
        "/mcp", json=_rpc("tools/call", {"name": "list_tables", "arguments": {}}), headers=_BEARER_OK
    )
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"] == {"tables": [{"internal_name": "projects", "column_count": 3}]}
    # every call writes an audit row (the read breadcrumb) — result "ok"
    assert "ok" in audit.results()


def test_call_query_table_clamps_over_cap_limit(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    app = build_app(settings=make_settings(MCP_ROW_CAP=100))
    captured: dict[str, Any] = {}

    async def fake(ctx: Any, parsed: Any) -> dict[str, Any]:
        captured["limit"] = parsed.limit
        return {"table": parsed.table, "row_count": 0, "rows": []}

    patch_handler(monkeypatch, "query_table", fake)

    client = TestClient(app)
    r = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "query_table", "arguments": {"table": "projects", "limit": 99999}}),
        headers=_BEARER_OK,
    )
    assert r.status_code == 200
    assert r.json()["result"]["isError"] is False
    # the handler saw a clamped limit (<= advertised cap, well below MAX_LIMIT)
    assert captured["limit"] == 100


def test_call_query_table_serializes_decimal_and_date(monkeypatch: Any) -> None:
    # Regression: a real data.* table with NUMERIC (Decimal) / DATE columns must not
    # 500 the JSONResponse. structuredContent falls back to str (like the text block),
    # never raising "Object of type Decimal is not JSON serializable".
    import datetime
    from decimal import Decimal

    _patch_resolve(monkeypatch)
    app = build_app()

    async def fake(ctx: Any, parsed: Any) -> dict[str, Any]:
        return {
            "table": parsed.table,
            "row_count": 1,
            "rows": [{"Budget": Decimal("1234.56"), "StartDate": datetime.date(2025, 1, 15)}],
        }

    patch_handler(monkeypatch, "query_table", fake)

    client = TestClient(app)
    r = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "query_table", "arguments": {"table": "step6_demo", "limit": 2}}),
        headers=_BEARER_OK,
    )
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is False
    row = result["structuredContent"]["rows"][0]
    assert row["Budget"] == 1234.56  # Decimal -> float (clean JSON number, no "1.2E+5")
    assert row["StartDate"] == "2025-01-15"  # date -> ISO 8601


def test_call_aggregate_returns_action_json(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    audit = FakeAudit()
    app = build_app(audit=audit)

    async def fake(ctx: Any, parsed: Any) -> dict[str, Any]:
        return {"table": parsed.table, "row_count": 1, "rows": [{"count_": 5}]}

    patch_handler(monkeypatch, "aggregate", fake)

    client = TestClient(app)
    r = client.post(
        "/mcp",
        json=_rpc(
            "tools/call",
            {"name": "aggregate", "arguments": {"table": "projects", "metrics": [{"column": "*", "agg": "count"}]}},
        ),
        headers=_BEARER_OK,
    )
    assert r.status_code == 200
    body = r.json()["result"]
    assert body["isError"] is False
    assert body["structuredContent"]["rows"] == [{"count_": 5}]
    assert "ok" in audit.results()


# ── authz gate (dispatch-level, the real security boundary) ──────────────────


def test_call_denied_when_authz_globs_disallow(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    audit = FakeAudit()
    app = build_app(audit=audit, authz=FakeAuthz(allow=False))

    called = {"handler": False}

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        called["handler"] = True  # must NOT run when authz denies
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)

    client = TestClient(app)
    r = client.post(
        "/mcp", json=_rpc("tools/call", {"name": "list_tables", "arguments": {}}), headers=_BEARER_OK
    )
    assert r.status_code == 200
    result = r.json()["result"]
    assert result["isError"] is True
    assert "not permitted" in result["content"][0]["text"]
    assert called["handler"] is False
    # dispatch recorded the denial (audited)
    assert "denied" in audit.results()


# ── token failures ───────────────────────────────────────────────────────────


def test_unknown_token_401(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)  # only "good"/"noscope" resolve; others 401
    client = TestClient(build_app())
    r = client.post(
        "/mcp",
        json=_rpc("tools/list", {}),
        headers={"Authorization": "Bearer totally-unknown"},
    )
    assert r.status_code == 401
    assert r.headers.get("WWW-Authenticate") == "Bearer"


def test_expired_token_401(monkeypatch: Any) -> None:
    # Simulate the resolver raising for an expired token.
    from se_engine.mcp.auth import TokenAuthError

    async def _resolve(_sf: Any, _p: str, raw: str) -> Any:
        raise TokenAuthError("expired token", status=401)

    monkeypatch.setattr("se_engine.mcp.routes.resolve_token", _resolve)
    client = TestClient(build_app())
    r = client.post("/mcp", json=_rpc("tools/list", {}), headers={"Authorization": "Bearer expired"})
    assert r.status_code == 401


def test_missing_scope_403(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)  # "noscope" resolves to a token lacking mcp:read
    client = TestClient(build_app())
    r = client.post(
        "/mcp", json=_rpc("tools/list", {}), headers={"Authorization": "Bearer noscope"}
    )
    assert r.status_code == 403


def test_no_bearer_401() -> None:
    client = TestClient(build_app())
    r = client.post("/mcp", json=_rpc("initialize", {}))
    assert r.status_code == 401


# ── write tools are not reachable even by name ───────────────────────────────


def test_write_tool_not_dispatchable(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    audit = FakeAudit()
    app = build_app(audit=audit)
    client = TestClient(app)
    r = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "insert_row", "arguments": {"table": "projects", "row": {}}}),
        headers=_BEARER_OK,
    )
    assert r.status_code == 200
    payload = r.json()
    # Not on the surface → JSON-RPC method/param error, never dispatched.
    assert "error" in payload
    assert payload["error"]["code"] == -32602


def test_trailing_slash_endpoint_also_served(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    client = TestClient(build_app())
    r = client.post("/mcp/", json=_rpc("initialize", {}), headers=_BEARER_OK)
    assert r.status_code == 200


def test_notification_gets_no_response(monkeypatch: Any) -> None:
    _patch_resolve(monkeypatch)
    client = TestClient(build_app())
    r = client.post(
        "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=_BEARER_OK
    )
    assert r.status_code == 202


def test_every_call_writes_one_audit_row(monkeypatch: Any) -> None:
    """Two successful reads → two audit breadcrumbs (audit-every-call)."""
    _patch_resolve(monkeypatch)
    audit = FakeAudit()
    app = build_app(audit=audit)

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)
    client = TestClient(app)
    for _ in range(2):
        client.post(
            "/mcp", json=_rpc("tools/call", {"name": "list_tables", "arguments": {}}), headers=_BEARER_OK
        )
    assert audit.results().count("ok") == 2
