"""Per-action runtime kill switches (W2).

Covers: the register_action() side effect (every action mints an
``actions.<name>.enabled`` definition), dispatch()-level enforcement (denied +
audited when the flag is off, BEFORE authz and the handler), and the fail-open
contract (no runtime client on the context, or a broken settings store, means
enabled). Same leaves faked as the MCP tests: handler fn, authz, audit.
"""

from __future__ import annotations

from typing import Any

import pytest

from se_engine.actions import (
    REGISTRY,
    ActionContext,
    ActionDisabled,
    PermissionDenied,
    action_enabled,
    action_setting_key,
    dispatch,
)
from se_engine.runtime_settings import DEFINITIONS


class FakeAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def write(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


class FakeAuthz:
    def __init__(self, allow: bool = True) -> None:
        self.allow = allow
        self.seen: list[tuple[str, str, str]] = []

    async def allows(self, email: str, verb: str, resource: str) -> bool:
        self.seen.append((email, verb, resource))
        return self.allow


class FakeRuntime:
    """RuntimeSettings stand-in: get() answers from a canned dict; keys absent
    from it raise (letting tests exercise the fail-open path)."""

    def __init__(self, flags: dict[str, Any] | None = None, boom: bool = False) -> None:
        self.flags = flags or {}
        self.boom = boom
        self.asked: list[str] = []

    async def get(self, key: str) -> Any:
        self.asked.append(key)
        if self.boom or key not in self.flags:
            raise RuntimeError("settings store down")
        return self.flags[key]


def make_ctx(
    audit: FakeAudit | None = None,
    authz: FakeAuthz | None = None,
    runtime: Any = None,
) -> ActionContext:
    return ActionContext(
        actor_email="alice@example.com",
        actor_user_id=7,
        request_id="req-1",
        session_id="thread-1",
        prompt_id=None,
        session_factory=lambda: None,  # handlers are faked; never touched
        redis=None,
        audit=audit or FakeAudit(),
        authz=authz or FakeAuthz(),
        table_registry=object(),
        runtime=runtime,
    )


def patch_handler(monkeypatch: pytest.MonkeyPatch, name: str, fake: Any) -> None:
    monkeypatch.setattr(REGISTRY[name], "fn", fake)


# ────────── registration side effect ──────────


def test_every_action_registers_an_enabled_definition() -> None:
    for name in REGISTRY:
        key = action_setting_key(name)
        assert key in DEFINITIONS, f"missing kill-switch definition for {name}"
        d = DEFINITIONS[key]
        assert d.value_type == "bool"
        assert d.default is True
        assert d.category == "actions"
        assert name in d.description


# ────────── dispatch enforcement ──────────


async def test_dispatch_blocks_disabled_action_and_audits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audit, authz = FakeAudit(), FakeAuthz(allow=True)
    runtime = FakeRuntime({action_setting_key("list_tables"): False})
    called = {"handler": False}

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        called["handler"] = True
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)

    with pytest.raises(ActionDisabled) as exc:
        await dispatch("list_tables", {}, make_ctx(audit, authz, runtime))

    # Sanitizes like an authz denial everywhere PermissionDenied is caught.
    assert isinstance(exc.value, PermissionDenied)
    assert called["handler"] is False
    assert authz.seen == []  # blocked BEFORE the permission check
    denied = [c for c in audit.calls if c.get("result") == "denied"]
    assert len(denied) == 1
    assert denied[0]["error"] == "action disabled"
    assert denied[0]["action"] == "list_tables"


async def test_dispatch_fails_open_without_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audit = FakeAudit()

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)
    out = await dispatch("list_tables", {}, make_ctx(audit, runtime=None))
    assert out == {"tables": []}
    assert "denied" not in [c.get("result") for c in audit.calls]


async def test_dispatch_fails_open_when_settings_store_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = FakeRuntime(boom=True)

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)
    out = await dispatch("list_tables", {}, make_ctx(runtime=runtime))
    assert out == {"tables": []}
    assert runtime.asked == [action_setting_key("list_tables")]


async def test_dispatch_runs_enabled_action(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = FakeRuntime({action_setting_key("list_tables"): True})

    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)
    out = await dispatch("list_tables", {}, make_ctx(runtime=runtime))
    assert out == {"tables": []}


# ────────── the shared helper ──────────


async def test_action_enabled_fail_open_contract() -> None:
    assert await action_enabled(None, "list_tables") is True
    assert await action_enabled(FakeRuntime(boom=True), "list_tables") is True
    assert (
        await action_enabled(
            FakeRuntime({action_setting_key("list_tables"): False}), "list_tables"
        )
        is False
    )
