"""The agent's span tree: invoke_agent -> subtask -> execute_tool -> action.dispatch,
the tier label each LLM call sees, the traced reply XADD, and dispatch()'s span."""

from __future__ import annotations

from typing import Any

import pytest

from se_engine.actions import PermissionDenied, dispatch
from se_engine.orchestrator.circuit_client import CircuitResponse
from se_engine.orchestrator.sessions import Session
from se_engine.telemetry import genai

from ..actions.test_build_tools_filter import make_orchestrator
from ..actions.test_kill_switch import FakeAuthz, make_ctx, patch_handler
from .conftest import Spans


def _resp(text: str = "", tool_calls: list[dict[str, Any]] | None = None) -> CircuitResponse:
    return CircuitResponse(
        text=text, session_id=None, finish_reason="stop", model="m",
        usage_prompt_tokens=10, usage_completion_tokens=2, tool_calls=tool_calls,
    )


class FakeCircuit:
    """Router says 'read'; the read agent calls daily_brief once, then answers."""

    def __init__(self) -> None:
        self.tiers: list[str | None] = []
        self._main_calls = 0

    async def complete_internal(self, **_kw: Any) -> CircuitResponse:
        self.tiers.append(genai.current_tier())
        return _resp('{"intent": "read", "plan": ["read"], "reply": null}')

    async def complete(self, **_kw: Any) -> CircuitResponse:
        self.tiers.append(genai.current_tier())
        self._main_calls += 1
        if self._main_calls == 1:
            return _resp(tool_calls=[{
                "id": "call_1", "type": "function",
                "function": {"name": "daily_brief", "arguments": "{}"},
            }])
        return _resp("Good morning — 3 deals at risk.")


async def test_agent_span_tree_and_tiers(spans: Spans) -> None:
    orch = make_orchestrator()
    fake = FakeCircuit()
    orch.circuit = fake  # type: ignore[assignment]

    async def fake_dispatch(name: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        return {"error": "permission_denied"} if name == "nope" else {"deals_at_risk": 3}

    orch._dispatch_tool = fake_dispatch  # type: ignore[method-assign]
    session = Session(webex_thread_id="room-1", actor_email="a@example.com", actor_user_id=1)

    with genai.agent_span(
        request_id="01REQ", conversation_id="room-1",
        actor_email="a@example.com", user_text="brief me",
    ) as (span, usage):
        reply = await orch._run_pipeline(
            "01REQ", session, make_ctx(), "brief me", "a@example.com"
        )
        genai.record_agent_answer(span, reply)

    assert reply == "Good morning — 3 deals at risk."
    assert fake.tiers == ["router", "read", "read"]
    assert usage.tool_calls == 1

    agent = spans.named("invoke_agent se-engine")
    assert agent.attributes["se.intent"] == "read"
    assert tuple(agent.attributes["se.plan"]) == ("read",)
    assert agent.attributes["se.tool.calls"] == 1

    sub = spans.named("subtask read")
    assert sub.parent is not None and sub.parent.span_id == agent.context.span_id
    assert sub.attributes["se.turns_used"] == 2

    tool = spans.named("execute_tool daily_brief")
    assert tool.parent is not None and tool.parent.span_id == sub.context.span_id
    assert tool.attributes["gen_ai.tool.call.id"] == "call_1"
    assert tool.attributes["se.agent.tier"] == "read"


async def test_reply_xadd_carries_the_trace(spans: Spans) -> None:
    orch = make_orchestrator()
    with genai.agent_span(
        request_id="01REQ", conversation_id="room-1", actor_email="a@x", user_text="hi"
    ):
        await orch._reply("01REQ", "a@x", "hello")
    entries = await orch.redis.xrange(orch.settings.OUTGOING_STREAM)
    fields = {k.decode(): v.decode() for k, v in entries[-1][1].items()}
    agent = spans.named("invoke_agent se-engine")
    producer = spans.named(f"send {orch.settings.OUTGOING_STREAM}")
    assert producer.parent is not None and producer.parent.span_id == agent.context.span_id
    assert fields["traceparent"].split("-")[1] == format(agent.context.trace_id, "032x")
    assert fields["traceparent"].split("-")[2] == format(producer.context.span_id, "016x")


async def test_dispatch_span_allow(spans: Spans, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)
    await dispatch("list_tables", {}, make_ctx())
    s = spans.named("action.dispatch list_tables")
    assert s.attributes["se.action"] == "list_tables"
    assert s.attributes["se.authz"] == "allow"
    assert s.attributes["se.verb"] == "read"
    assert s.attributes["se.request_id"] == "req-1"
    assert s.attributes["enduser.id"] == "alice@example.com"
    assert "se.action.duration_ms" in s.attributes


async def test_dispatch_span_deny_is_an_error(
    spans: Spans, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake(ctx: Any, _parsed: Any) -> dict[str, Any]:
        return {"tables": []}

    patch_handler(monkeypatch, "list_tables", fake)
    with pytest.raises(PermissionDenied):
        await dispatch("list_tables", {}, make_ctx(authz=FakeAuthz(allow=False)))
    s = spans.named("action.dispatch list_tables")
    assert s.attributes["se.authz"] == "deny"
    assert s.status.status_code.name == "ERROR"
