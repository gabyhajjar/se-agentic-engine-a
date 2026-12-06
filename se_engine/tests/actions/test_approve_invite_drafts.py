"""approve_invite_drafts (playbook #11, approval leg): stash → batch insert.

Dispatched end-to-end with the kill-switch test's fakes (audit / authz /
runtime) and the bulk-insert test's canned DB (a fake session factory that
records the whole transaction and simulates read-your-own-writes for the
in-tx ``max(pk)`` reads), so the REAL BulkInserter runs in-process exactly as
the handler wires it. The runtime dictionary validator is stubbed at the
module seam (``build_runtime_validator``) — same stand-in the route tests use.
"""

from __future__ import annotations

import json
from typing import Any

import fakeredis.aioredis
import pytest
from sqlalchemy.sql.dml import Insert as SAInsert

from se_engine.actions import (
    ActionContext,
    ActionDisabled,
    PermissionDenied,
    action_setting_key,
    dispatch,
)
from se_engine.actions import approve_invite_drafts as aid
from se_engine.actions.approve_invite_drafts import ActionError, draft_key
from se_engine.actions.registry import SAME_TX_AUDIT_ACTIONS, VERB_BY_ACTION
from se_engine.mcp.tools import MCP_TOOLS, assert_read_only
from se_engine.orchestrator.engine import _MUTATING_ACTIONS, TOOLSETS
from se_engine.secure_query import RegistryEntry, TableColumnSpec, TableRegistry

from .test_kill_switch import FakeAudit, FakeAuthz, FakeRuntime


# ── canned DB (the test_bulk_insert.py pattern) ──────────────────────────────


class _Result:
    def __init__(self, scalar: Any = None) -> None:
        self._scalar = scalar

    def scalar_one(self) -> Any:
        return self._scalar


class _TxStore:
    """Shared across sessions from one factory: records the whole transaction."""

    def __init__(self, base_max: int = 0) -> None:
        self.base_max = base_max
        self.sql: list[str] = []
        self.insert_values: list[dict[str, Any]] = []
        self.audit_rows: list[dict[str, Any]] = []
        self.commits = 0


class _FakeSession:
    def __init__(self, store: _TxStore) -> None:
        self.s = store

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def commit(self) -> None:
        self.s.commits += 1

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        sql = str(stmt)
        self.s.sql.append(sql)
        if "pg_advisory_xact_lock" in sql:
            return _Result()
        if "audit.events" in sql:
            self.s.audit_rows.append(dict(params))
            return _Result()
        if isinstance(stmt, SAInsert):
            self.s.insert_values.append(dict(stmt.compile().params))
            return _Result()
        if "max(" in sql:
            # Read-your-own-writes: uncommitted inserts ARE visible in-tx.
            return _Result(self.s.base_max + len(self.s.insert_values))
        return _Result()


class _FakeFactory:
    def __init__(self, store: _TxStore) -> None:
        self.store = store

    def __call__(self) -> _FakeSession:
        return _FakeSession(self.store)


class _StubRegistry(TableRegistry):
    """Real TableRegistry (so reflect_table/build_insert work) with a seeded
    entry and a no-op refresh (no DB)."""

    def __init__(self, entries: dict[str, RegistryEntry]) -> None:
        super().__init__()
        self._by_internal = dict(entries)
        self.refreshes = 0

    async def refresh(self, db: Any) -> None:  # type: ignore[override]
        self.refreshes += 1


class _FakeValidator:
    """Runtime dictionary validator stand-in: flags segment='bad'."""

    async def validate_row(
        self, table: str, values: dict[str, Any]
    ) -> list[tuple[str, str]]:
        if values.get("segment") == "bad":
            return [("segment", "'bad' not in taxonomy invite_segment")]
        return []


EVENT_INVITES = RegistryEntry(
    id=1, internal_name="event_invites", pk_column="invite_id",
    columns=[
        TableColumnSpec(name="invite_id", sql_type="BIGINT", nullable=False),
        TableColumnSpec(name="event_id", sql_type="TEXT", nullable=False),
        TableColumnSpec(name="invitee_name", sql_type="TEXT", nullable=True),
        TableColumnSpec(name="segment", sql_type="TEXT", nullable=True),
    ],
    sharepoint_file_id="file-event-invites",
    sharepoint_path="/x/Events_Experience.xlsx", sheet_name="Event_Invites",
    last_seen_etag=None, last_synced_at=None,
    status="live", pk_strategy="surrogate_seq",
)

STASH = {
    "table": "event_invites",
    "event_id": "EVT-104",
    "count": 3,
    "rows": [
        {"event_id": "EVT-104", "invitee_name": "Amal", "segment": "executive"},
        {"event_id": "EVT-104", "invitee_name": "Basim",
         "segment": "technical_decision_maker"},
        {"event_id": "EVT-104", "invitee_name": "Chirine", "segment": "community"},
    ],
}


def make_ctx(
    *,
    redis: Any,
    store: _TxStore | None = None,
    audit: FakeAudit | None = None,
    authz: FakeAuthz | None = None,
    runtime: Any = None,
) -> tuple[ActionContext, _TxStore, FakeAudit, FakeAuthz]:
    store = store or _TxStore(base_max=5)
    audit = audit or FakeAudit()
    authz = authz or FakeAuthz()
    ctx = ActionContext(
        actor_email="karim@example.com",
        actor_user_id=7,
        request_id="req-approve-1",
        session_id="thread-1",
        prompt_id=None,
        session_factory=_FakeFactory(store),
        redis=redis,
        audit=audit,
        authz=authz,
        table_registry=_StubRegistry({"event_invites": EVENT_INVITES}),
        runtime=runtime,
    )
    return ctx, store, audit, authz


@pytest.fixture(autouse=True)
def _stub_dictionary_validator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        aid, "build_runtime_validator", lambda factory: _FakeValidator()
    )


async def _writeback_entries(redis: Any) -> list[dict[str, str]]:
    out = []
    for _eid, raw in await redis.xrange("queue:writeback"):
        out.append({k.decode(): v.decode() for k, v in raw.items()})
    return out


# ── happy path: stash → N inserts → stash deleted → summary ─────────────────


async def test_approve_happy_path_inserts_all_and_deletes_stash() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    try:
        await redis.set(draft_key("EVT-104"), json.dumps(STASH))
        ctx, store, audit, authz = make_ctx(redis=redis)

        out = await dispatch(
            "approve_invite_drafts", {"event_id": "EVT-104"}, ctx
        )
        # Dense surrogate pks continuing from max=5, assigned in-transaction.
        assert out == {"event_id": "EVT-104", "inserted": 3, "pks": [6, 7, 8]}

        # Registry refreshed; authz checked with the verb-suffixed resource.
        assert ctx.table_registry.refreshes == 1
        assert authz.seen == [
            ("karim@example.com", "write", "table:event_invites:write")
        ]

        # Three INSERTs + ONE batch audit row, committed together.
        assert len(store.insert_values) == 3
        assert [v["invite_id"] for v in store.insert_values] == [6, 7, 8]
        assert store.commits == 1
        assert len(store.audit_rows) == 1
        a = store.audit_rows[0]
        assert a["action"] == "bulk_insert"
        assert a["result"] == "ok"
        assert a["service"] == "ai-engine"
        assert a["request_id"] == "req-approve-1"
        # SAME_TX_AUDIT: dispatch writes NO second "ok" breadcrumb.
        assert audit.calls == []

        # One writeback event PER ROW, carrying the assigned pk.
        events = await _writeback_entries(redis)
        assert len(events) == 3
        assert {e["op"] for e in events} == {"insert"}
        assert {e["table"] for e in events} == {"event_invites"}
        assert ['"invite_id": 6' in events[0]["row"],
                '"invite_id": 7' in events[1]["row"],
                '"invite_id": 8' in events[2]["row"]] == [True, True, True]

        # The stash is gone only after the batch committed.
        assert await redis.get(draft_key("EVT-104")) is None
    finally:
        await redis.aclose()


# ── missing / unusable stash → clear error, nothing written ──────────────────


async def test_approve_missing_stash_clear_error() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    try:
        ctx, store, audit, _authz = make_ctx(redis=redis)
        with pytest.raises(ActionError) as exc:
            await dispatch(
                "approve_invite_drafts", {"event_id": "EVT-404"}, ctx
            )
        msg = str(exc.value)
        assert "EVT-404" in msg
        assert "expired" in msg and "never made" in msg
        assert store.insert_values == [] and store.commits == 0
        # dispatch() audits the handler failure on the async error path.
        assert [c["result"] for c in audit.calls] == ["error"]
        assert audit.calls[0]["action"] == "approve_invite_drafts"
    finally:
        await redis.aclose()


async def test_approve_unreadable_or_foreign_stash_rejected() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    try:
        ctx, store, _audit, _authz = make_ctx(redis=redis)

        await redis.set(draft_key("EVT-1"), "{not json")
        with pytest.raises(ActionError, match="unreadable"):
            await dispatch("approve_invite_drafts", {"event_id": "EVT-1"}, ctx)

        await redis.set(
            draft_key("EVT-2"),
            json.dumps({"table": "members", "event_id": "EVT-2", "rows": [{}]}),
        )
        with pytest.raises(ActionError, match="targets"):
            await dispatch("approve_invite_drafts", {"event_id": "EVT-2"}, ctx)

        await redis.set(
            draft_key("EVT-3"),
            json.dumps({"table": "event_invites", "event_id": "EVT-3", "rows": []}),
        )
        with pytest.raises(ActionError, match="no rows"):
            await dispatch("approve_invite_drafts", {"event_id": "EVT-3"}, ctx)

        assert store.insert_values == [] and store.commits == 0
    finally:
        await redis.aclose()


# ── validation errors → error payload, all-or-nothing, stash SURVIVES ────────


async def test_approve_validation_errors_keep_stash_write_nothing() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    try:
        stash = json.loads(json.dumps(STASH))
        stash["rows"][1]["segment"] = "bad"        # dictionary violation
        stash["rows"][2].pop("event_id")           # missing required column
        await redis.set(draft_key("EVT-104"), json.dumps(stash))
        ctx, store, audit, _authz = make_ctx(redis=redis)

        with pytest.raises(ActionError) as exc:
            await dispatch(
                "approve_invite_drafts", {"event_id": "EVT-104"}, ctx
            )
        # The LLM-visible message names the failing rows; the full per-row
        # list rides on the payload (and the dispatch error audit row).
        msg = str(exc.value)
        assert "2 of 3" in msg and "row 1" in msg and "row 2" in msg
        errs = {e["row"]: e for e in exc.value.payload}
        assert errs[1]["column"] == "segment"
        assert errs[1]["message"] == "dictionary: 'bad' not in taxonomy invite_segment"
        assert "missing required column event_id" in errs[2]["message"]

        # ALL-OR-NOTHING: the valid row was not written either; no in-tx audit.
        assert store.insert_values == [] and store.commits == 0
        assert store.audit_rows == []
        assert await redis.xlen("queue:writeback") == 0
        assert [c["result"] for c in audit.calls] == ["error"]

        # Stash kept: fix the taxonomy in the portal and approve again.
        assert await redis.get(draft_key("EVT-104")) is not None
    finally:
        await redis.aclose()


# ── permission denied / kill switch: blocked BEFORE the handler ──────────────


async def test_approve_permission_denied() -> None:
    ctx, store, audit, authz = make_ctx(
        redis=None, authz=FakeAuthz(allow=False)
    )
    with pytest.raises(PermissionDenied):
        await dispatch("approve_invite_drafts", {"event_id": "EVT-104"}, ctx)
    assert authz.seen == [
        ("karim@example.com", "write", "table:event_invites:write")
    ]
    assert store.sql == []  # handler never ran (redis=None would have blown up)
    assert [c["result"] for c in audit.calls] == ["denied"]


async def test_approve_disabled_by_kill_switch() -> None:
    runtime = FakeRuntime(
        {action_setting_key("approve_invite_drafts"): False}
    )
    ctx, store, audit, authz = make_ctx(redis=None, runtime=runtime)
    with pytest.raises(ActionDisabled):
        await dispatch("approve_invite_drafts", {"event_id": "EVT-104"}, ctx)
    assert authz.seen == []  # blocked BEFORE the permission check
    assert store.sql == []
    denied = [c for c in audit.calls if c.get("result") == "denied"]
    assert len(denied) == 1 and denied[0]["error"] == "action disabled"


# ── registration wiring: toolsets, mutating set, verbs, MCP guard ────────────


def test_approve_registered_as_a_write_tool() -> None:
    assert VERB_BY_ACTION["approve_invite_drafts"] == "write"
    assert "approve_invite_drafts" in SAME_TX_AUDIT_ACTIONS
    assert "approve_invite_drafts" in TOOLSETS["write"]
    assert "approve_invite_drafts" not in TOOLSETS["read"]
    assert "approve_invite_drafts" not in TOOLSETS["dashboard"]
    # Anti-loop write-observation rule applies to the batch approve too.
    assert "approve_invite_drafts" in _MUTATING_ACTIONS


def test_approve_description_carries_the_llm_guidance() -> None:
    from se_engine.actions import REGISTRY

    desc = REGISTRY["approve_invite_drafts"].meta.description
    assert "ALL drafted rows" in desc
    assert "approve invites for <event_id>" in desc


def test_mcp_surface_still_read_only() -> None:
    assert "approve_invite_drafts" not in MCP_TOOLS
    assert_read_only()  # the live surface stays clean
    with pytest.raises(RuntimeError, match="approve_invite_drafts"):
        assert_read_only([*MCP_TOOLS, "approve_invite_drafts"])
