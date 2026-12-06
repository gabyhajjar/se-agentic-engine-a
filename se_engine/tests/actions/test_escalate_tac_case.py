"""escalate_tac_case (Daily Brief demo): record side + TAC-manager briefing.

The secure-query seams are faked at the module boundary (``build_select`` /
``run_query`` / ``build_update`` → sentinels), ``write_audit_event`` is
captured on the session's op log so the same-transaction contract is
assertable (audit rides the UPDATE's session, before commit), and the lazily
imported RAGaaS producer is stubbed so no DB is touched.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

import se_engine.actions.escalate_tac_case as esc
from se_engine.actions.escalate_tac_case import (
    EscalateTacCaseInput,
    escalate_tac_case_handler,
)

SELECT_SENTINEL = object()
UPDATE_SENTINEL = object()


class FakeRedis:
    def __init__(self) -> None:
        self.xadds: list[tuple[str, dict[str, Any], Any, Any]] = []
        self.marks: dict[str, set[str]] = {}  # writeback:pending:<table> -> keys

    async def xadd(
        self, stream: str, fields: dict[str, Any], maxlen: Any = None, approximate: Any = None
    ) -> None:
        self.xadds.append((stream, dict(fields), maxlen, approximate))

    async def zadd(self, key: str, mapping: dict[str, Any]) -> None:
        self.marks.setdefault(key, set()).update(mapping)

    async def zrem(self, key: str, *members: Any) -> None:
        self.marks.get(key, set()).difference_update(members)


class _TxStore:
    """Shared across sessions from one factory: ordered op log + commit count."""

    def __init__(self) -> None:
        self.ops: list[tuple[str, Any, Any]] = []  # (kind, payload, session)
        self.commits = 0


class FakeSession:
    def __init__(self, store: _TxStore, rowcount: int) -> None:
        self.store = store
        self.rowcount = rowcount

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *a: Any) -> None:
        return None

    async def commit(self) -> None:
        self.store.commits += 1
        self.store.ops.append(("commit", None, self))

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        self.store.ops.append(("execute", stmt, self))
        return SimpleNamespace(rowcount=self.rowcount)


class FakeRegistry:
    entry = SimpleNamespace(pk_column="case_id", internal_name="tac_cases")

    def __init__(self) -> None:
        self.refreshes = 0

    async def refresh(self, db: Any) -> None:
        self.refreshes += 1

    def get(self, name: str) -> Any:
        assert name == "tac_cases"
        return self.entry


class DictRuntime:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    async def get(self, key: str) -> Any:
        return self.values.get(key)


class Ctx:
    """Minimal ActionContext stand-in (handler touches these fields only)."""

    actor_email = "rashid.alfarsi@cisco.com"
    actor_user_id = 7
    request_id = "req-esc-1"
    writeback_maxlen = 10_000
    outgoing_maxlen = 100_000
    audit_service = "ai-engine"

    def __init__(self, state: dict[str, Any], runtime: Any = None) -> None:
        self.session_factory = lambda: FakeSession(state["store"], state["rowcount"])
        self.redis = state["redis"]
        self.table_registry = FakeRegistry()
        self.runtime = runtime


def make_case(now: datetime) -> dict[str, Any]:
    return {
        "case_id": "699000111",
        "account_name": "Alpha Bank",
        "title": "N9K crash loop after upgrade",
        "severity": "sev1",
        "status": "pending_cisco",
        "severity_since": now - timedelta(hours=6, minutes=2),
        "status_since": now - timedelta(hours=2, minutes=2),
        "next_action": "Awaiting RCA from BU",
        "escalated": False,
    }


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "store": _TxStore(),
        "redis": FakeRedis(),
        "rowcount": 1,
        "case_rows": [make_case(datetime.now(timezone.utc))],
        "select_inputs": [],
        "updates": [],
        "audits": [],
        "ragaas": [],
    }

    def fake_build_select(q: Any, registry: Any) -> Any:
        state["select_inputs"].append(q)
        return SELECT_SENTINEL

    async def fake_run_query(db: Any, stmt: Any) -> list[dict[str, Any]]:
        assert stmt is SELECT_SENTINEL
        return state["case_rows"]

    def fake_build_update(entry: Any, registry: Any, pk: Any, changes: dict[str, Any]) -> Any:
        state["updates"].append((entry, pk, dict(changes)))
        return UPDATE_SENTINEL

    async def fake_audit(session: Any, **kwargs: Any) -> None:
        state["audits"].append(kwargs)
        session.store.ops.append(("audit", kwargs, session))

    async def fake_enqueue(
        redis: Any, session_factory: Any, *, table: str, pk: Any, op: str, request_id: str
    ) -> bool:
        state["ragaas"].append(
            {"table": table, "pk": pk, "op": op, "request_id": request_id}
        )
        return True

    monkeypatch.setattr(esc, "build_select", fake_build_select)
    monkeypatch.setattr(esc, "run_query", fake_run_query)
    monkeypatch.setattr(esc, "build_update", fake_build_update)
    monkeypatch.setattr(esc, "write_audit_event", fake_audit)
    # Imported lazily inside the handler — patch at the source module.
    monkeypatch.setattr("se_engine.ragaas.enqueue.enqueue_row_event", fake_enqueue)
    return state


# ── happy path: record update + writeback + manager briefing ─────────────────


async def test_happy_path_record_writeback_and_briefing(patched: dict[str, Any]) -> None:
    runtime = DictRuntime(
        {"notifications.tac_manager_webex_email": "tac.mgr@real.example"}
    )
    out = await escalate_tac_case_handler(
        Ctx(patched, runtime=runtime),
        EscalateTacCaseInput(case_id="699000111", note="Customer exec pressure"),
    )

    assert out.case_id == "699000111"
    assert out.escalated is True
    assert out.severity_display == "P1"
    # The FICTIONAL record identity (default), not the real notify account.
    assert out.escalation_path == "TAC management (tacmanagerseengine@cisco.com)"
    assert out.notified_email == "tac.mgr@real.example"
    assert out.briefing_sent is True

    # Governed read: pk-filtered, single row.
    (sel,) = patched["select_inputs"]
    assert sel.table == "tac_cases"
    assert [(f.column, f.op, f.value) for f in sel.filters] == [
        ("case_id", "eq", "699000111")
    ]
    assert sel.limit == 1

    # Record update carries exactly the escalation columns.
    entry, pk, changes = patched["updates"][0]
    assert entry is FakeRegistry.entry
    assert pk == "699000111"
    assert set(changes) == {"escalated", "escalation_path", "last_update_date"}
    assert changes["escalated"] is True
    assert changes["escalation_path"] == out.escalation_path

    # Same-tx contract: UPDATE → audit → commit, one session throughout.
    ops = patched["store"].ops
    assert [op[0] for op in ops] == ["execute", "audit", "commit"]
    assert ops[0][1] is UPDATE_SENTINEL
    assert ops[0][2] is ops[1][2] is ops[2][2]
    audit = patched["audits"][0]
    assert audit["action"] == "escalate_tac_case"
    assert audit["result"] == "ok"
    assert audit["service"] == "ai-engine"
    assert audit["actor_email"] == Ctx.actor_email
    assert audit["request_id"] == "req-esc-1"
    assert audit["payload"]["case_id"] == "699000111"
    assert audit["payload"]["notify_email"] == "tac.mgr@real.example"
    assert audit["payload"]["note"] == "Customer exec pressure"

    # Writeback first, then the manager DM.
    wb, dm = patched["redis"].xadds
    stream, fields, maxlen, approximate = wb
    assert stream == "queue:writeback"
    assert (fields["table"], fields["op"]) == ("tac_cases", "update")
    assert fields["actor_email"] == Ctx.actor_email
    assert fields["request_id"] == "req-esc-1"
    row = json.loads(fields["row"])
    assert row["case_id"] == "699000111"
    assert row["escalated"] is True
    assert row["escalation_path"] == out.escalation_path
    assert (maxlen, approximate) == (Ctx.writeback_maxlen, True)
    # The row stays protected from the sheet ingest until the writeback is done.
    assert fields["pk"] == "699000111"
    assert patched["redis"].marks == {"writeback:pending:tac_cases": {f"699000111|{fields['mark']}"}}

    stream, fields, maxlen, approximate = dm
    assert stream == "queue:outgoing"
    assert fields["to_person_email"] == "tac.mgr@real.example"
    md = fields["markdown"]
    assert "SR 699000111" in md
    assert "**P1**" in md and "**Cisco Pending**" in md
    assert "(raised 6h ago)" in md and "(for the last 2h)" in md
    assert "Awaiting RCA from BU" in md
    assert f"Escalated by: {Ctx.actor_email}" in md
    assert "Customer exec pressure" in md
    assert "action plan" in md
    assert (maxlen, approximate) == (100_000, True)

    # RAGaaS reference event for the mutated row.
    assert patched["ragaas"] == [
        {"table": "tac_cases", "pk": "699000111", "op": "upsert", "request_id": "req-esc-1"}
    ]


# ── no notify email configured → record only, no DM ──────────────────────────


async def test_no_notify_email_skips_briefing(patched: dict[str, Any]) -> None:
    # runtime=None → _setting defaults: record email set, webex email "".
    out = await escalate_tac_case_handler(
        Ctx(patched), EscalateTacCaseInput(case_id="699000111")
    )
    assert out.briefing_sent is False
    assert out.notified_email is None
    assert [s for s, *_ in patched["redis"].xadds] == ["queue:writeback"]
    assert patched["audits"][0]["payload"]["notify_email"] is None


# ── unknown case → ValueError, nothing written or queued ─────────────────────


async def test_unknown_case_raises_and_writes_nothing(patched: dict[str, Any]) -> None:
    patched["case_rows"] = []
    with pytest.raises(ValueError, match="no TAC case with case_id='SR-404'"):
        await escalate_tac_case_handler(
            Ctx(patched), EscalateTacCaseInput(case_id="SR-404")
        )
    assert patched["updates"] == []
    assert patched["store"].commits == 0
    assert patched["audits"] == []
    assert patched["redis"].xadds == []
    assert patched["ragaas"] == []


async def test_update_matching_zero_rows_aborts_uncommitted(
    patched: dict[str, Any],
) -> None:
    # The case read succeeds but the UPDATE matches nothing (deleted between
    # the read and the write): abort inside the tx — no commit, no queues.
    patched["rowcount"] = 0
    with pytest.raises(ValueError, match="no TAC case"):
        await escalate_tac_case_handler(
            Ctx(patched), EscalateTacCaseInput(case_id="699000111")
        )
    assert patched["store"].commits == 0
    assert patched["audits"] == []
    assert patched["redis"].xadds == []
