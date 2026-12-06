"""Same-transaction audit writer (R3).

`write_audit_event` must INSERT into audit.events on the CALLER's live session and
NOT commit — the caller commits the DB mutation and this audit row together, so a
mutation can never persist without its audit row. No separate engine/queue.
"""

from __future__ import annotations

import json
from typing import Any

from se_engine.audit import write_audit_event


class _FakeResult:
    rowcount = 1


class _FakeSession:
    """Records execute() calls; never commits itself."""

    def __init__(self) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.committed = False

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        self.executed.append((str(stmt), params or {}))
        return _FakeResult()

    async def commit(self) -> None:  # pragma: no cover - must NOT be called
        self.committed = True


async def test_write_audit_event_inserts_on_caller_session() -> None:
    session = _FakeSession()

    await write_audit_event(
        session,
        request_id="req-1",
        service="ai-engine",
        action="insert_row",
        result="ok",
        resource="table:projects:write",
        payload={"table": "projects", "op": "insert", "pk_value": "P-1"},
        actor_email="alice@x.test",
    )

    # Exactly one INSERT, executed on the caller's session.
    assert len(session.executed) == 1
    sql, params = session.executed[0]
    assert "insert into audit.events" in sql.lower()
    assert params["request_id"] == "req-1"
    assert params["service"] == "ai-engine"
    assert params["action"] == "insert_row"
    assert params["result"] == "ok"
    assert params["resource"] == "table:projects:write"
    assert params["actor_email"] == "alice@x.test"
    assert params["error"] is None
    # Payload is JSON-encoded for the JSONB cast.
    assert json.loads(params["payload"]) == {
        "table": "projects",
        "op": "insert",
        "pk_value": "P-1",
    }


async def test_write_audit_event_does_not_commit() -> None:
    """Same-tx contract: the writer leaves the commit to the caller's transaction."""
    session = _FakeSession()
    await write_audit_event(
        session,
        request_id="req-2",
        service="ai-engine",
        action="delete_row",
        result="ok",
    )
    assert session.committed is False


async def test_write_audit_event_defaults_empty_payload_and_nulls() -> None:
    session = _FakeSession()
    await write_audit_event(
        session,
        request_id="req-3",
        service="svc",
        action="update_row",
        result="ok",
    )
    _sql, params = session.executed[0]
    assert json.loads(params["payload"]) == {}
    assert params["actor_email"] is None
    assert params["resource"] is None
    assert params["error"] is None


async def test_write_audit_event_serializes_non_json_safe_payload() -> None:
    """Non-JSON-safe values (e.g. Decimal) are stringified via default=str."""
    from decimal import Decimal

    session = _FakeSession()
    await write_audit_event(
        session,
        request_id="req-4",
        service="svc",
        action="insert_row",
        result="ok",
        payload={"budget": Decimal("12.50")},
    )
    _sql, params = session.executed[0]
    assert json.loads(params["payload"]) == {"budget": "12.50"}
