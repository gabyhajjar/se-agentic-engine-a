"""create_case_space (Daily Brief demo): Webex room via the adapter + cc list.

Same seams as the escalate tests (``build_select`` / ``run_query`` /
``build_update`` sentinels, captured ``write_audit_event`` on the session's op
log, stubbed lazy RAGaaS producer) plus a context-manager fake for
``httpx.AsyncClient`` standing in for the bot-adapter's internal rooms API —
the worker never talks to Webex directly, so the adapter hop is the only HTTP
seam to fake.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import se_engine.actions.create_case_space as ccs
from se_engine.actions.create_case_space import (
    SPACES_TRACKING_KEY,
    CreateCaseSpaceInput,
    create_case_space_handler,
)

SELECT_SENTINEL = object()
UPDATE_SENTINEL = object()


class FakeRedis:
    def __init__(self, sadd_boom: bool = False) -> None:
        self.xadds: list[tuple[str, dict[str, Any], Any, Any]] = []
        self.sadds: list[tuple[str, tuple[Any, ...]]] = []
        self.sadd_boom = sadd_boom
        self.marks: dict[str, set[str]] = {}  # writeback:pending:<table> -> keys

    async def xadd(
        self, stream: str, fields: dict[str, Any], maxlen: Any = None, approximate: Any = None
    ) -> None:
        self.xadds.append((stream, dict(fields), maxlen, approximate))

    async def sadd(self, key: str, *members: Any) -> None:
        if self.sadd_boom:
            raise RuntimeError("redis down")
        self.sadds.append((key, members))

    async def zadd(self, key: str, mapping: dict[str, Any]) -> None:
        self.marks.setdefault(key, set()).update(mapping)

    async def zrem(self, key: str, *members: Any) -> None:
        self.marks.get(key, set()).difference_update(members)


class _TxStore:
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
    request_id = "req-space-1"
    writeback_maxlen = 10_000
    outgoing_maxlen = 100_000
    audit_service = "ai-engine"

    def __init__(self, state: dict[str, Any], runtime: Any = None) -> None:
        self.session_factory = lambda: FakeSession(state["store"], state["rowcount"])
        self.redis = state["redis"]
        self.table_registry = FakeRegistry()
        self.runtime = runtime


def make_case(today: Any) -> dict[str, Any]:
    return {
        "case_id": "699000111",
        "account_name": "Alpha Bank",
        "title": "N9K crash loop after upgrade breaks the core fabric badly",
        "severity": "sev2",
        "status": "pending_customer",
        "opened_date": today - timedelta(days=12),
        "owner_email": "rashid.alfarsi@cisco.com",
        "cc_emails": "dave@cisco.com, carol@cisco.com",
        "next_action": "Customer to upload show tech",
        "notes": "Exec visibility",
    }


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "store": _TxStore(),
        "redis": FakeRedis(),
        "rowcount": 1,
        "case_rows": [make_case(datetime.now(timezone.utc).date())],
        "select_inputs": [],
        "updates": [],
        "audits": [],
        "ragaas": [],
        "posts": [],
        "adapter_response": {
            "room_id": "R1",
            "added": ["rashid.alfarsi@cisco.com", "gaby@cisco.com"],
            "failed": [{"email": "x@y", "status": 404}],
        },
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

    class FakeResponse:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    class FakeAsyncClient:
        def __init__(self, timeout: Any = None) -> None:
            self.timeout = timeout

        async def __aenter__(self) -> "FakeAsyncClient":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, url: str, json: Any = None, headers: Any = None) -> FakeResponse:
            state["posts"].append((url, json))
            resp = state["adapter_response"]
            if isinstance(resp, Exception):
                raise resp
            return FakeResponse(resp)

    class FakeSettings:
        ADAPTER_INTERNAL_URL = "http://adapter.local:8000/"

    monkeypatch.setattr(ccs, "build_select", fake_build_select)
    monkeypatch.setattr(ccs, "run_query", fake_run_query)
    monkeypatch.setattr(ccs, "build_update", fake_build_update)
    monkeypatch.setattr(ccs, "write_audit_event", fake_audit)
    monkeypatch.setattr(ccs, "get_settings", lambda: FakeSettings())
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    # Imported lazily inside the handler — patch at the source module.
    monkeypatch.setattr("se_engine.ragaas.enqueue.enqueue_row_event", fake_enqueue)
    return state


# ── happy path: room + cc merge + tracking + summary + output ────────────────


async def test_happy_path_room_cc_summary_and_output(patched: dict[str, Any]) -> None:
    runtime = DictRuntime({"notifications.space_always_include": "gaby@cisco.com"})
    out = await create_case_space_handler(
        Ctx(patched, runtime=runtime),
        CreateCaseSpaceInput(
            case_id="699000111",
            cc_emails=["carol@cisco.com", "bob@cisco.com"],
            summary_note="BE eyes needed",
        ),
    )

    # Adapter call: internal route, actor + always-include + requested, and
    # the generated title (case title truncated at 48 chars).
    url, body = patched["posts"][0]
    assert url == "http://adapter.local:8000/internal/webex/rooms"
    assert body["member_emails"] == [
        "rashid.alfarsi@cisco.com", "gaby@cisco.com", "carol@cisco.com", "bob@cisco.com",
    ]
    case_title = patched["case_rows"][0]["title"]
    assert body["title"] == f"SR 699000111 — Alpha Bank — {case_title[:48]}"

    # cc merge: existing ∪ requested ∪ record email, order-preserving.
    merged = [
        "dave@cisco.com", "carol@cisco.com", "bob@cisco.com",
        "tacmanagerseengine@cisco.com",
    ]
    assert out.cc_emails == merged
    entry, pk, changes = patched["updates"][0]
    assert entry is FakeRegistry.entry
    assert pk == "699000111"
    assert set(changes) == {"cc_emails", "last_update_date"}
    assert changes["cc_emails"] == "; ".join(merged)

    # Same-tx contract: UPDATE → audit → commit, one session throughout.
    ops = patched["store"].ops
    assert [op[0] for op in ops] == ["execute", "audit", "commit"]
    assert ops[0][1] is UPDATE_SENTINEL
    assert ops[0][2] is ops[1][2] is ops[2][2]
    audit = patched["audits"][0]
    assert audit["action"] == "create_case_space"
    assert audit["result"] == "ok"
    assert audit["payload"]["room_id"] == "R1"
    assert audit["payload"]["members_failed"] == ["x@y"]
    assert audit["payload"]["cc_emails"] == merged

    # Writeback carries the merged cc string keyed on the pk column.
    wb, post = patched["redis"].xadds
    assert wb[0] == "queue:writeback"
    assert (wb[1]["table"], wb[1]["op"]) == ("tac_cases", "update")
    row = json.loads(wb[1]["row"])
    assert row["case_id"] == "699000111"
    assert row["cc_emails"] == "; ".join(merged)
    assert (wb[2], wb[3]) == (Ctx.writeback_maxlen, True)

    # Room tracked for the demo-reset cleanup sweep.
    assert patched["redis"].sadds == [(SPACES_TRACKING_KEY, ("R1",))]

    # Summary posted INTO the new room with the action-plan ask.
    assert post[0] == "queue:outgoing"
    assert post[1]["to_room_id"] == "R1"
    md = post[1]["markdown"]
    assert "SR 699000111" in md
    assert "**P2**" in md and "**Customer Pending**" in md
    assert "Open for **12 days**" in md
    assert "Customer to upload show tech" in md
    assert "Exec visibility" in md
    assert "BE eyes needed" in md
    assert "action plan" in md

    # Output fields.
    assert out.case_id == "699000111"
    assert out.room_id == "R1"
    assert out.room_title == body["title"]
    assert out.members_added == ["rashid.alfarsi@cisco.com", "gaby@cisco.com"]
    assert out.members_failed == ["x@y"]
    assert out.summary_posted is True

    assert patched["ragaas"] == [
        {"table": "tac_cases", "pk": "699000111", "op": "upsert", "request_id": "req-space-1"}
    ]


# ── member list: dedup, order, lowercase; explicit title wins ────────────────


async def test_member_list_dedupes_preserving_order(patched: dict[str, Any]) -> None:
    runtime = DictRuntime(
        {"notifications.space_always_include": "gaby@cisco.com; Rashid.Alfarsi@cisco.com"}
    )
    out = await create_case_space_handler(
        Ctx(patched, runtime=runtime),
        CreateCaseSpaceInput(
            case_id="699000111",
            cc_emails=["nour@cisco.com", "GABY@cisco.com", " nour@cisco.com ", ""],
            title="War room",
        ),
    )
    _, body = patched["posts"][0]
    assert body["member_emails"] == [
        "rashid.alfarsi@cisco.com", "gaby@cisco.com", "nour@cisco.com",
    ]
    assert body["title"] == "War room"
    assert out.room_title == "War room"


# ── adapter failure → RuntimeError, NOTHING written or queued ────────────────


async def test_adapter_failure_aborts_before_any_side_effect(
    patched: dict[str, Any],
) -> None:
    patched["adapter_response"] = httpx.ConnectError("adapter down")
    with pytest.raises(RuntimeError, match="webex room creation failed"):
        await create_case_space_handler(
            Ctx(patched),
            CreateCaseSpaceInput(case_id="699000111", cc_emails=["bob@cisco.com"]),
        )
    assert patched["updates"] == []
    assert patched["store"].ops == []
    assert patched["store"].commits == 0
    assert patched["audits"] == []
    assert patched["redis"].xadds == []
    assert patched["redis"].sadds == []
    assert patched["ragaas"] == []


# ── unknown case → ValueError before the adapter is ever called ──────────────


async def test_unknown_case_never_calls_the_adapter(patched: dict[str, Any]) -> None:
    patched["case_rows"] = []
    with pytest.raises(ValueError, match="no TAC case"):
        await create_case_space_handler(
            Ctx(patched), CreateCaseSpaceInput(case_id="SR-404")
        )
    assert patched["posts"] == []
    assert patched["store"].commits == 0
    assert patched["redis"].xadds == []


# ── tracking is best-effort: a Redis blip must not kill the action ───────────


async def test_room_tracking_failure_is_non_fatal(patched: dict[str, Any]) -> None:
    patched["redis"] = FakeRedis(sadd_boom=True)
    out = await create_case_space_handler(
        Ctx(patched), CreateCaseSpaceInput(case_id="699000111")
    )
    assert out.summary_posted is True
    # The record write and the room summary still went out.
    assert [s for s, *_ in patched["redis"].xadds] == ["queue:writeback", "queue:outgoing"]


# ── addresses typed in chat must be in an allowed domain ─────────────────────


async def test_an_outside_address_is_refused_before_any_room_exists(patched: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="outside the allowed domains"):
        await create_case_space_handler(
            Ctx(patched),
            CreateCaseSpaceInput(case_id="699000111", cc_emails=["nour@cisco.com", "someone@evil.example"]),
        )
    assert patched["posts"] == [] and patched["redis"].xadds == []


async def test_a_configured_address_is_allowed_whatever_its_domain(patched: dict[str, Any]) -> None:
    runtime = DictRuntime({"notifications.space_always_include": "gaby.personal@gmail.com"})
    await create_case_space_handler(
        Ctx(patched, runtime=runtime),
        CreateCaseSpaceInput(case_id="699000111", cc_emails=["gaby.personal@gmail.com"]),
    )
    _, body = patched["posts"][0]
    assert "gaby.personal@gmail.com" in body["member_emails"]


async def test_the_configured_webex_address_may_be_typed_in_chat(patched: dict[str, Any]) -> None:
    runtime = DictRuntime({"notifications.tac_manager_webex_email": "gaby.personal@gmail.com"})
    await create_case_space_handler(
        Ctx(patched, runtime=runtime),
        CreateCaseSpaceInput(case_id="699000111", cc_emails=["Gaby.Personal@gmail.com"]),
    )
    _, body = patched["posts"][0]
    assert "gaby.personal@gmail.com" in body["member_emails"]
