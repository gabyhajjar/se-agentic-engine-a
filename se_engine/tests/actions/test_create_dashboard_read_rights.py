"""A dashboard may only show tables its creator can read."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from se_engine.actions import create_dashboard as cd
from se_engine.actions.registry import PermissionDenied

SPEC = {
    "title": "t",
    "rows": [{"blocks": [
        {"type": "table", "table_spec": {"query": {"table": "tac_cases"}}},
        {"type": "table", "table_spec": {"query": {"table": "funnel"}}},
    ]}],
}


class Authz:
    def __init__(self, readable: set[str]) -> None:
        self.readable = readable
        self.asked: list[tuple[str, str]] = []

    async def allows(self, _actor: str, verb: str, resource: str) -> bool:
        self.asked.append((verb, resource))
        return resource in self.readable


class NoDb:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_a: Any) -> bool:
        return False


def _ctx(authz: Authz) -> Any:
    async def refresh(_db: Any) -> None:
        return None

    return SimpleNamespace(actor_email="u@cisco.com", authz=authz, session_factory=lambda: NoDb(),
                           table_registry=SimpleNamespace(refresh=refresh))


def test_every_block_table_is_listed() -> None:
    spec = cd.CreateDashboardInput.model_validate(SPEC)
    assert cd._tables_read(spec) == ["funnel", "tac_cases"]


async def test_a_table_the_creator_cannot_read_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cd, "_validate_block", lambda *_a: None)
    authz = Authz({"table:funnel:read"})
    with pytest.raises(PermissionDenied):
        await cd.create_dashboard_handler(_ctx(authz), cd.CreateDashboardInput.model_validate(SPEC))
    assert ("read", "table:tac_cases:read") in authz.asked
