"""HTTP-level matrix for the /v1 gateway over the REAL dispatch pipeline.

Real code: se_engine.extapi.routes (auth plumbing, scope gates, dictionary
gate, clamps, error mapping, serialization) + se_engine.actions.dispatch
(validation + kill switch + authz + audit). Faked: key resolution
(``install_resolver``), authz decision, audit writer, action handler bodies,
and the dictionary validator.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from .conftest import (
    FakeAudit,
    FakeAuthz,
    FakeDictionaryValidator,
    FakeRuntime,
    build_app,
    install_resolver,
    make_settings,
    patch_handler,
)


def _client(app: Any) -> TestClient:
    return TestClient(app)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ── authentication ───────────────────────────────────────────────────────────


def test_missing_bearer_is_401_with_www_authenticate(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    client = _client(build_app())
    r = client.get("/v1/tables")
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"
    assert r.json()["code"] == "unauthorized"


def test_unknown_bearer_is_401(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    client = _client(build_app())
    r = client.get("/v1/tables", headers=_auth("nope"))
    assert r.status_code == 401


def test_healthz_needs_no_auth() -> None:
    client = _client(build_app())
    assert client.get("/healthz").json() == {"status": "ok"}


# ── verb-aware scope gates ───────────────────────────────────────────────────


def test_read_key_reaches_read_action(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)

    async def fake_list(ctx: Any, parsed: Any) -> dict[str, Any]:
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake_list)
    client = _client(build_app())
    r = client.get("/v1/tables", headers=_auth("read"))
    assert r.status_code == 200
    assert r.json() == {"tables": []}


def test_read_key_cannot_write(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    called: list[Any] = []

    async def fake_insert(ctx: Any, parsed: Any) -> dict[str, Any]:
        called.append(parsed)
        return {"inserted": 1}

    patch_handler(monkeypatch, "insert_row", fake_insert)
    client = _client(build_app())
    r = client.post("/v1/tables/funnel/rows", headers=_auth("read"), json={"a": 1})
    assert r.status_code == 403
    assert "api:write" in r.json()["message"]
    assert called == []  # gate fires BEFORE dispatch


def test_write_only_key_cannot_read_but_can_whoami(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch)
    client = _client(build_app())
    r = client.get("/v1/tables", headers=_auth("writeonly"))
    assert r.status_code == 403
    r = client.get("/v1/whoami", headers=_auth("writeonly"))
    assert r.status_code == 200


def test_no_scope_key_is_403_everywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    client = _client(build_app())
    assert client.get("/v1/tables", headers=_auth("noscope")).status_code == 403
    assert client.get("/v1/whoami", headers=_auth("noscope")).status_code == 403


def test_write_key_without_side_effect_scope_cannot_reach_webex_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A key with api:read+api:write (bearer "rw") still lacks api:side-effects,
    # so the two real-Webex actions are refused BEFORE dispatch — even though the
    # user's role might permit table:tac_cases:write.
    install_resolver(monkeypatch)
    called: list[Any] = []

    async def fake(ctx: Any, parsed: Any) -> dict[str, Any]:
        called.append(parsed)
        return {}

    patch_handler(monkeypatch, "escalate_tac_case", fake)
    patch_handler(monkeypatch, "create_case_space", fake)
    client = _client(build_app())
    for action, body in [
        ("escalate_tac_case", {"case_id": "7001111"}),
        ("create_case_space", {"case_id": "7001111"}),
    ]:
        r = client.post(f"/v1/actions/{action}", headers=_auth("rw"), json=body)
        assert r.status_code == 403, action
        assert "api:side-effects" in r.json()["message"]
    assert called == []  # gate fires before dispatch


def test_side_effect_scope_key_reaches_webex_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A key carrying api:side-effects (bearer "sfx") passes the scope gate; the
    # user's authz globs still decide per-call (real dispatch).
    seen: list[Any] = []

    async def resolver(session_factory: Any, pepper: str, raw_token: str) -> Any:
        from se_engine.extapi.auth import ResolvedKey, TokenAuthError

        if raw_token == "sfx":
            return ResolvedKey(
                key_id=9,
                webex_email="svc-3-cx-tac-governance@se-engine.internal",
                actor_user_id=42,
                scopes=["api:read", "api:write", "api:side-effects"],
                engine="3-cx-tac-governance",
                token_hash="h",
            )
        raise TokenAuthError("unknown token", status=401)

    install_resolver(monkeypatch, resolver)

    async def fake(ctx: Any, parsed: Any) -> dict[str, Any]:
        seen.append(parsed.case_id)
        return {"case_id": parsed.case_id, "escalated": True}

    patch_handler(monkeypatch, "escalate_tac_case", fake)
    client = _client(build_app())
    r = client.post(
        "/v1/actions/escalate_tac_case",
        headers=_auth("sfx"),
        json={"case_id": "7001111"},
    )
    assert r.status_code == 200
    assert seen == ["7001111"]


# ── RBAC via the real dispatch (default deny) ────────────────────────────────


def test_authz_denial_is_sanitized_and_audited(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    authz = FakeAuthz(allow=False)
    audit = FakeAudit()
    called: list[Any] = []

    async def fake_query(ctx: Any, parsed: Any) -> dict[str, Any]:
        called.append(parsed)
        return {}

    patch_handler(monkeypatch, "query_table", fake_query)
    client = _client(build_app(authz=authz, audit=audit))
    r = client.post("/v1/tables/funnel/query", headers=_auth("read"), json={})
    assert r.status_code == 403
    assert r.json() == {"code": "forbidden", "message": "not permitted"}
    assert called == []
    # dispatch recorded the denial with the rendered verb-suffixed resource.
    assert audit.results() == ["denied"]
    assert authz.seen[0][1:] == ("read", "table:funnel:read")


def test_allowed_write_dispatches_and_same_actor_flows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch)
    seen_ctx: list[Any] = []

    async def fake_insert(ctx: Any, parsed: Any) -> dict[str, Any]:
        seen_ctx.append(ctx)
        return {"table": parsed.table, "inserted": 1, "pk_value": 7}

    patch_handler(monkeypatch, "insert_row", fake_insert)
    client = _client(build_app())
    r = client.post(
        "/v1/tables/internal_funnel/rows",
        headers=_auth("rw"),
        json={"deal_name": "x"},
    )
    assert r.status_code == 201
    assert r.json()["pk_value"] == 7
    ctx = seen_ctx[0]
    assert ctx.actor_email == "svc-3-cx-tac-governance@se-engine.internal"
    assert ctx.audit_service == "api-gateway"
    assert ctx.session_id.startswith("api:")


# ── row-cap clamp / serialization / errors ───────────────────────────────────


def test_limit_is_clamped_to_row_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    seen: list[int] = []

    async def fake_query(ctx: Any, parsed: Any) -> dict[str, Any]:
        seen.append(parsed.limit)
        return {"rows": []}

    patch_handler(monkeypatch, "query_table", fake_query)
    client = _client(build_app(settings=make_settings(EXTAPI_ROW_CAP=50)))
    r = client.post(
        "/v1/tables/funnel/query", headers=_auth("read"), json={"limit": 999999}
    )
    assert r.status_code == 200
    assert seen == [50]


def test_decimal_and_date_serialize(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)

    async def fake_query(ctx: Any, parsed: Any) -> dict[str, Any]:
        return {
            "rows": [
                {"amount": Decimal("12.5"), "closed": dt.date(2026, 7, 21),
                 "ts": dt.datetime(2026, 7, 21, 8, 0, tzinfo=dt.timezone.utc)}
            ]
        }

    patch_handler(monkeypatch, "query_table", fake_query)
    client = _client(build_app())
    r = client.post("/v1/tables/funnel/query", headers=_auth("read"), json={})
    row = r.json()["rows"][0]
    assert row["amount"] == 12.5
    assert row["closed"] == "2026-07-21"
    assert row["ts"].startswith("2026-07-21T08:00:00")


def test_validation_error_is_400(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    client = _client(build_app())
    # query_table forbids unknown fields (extra="forbid").
    r = client.post(
        "/v1/tables/funnel/query", headers=_auth("read"), json={"bogus": 1}
    )
    assert r.status_code == 400
    assert r.json()["code"] == "validation"


def test_unknown_action_is_404(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    client = _client(build_app())
    r = client.post("/v1/actions/frobnicate", headers=_auth("read"), json={})
    assert r.status_code == 404


def test_update_missing_row_maps_to_404(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)

    async def fake_update(ctx: Any, parsed: Any) -> dict[str, Any]:
        raise ValueError("no row with ProjectID=999")

    patch_handler(monkeypatch, "update_row", fake_update)
    client = _client(build_app())
    r = client.patch(
        "/v1/tables/funnel/rows/999", headers=_auth("rw"), json={"stage": "won"}
    )
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"


def test_identifier_error_is_400_verbatim(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    from se_engine.secure_query import IdentifierError

    async def fake_query(ctx: Any, parsed: Any) -> dict[str, Any]:
        raise IdentifierError("unknown or non-live table: nope")

    patch_handler(monkeypatch, "query_table", fake_query)
    client = _client(build_app())
    r = client.post("/v1/tables/nope/query", headers=_auth("read"), json={})
    assert r.status_code == 400
    assert r.json() == {
        "code": "IdentifierError",
        "message": "unknown or non-live table: nope",
    }


def test_unexpected_handler_error_is_sanitized_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch)

    async def boom(ctx: Any, parsed: Any) -> dict[str, Any]:
        raise RuntimeError("secret internal detail")

    patch_handler(monkeypatch, "list_tables", boom)
    client = _client(build_app())
    r = client.get("/v1/tables", headers=_auth("read"))
    assert r.status_code == 500
    assert r.json() == {"code": "internal", "message": "internal error"}
    assert "secret" not in r.text


# ── the dictionary (vocabulary) gate on writes ───────────────────────────────


def test_dictionary_violation_is_422_before_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch)
    called: list[Any] = []

    async def fake_insert(ctx: Any, parsed: Any) -> dict[str, Any]:
        called.append(parsed)
        return {"inserted": 1}

    patch_handler(monkeypatch, "insert_row", fake_insert)
    dictionary = FakeDictionaryValidator(
        violations=[("stage", "'bogus' not in taxonomy funnel_stage")]
    )
    client = _client(build_app(dictionary=dictionary))
    r = client.post(
        "/v1/tables/internal_funnel/rows",
        headers=_auth("rw"),
        json={"stage": "bogus"},
    )
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "dictionary"
    assert body["violations"] == [
        {"column": "stage", "message": "'bogus' not in taxonomy funnel_stage"}
    ]
    assert called == []
    # The validator saw the raw values, keyed by the path-derived table.
    assert dictionary.seen == [("internal_funnel", {"stage": "bogus"})]


def test_dictionary_checks_update_changes_too(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    dictionary = FakeDictionaryValidator(violations=[("sev", "bad")])
    client = _client(build_app(dictionary=dictionary))
    r = client.patch(
        "/v1/tables/tac_cases/rows/7001111", headers=_auth("rw"), json={"sev": "P9"}
    )
    assert r.status_code == 422
    assert dictionary.seen == [("tac_cases", {"sev": "P9"})]


def test_generic_action_route_gets_dictionary_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch)
    dictionary = FakeDictionaryValidator(violations=[("x", "bad")])
    client = _client(build_app(dictionary=dictionary))
    r = client.post(
        "/v1/actions/insert_row",
        headers=_auth("rw"),
        json={"table": "funnel", "row": {"x": 1}},
    )
    assert r.status_code == 422


# ── surface kill switch ──────────────────────────────────────────────────────


def test_surface_kill_switch_503(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    runtime = FakeRuntime({"features.extapi_enabled": False})
    client = _client(build_app(runtime=runtime))
    assert client.get("/v1/tables", headers=_auth("read")).status_code == 503
    assert client.get("/v1/whoami", headers=_auth("read")).status_code == 503
    # healthz stays up for the container healthcheck.
    assert client.get("/healthz").status_code == 200


def test_per_action_kill_switch_denies_via_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_resolver(monkeypatch)
    audit = FakeAudit()
    runtime = FakeRuntime({"actions.query_table.enabled": False})
    client = _client(build_app(audit=audit, runtime=runtime))
    r = client.post("/v1/tables/funnel/query", headers=_auth("read"), json={})
    # ActionDisabled subclasses PermissionDenied → same sanitized 403.
    assert r.status_code == 403
    assert r.json()["message"] == "not permitted"
    assert audit.results() == ["denied"]


# ── metadata endpoints ───────────────────────────────────────────────────────


def test_whoami_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    client = _client(build_app())
    r = client.get("/v1/whoami", headers=_auth("rw"))
    body = r.json()
    assert body["acts_as"] == "svc-3-cx-tac-governance@se-engine.internal"
    assert body["engine"] == "3-cx-tac-governance"
    assert body["scopes"] == ["api:read", "api:write"]
    assert body["roles"] == ["se"]
    assert body["permissions"] == [
        {"action": "read", "resource_pattern": "table:*:read"}
    ]


def test_actions_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)
    client = _client(build_app())
    r = client.get("/v1/actions", headers=_auth("read"))
    body = r.json()
    names = [a["name"] for a in body["actions"]]
    assert len(names) == 15
    by_name = {a["name"]: a for a in body["actions"]}
    assert by_name["insert_row"]["required_scope"] == "api:write"
    assert by_name["query_table"]["required_scope"] == "api:read"
    assert "properties" in by_name["query_table"]["input_schema"]
    assert by_name["create_case_space"]["verb"] == "write"
    # The two Webex side-effect actions advertise the higher scope bar.
    assert by_name["create_case_space"]["required_scope"] == "api:side-effects"
    assert by_name["escalate_tac_case"]["required_scope"] == "api:side-effects"


def test_index_is_unauthenticated_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(build_app())
    r = client.get("/v1")
    assert r.status_code == 200
    assert r.json()["openapi"] == "/v1/openapi.json"


def test_request_id_is_honored_and_echoed(monkeypatch: pytest.MonkeyPatch) -> None:
    install_resolver(monkeypatch)

    seen: list[str] = []

    async def fake_list(ctx: Any, parsed: Any) -> dict[str, Any]:
        seen.append(ctx.request_id)
        return {}

    patch_handler(monkeypatch, "list_tables", fake_list)
    client = _client(build_app())
    r = client.get(
        "/v1/tables", headers={**_auth("read"), "X-Request-ID": "01TESTULID"}
    )
    assert r.headers["X-Request-ID"] == "01TESTULID"
    assert seen == ["01TESTULID"]
