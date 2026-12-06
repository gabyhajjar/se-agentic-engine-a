"""Conversation memory: what each chat.memory_mode sends to CIRCUIT."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest

from se_engine.orchestrator import engine
from se_engine.orchestrator.circuit_client import CircuitResponse
from se_engine.orchestrator.memory import LocalMemory, as_messages, lookups_note, router_context, tool_line
from se_engine.orchestrator.sessions import SessionStore

THREAD = "thread-1"


# ── the memory store ──────────────────────────────────────────────────────────

async def test_load_keeps_the_newest_turns_that_fit_oldest_first() -> None:
    mem = LocalMemory(fakeredis.aioredis.FakeRedis(), "s:", 3600)
    for i in range(5):
        await mem.append(THREAD, f"question {i}", "x" * 100, [f"q{i} gave: ok"])
    turns = await mem.load(THREAD, budget_chars=300)
    assert [t["user"] for t in turns] == ["question 3", "question 4"]


async def test_an_oversized_last_turn_is_kept_without_its_tool_lines() -> None:
    mem = LocalMemory(fakeredis.aioredis.FakeRedis(), "s:", 3600)
    await mem.append(THREAD, "hi", "hello", ["big " + "y" * 5000])
    turns = await mem.load(THREAD, budget_chars=1000)
    assert turns == [{"user": "hi", "reply": "hello", "tools": []}]


async def test_history_expires_with_the_session() -> None:
    redis = fakeredis.aioredis.FakeRedis()
    await LocalMemory(redis, "s:", 3600).append(THREAD, "q", "a", [])
    assert 0 < await redis.ttl(f"s:{THREAD}:history") <= 3600


def test_messages_and_router_text() -> None:
    turns = [{"user": "show my cases", "reply": "SR 1 (P1), SR 2 (P3)", "tools": ["query_table {} gave: 2 rows"]}]
    # The bot's past messages carry its replies only, never lookup lines it could imitate.
    assert as_messages(turns) == [
        {"role": "user", "content": "show my cases"},
        {"role": "assistant", "content": "SR 1 (P1), SR 2 (P3)"},
    ]
    note = lookups_note(turns)
    assert "- query_table {} gave: 2 rows" in note and "Never write these lines" in note
    assert lookups_note([{"user": "hi", "reply": "hello", "tools": []}]) == ""
    text = router_context(turns, "escalate the first one")
    assert "User: show my cases" in text and "Assistant: SR 1 (P1), SR 2 (P3)" in text
    assert text.endswith("Classify this latest user message: escalate the first one")
    assert router_context([], "hi") == "hi"
    assert tool_line("query_table", {"table": "t"}, {"rows": []}) == 'query_table {"table": "t"} gave: {"rows": []}'


# ── the orchestrator in each mode ─────────────────────────────────────────────

class FakeCircuit:
    """Router says write; the loop calls one tool, then answers."""

    def __init__(self, plan: str = '["write"]') -> None:
        self.plan = plan
        self.router_texts: list[str] = []
        self.router_systems: list[str] = []
        self.loop_calls: list[dict[str, Any]] = []

    async def complete_internal(self, *, messages, **_kw):
        self.router_texts.append(messages[-1]["content"])
        self.router_systems.append(messages[0]["content"])
        return CircuitResponse('{"intent": "write", "plan": %s, "reply": null}' % self.plan, None, "stop", "m", 1, 1)

    async def complete(self, *, messages, session_id=None, **_kw):
        self.loop_calls.append({"messages": [dict(m) for m in messages], "session_id": session_id})
        if len(self.loop_calls) % 2 == 1:
            call = {"id": "c1", "type": "function",
                    "function": {"name": "update_row", "arguments": json.dumps({"table": "t", "pk_value": 1, "changes": {}})}}
            return CircuitResponse("", "S1", "tool_calls", "m", 1, 1, tool_calls=[call])
        return CircuitResponse("done", "S1", "stop", "m", 1, 1)


async def _orchestrator(monkeypatch: pytest.MonkeyPatch, mode: str, plan: str = '["write"]') -> tuple[Any, FakeCircuit]:
    monkeypatch.setenv("CHAT_MEMORY_MODE", mode)
    monkeypatch.setenv("POSTGRES_DSN", "postgresql+asyncpg://localhost:5432/t")

    async def upsert_user(_db, **_kw):
        return SimpleNamespace(id=1, active=True, display_name="Test User")

    async def dispatch(name, args, ctx):
        return {"table": "t", "pk_value": 1, "updated": 1}

    async def no_mirror(self, _session):
        return None

    class NoAudit:
        async def write(self, **_kw):
            return None

    class NoDb:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr(engine, "upsert_user", upsert_user)
    monkeypatch.setattr(engine, "dispatch", dispatch)
    monkeypatch.setattr(SessionStore, "_mirror_to_db", no_mirror)
    from se_engine.config import Settings

    settings = Settings()
    redis = fakeredis.aioredis.FakeRedis()
    circuit = FakeCircuit(plan)
    orch = engine.Orchestrator(settings, redis, lambda: NoDb(), circuit,
                               SessionStore(settings, redis, None), NoAudit(), None, None)

    async def no_reply(*_a):
        return None

    orch._reply = no_reply
    return orch, circuit


async def _say(orch, text: str) -> None:
    await orch.handle({"request_id": "r", "person_email": "u@cisco.com", "person_id": "p",
                       "webex_thread_id": THREAD, "text": text})


async def test_mode_circuit_is_the_original_behaviour(monkeypatch: pytest.MonkeyPatch) -> None:
    orch, circuit = await _orchestrator(monkeypatch, "circuit")
    await _say(orch, "accept handoff 1")
    await _say(orch, "yes")
    assert circuit.router_texts == ["accept handoff 1", "yes"]  # the router sees no context
    assert all(s == engine._ROUTER_SYSTEM_PROMPT for s in circuit.router_systems)  # the original prompt
    first, second, third = circuit.loop_calls[:3]
    assert first["session_id"] is None and second["session_id"] == "S1"
    assert second["messages"][0]["role"] == "system"  # the whole request again
    assert third["messages"][0]["role"] == "system" and third["session_id"] == "S1"


async def test_mode_circuit_delta_sends_only_what_circuit_has_not_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    orch, circuit = await _orchestrator(monkeypatch, "circuit_delta")
    await _say(orch, "accept handoff 1")
    await _say(orch, "yes")
    first, second, third, _fourth = circuit.loop_calls
    assert first["session_id"] is None and first["messages"][0]["role"] == "system"
    assert second["session_id"] == "S1"
    assert [m["role"] for m in second["messages"]] == ["assistant", "tool"]  # only the new messages
    assert [m["role"] for m in third["messages"]] == ["user"]  # next message: no prompt again
    assert third["messages"][0]["content"] == "yes"
    assert "Classify this latest user message: yes" in circuit.router_texts[1]


async def test_mode_local_keeps_memory_here_and_never_uses_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    orch, circuit = await _orchestrator(monkeypatch, "local")
    await _say(orch, "accept handoff 1")
    await _say(orch, "yes")
    assert all(c["session_id"] is None for c in circuit.loop_calls)
    third = circuit.loop_calls[2]["messages"]
    assert [m["role"] for m in third] == ["system", "user", "assistant", "user"]
    assert third[1]["content"] == "accept handoff 1"
    assert third[2]["content"] == "done"
    assert "- update_row " in third[0]["content"]  # the lookup, as reference on the system prompt
    assert "User: accept handoff 1" in circuit.router_texts[1]
    assert circuit.router_systems[0] == engine._ROUTER_SYSTEM_PROMPT  # first message: nothing to show
    assert circuit.router_systems[1].endswith(engine._ROUTER_CONTEXT_RULE)
    session = await orch.sessions.load_or_create(thread_id=THREAD, actor_email="u@cisco.com", actor_user_id=1)
    assert session.circuit_session_id is None


# ── a session CIRCUIT no longer knows ─────────────────────────────────────────

# What CIRCUIT answered when probed with an unknown session id (6 Dec 2026).
UNKNOWN_SESSION = ('circuit-gateway 400 upstream: upstream error 400: {"error":{"message":'
                   '"list index out of range","type":"","param":"invalid_api_error","code":"error"}}')


def test_an_unknown_session_counts_as_a_dead_session() -> None:
    from se_engine.orchestrator.errors import CircuitGatewayError

    assert engine._poisoned_session_error(CircuitGatewayError(400, "upstream", UNKNOWN_SESSION))
    assert not engine._poisoned_session_error(CircuitGatewayError(502, "upstream", "bad gateway"))


@pytest.mark.parametrize("mode", ["circuit", "circuit_delta"])
async def test_a_dropped_session_is_reset_and_the_message_still_answered(monkeypatch, mode) -> None:
    from se_engine.orchestrator.errors import CircuitGatewayError

    orch, circuit = await _orchestrator(monkeypatch, mode)
    await _say(orch, "accept handoff 1")
    original = circuit.complete

    async def forgets_the_session(*, messages, session_id=None, **kw):
        if session_id == "S1":
            raise CircuitGatewayError(400, "upstream", UNKNOWN_SESSION)
        return await original(messages=messages, session_id=session_id, **kw)

    circuit.complete = forgets_the_session
    before = len(circuit.loop_calls)
    await _say(orch, "accept handoff 2")
    retry = circuit.loop_calls[before]
    assert retry["session_id"] is None and retry["messages"][0]["role"] == "system"
    # The new session is handed the conversation so far, not just this turn.
    assert [m["content"] for m in retry["messages"] if m["role"] == "user"] == ["accept handoff 1", "accept handoff 2"]



async def test_delta_never_sends_an_empty_request_on_the_second_step_of_a_plan(monkeypatch) -> None:
    orch, circuit = await _orchestrator(monkeypatch, "circuit_delta", plan='["write", "dashboard"]')
    await _say(orch, "add the deal, then chart the pipeline")
    assert len(circuit.loop_calls) == 4
    assert all(c["messages"] for c in circuit.loop_calls)
    step2 = circuit.loop_calls[2]
    assert step2["session_id"] == "S1"
    assert [m["role"] for m in step2["messages"]] == ["user"]
    cue = step2["messages"][0]["content"]
    assert cue.startswith("Now build the dashboard") and "add the deal, then chart the pipeline" in cue



# ── switching the mode in the portal while a chat is open ────────────────────


async def test_switching_from_local_to_circuit_delta_keeps_the_conversation(monkeypatch) -> None:
    orch, circuit = await _orchestrator(monkeypatch, "local")
    await _say(orch, "accept handoff 1")
    monkeypatch.setenv("CHAT_MEMORY_MODE", "circuit_delta")
    before = len(circuit.loop_calls)
    await _say(orch, "yes")
    first, second = circuit.loop_calls[before:before + 2]
    assert first["session_id"] is None  # a new CIRCUIT session ...
    assert [m["content"] for m in first["messages"] if m["role"] == "user"] == ["accept handoff 1", "yes"]  # ... seeded
    assert second["session_id"] == "S1" and second["messages"][0]["role"] != "system"  # then deltas only


async def test_a_round_trip_through_local_does_not_reuse_a_stale_circuit_session(monkeypatch) -> None:
    orch, circuit = await _orchestrator(monkeypatch, "circuit_delta")
    await _say(orch, "accept handoff 1")  # CIRCUIT session S1 holds this turn only
    monkeypatch.setenv("CHAT_MEMORY_MODE", "local")
    await _say(orch, "accept handoff 2")  # S1 never sees it
    session = await orch.sessions.load_or_create(thread_id=THREAD, actor_email="u@cisco.com", actor_user_id=1)
    assert session.circuit_session_id is None  # let go when local took over
    monkeypatch.setenv("CHAT_MEMORY_MODE", "circuit_delta")
    before = len(circuit.loop_calls)
    await _say(orch, "accept handoff 3")
    first = circuit.loop_calls[before]
    assert first["session_id"] is None
    assert [m["content"] for m in first["messages"] if m["role"] == "user"] == [
        "accept handoff 1", "accept handoff 2", "accept handoff 3"]


async def test_a_new_conversation_in_circuit_mode_is_sent_exactly_as_before(monkeypatch) -> None:
    orch, circuit = await _orchestrator(monkeypatch, "circuit")
    await _say(orch, "accept handoff 1")
    first = circuit.loop_calls[0]["messages"]
    assert [m["role"] for m in first] == ["system", "user"]
    assert "Reference: data you looked up" not in first[0]["content"]
