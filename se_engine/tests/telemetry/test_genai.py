"""Agentic-AI observability: CIRCUIT chat spans, chat content, token usage."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest
import respx
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from se_engine.circuit.client import CircuitClient
from se_engine.circuit.schemas import CompleteRequest, Message, Tool, ToolFunction
from se_engine.telemetry import genai

from .conftest import Spans


def _okta(mock: respx.MockRouter) -> None:
    mock.post(re.compile(r"https://okta\.test/.*")).mock(
        return_value=httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
    )


def _reply(tool_calls: list[dict[str, Any]] | None = None, content: str = "Here is your brief.") -> dict:
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {
        "choices": [{"message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": {"prompt_tokens": 812, "completion_tokens": 40, "total_tokens": 852},
        "model": "gemini-3.1-flash-lite",
    }


def _request() -> CompleteRequest:
    return CompleteRequest(
        model="gemini-3.1-flash-lite",
        messages=[
            Message(role="system", content="You are the SE Engine assistant."),
            Message(role="user", content="give me my daily brief"),
        ],
        tools=[Tool(function=ToolFunction(name="daily_brief", parameters={}))],
        session_id="circuit-sess-1",
        actor_email="hassan@example.com",
        request_id="01REQ",
    )


async def test_chat_span_carries_model_tier_tokens_and_tools(
    spans: Spans, circuit_client: CircuitClient
) -> None:
    tool_calls = [
        {"id": "call_1", "type": "function",
         "function": {"name": "daily_brief", "arguments": "{\"days\": 1}"}}
    ]
    with respx.mock() as mock:
        _okta(mock)
        mock.post(re.compile(r"https://circuit\.test/.*")).mock(
            return_value=httpx.Response(200, json=_reply(tool_calls))
        )
        with genai.llm_tier("read"):
            await circuit_client.complete(_request())

    s = spans.named("chat gemini-3.1-flash-lite")
    a = s.attributes
    assert s.kind.name == "CLIENT"
    assert a["gen_ai.operation.name"] == "chat"
    assert a["gen_ai.provider.name"] == "cisco.circuit"
    assert a["gen_ai.request.model"] == "gemini-3.1-flash-lite"
    assert a["se.agent.tier"] == "read"
    assert a["gen_ai.usage.input_tokens"] == 812
    assert a["gen_ai.usage.output_tokens"] == 40
    assert tuple(a["gen_ai.response.finish_reasons"]) == ("tool_calls",)
    assert tuple(a["se.llm.tool_calls_requested"]) == ("daily_brief",)
    assert tuple(a["se.llm.tools_offered"]) == ("daily_brief",)
    assert a["gen_ai.conversation.id"] == "circuit-sess-1"
    assert a["se.request_id"] == "01REQ"
    assert a["server.address"] == "circuit.test"
    # Content capture is OFF by default: no conversation on the span.
    assert "gen_ai.input.messages" not in a
    assert "gen_ai.output.messages" not in a


async def test_chat_content_captured_when_switched_on(
    spans: Spans, circuit_client: CircuitClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "true")
    with respx.mock() as mock:
        _okta(mock)
        mock.post(re.compile(r"https://circuit\.test/.*")).mock(
            return_value=httpx.Response(200, json=_reply())
        )
        await circuit_client.complete(_request())

    a = spans.named("chat gemini-3.1-flash-lite").attributes
    system = json.loads(a["gen_ai.system_instructions"])
    assert system[0]["content"] == "You are the SE Engine assistant."
    inputs = json.loads(a["gen_ai.input.messages"])
    assert inputs == [
        {"role": "user", "parts": [{"type": "text", "content": "give me my daily brief"}]}
    ]
    # Mirrored under se.* names, because Splunk APM drops the gen_ai content keys.
    assert a["se.llm.input_messages"] == a["gen_ai.input.messages"]
    assert a["se.llm.output_messages"] == a["gen_ai.output.messages"]
    assert a["se.llm.system_instructions"] == a["gen_ai.system_instructions"]
    output = json.loads(a["gen_ai.output.messages"])
    assert output[0]["role"] == "assistant"
    assert output[0]["parts"][0]["content"] == "Here is your brief."
    assert output[0]["finish_reason"] == "stop"
    # Never the credentials: the appkey travels in the request `user` field.
    flat = json.dumps({k: str(v) for k, v in a.items()})
    assert "test-appkey" not in flat


async def test_rate_limit_waits_become_span_events(
    spans: Spans, circuit_client: CircuitClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr("se_engine.circuit.client.asyncio.sleep", no_sleep)
    with respx.mock() as mock:
        _okta(mock)
        mock.post(re.compile(r"https://circuit\.test/.*")).mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "15"}, json={}),
                httpx.Response(429, json={}),
                httpx.Response(200, json=_reply()),
            ]
        )
        await circuit_client.complete(_request())

    s = spans.named("chat gemini-3.1-flash-lite")
    waits = [e for e in s.events if e.name == "gen_ai.rate_limited"]
    assert [e.attributes["se.retry_after_s"] for e in waits] == [15, 15]
    assert s.status.status_code.name == "UNSET"


async def test_failed_call_is_an_error_span(
    spans: Spans, circuit_client: CircuitClient
) -> None:
    circuit_client._RATE_LIMIT_BACKOFF = ()
    with respx.mock() as mock:
        _okta(mock)
        mock.post(re.compile(r"https://circuit\.test/.*")).mock(
            return_value=httpx.Response(429, json={})
        )
        with pytest.raises(Exception):
            await circuit_client.complete(_request())
    s = spans.named("chat gemini-3.1-flash-lite")
    assert s.status.status_code.name == "ERROR"


async def test_turn_totals_and_token_metrics(
    spans: Spans, circuit_client: CircuitClient, metric_reader: InMemoryMetricReader
) -> None:
    with respx.mock() as mock:
        _okta(mock)
        mock.post(re.compile(r"https://circuit\.test/.*")).mock(
            return_value=httpx.Response(200, json=_reply())
        )
        with genai.agent_span(
            request_id="01REQ", conversation_id="room-1",
            actor_email="hassan@example.com", user_text="brief",
        ) as (_span, usage):
            with genai.llm_tier("router"):
                await circuit_client.complete(_request())
            with genai.llm_tier("read"):
                await circuit_client.complete(_request())
        assert usage.llm_calls == 2

    agent = spans.named("invoke_agent se-engine")
    assert agent.attributes["gen_ai.usage.input_tokens"] == 1624
    assert agent.attributes["gen_ai.usage.output_tokens"] == 80
    assert agent.attributes["se.llm.calls"] == 2
    for chat in spans.starting("chat "):
        assert chat.parent is not None and chat.parent.span_id == agent.context.span_id

    data = metric_reader.get_metrics_data()
    points = [
        p
        for rm in data.resource_metrics
        for sm in rm.scope_metrics
        for m in sm.metrics
        if m.name == "gen_ai.client.token.usage"
        for p in m.data.data_points
    ]
    by_key = {
        (p.attributes.get("se.agent.tier"), p.attributes["gen_ai.token.type"]): p.sum
        for p in points
    }
    assert by_key[("router", "input")] >= 812
    assert by_key[("read", "output")] >= 40
    names = {m.name for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics}
    assert {"se.llm.token.usage", "se.llm.operation.duration"} <= names
    tok = next(m for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics
               if m.name == "se.llm.token.usage")
    assert 65536 in tok.data.data_points[0].explicit_bounds


def test_fit_drops_oldest_messages_and_stays_valid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SE_TRACE_CONTENT_MAX_CHARS", "600")
    history = [{"role": "user", "content": f"message {i} " + "x" * 150} for i in range(10)]
    _system, encoded = genai.input_messages(history)
    assert len(encoded) <= 600
    parsed = json.loads(encoded)
    assert parsed[0]["parts"][0]["content"].endswith("earlier messages omitted]")
    assert parsed[-1]["parts"][0]["content"].startswith("message 9")


def test_tool_messages_map_to_semconv_parts() -> None:
    _s, encoded = genai.input_messages(
        [
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "c1", "function": {"name": "query_table",
                                                       "arguments": "{\"table\": \"funnel\"}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "{\"rows\": []}"},
        ]
    )
    parsed = json.loads(encoded)
    assert parsed[0]["parts"] == [
        {"type": "tool_call", "id": "c1", "name": "query_table", "arguments": {"table": "funnel"}}
    ]
    assert parsed[1]["parts"] == [
        {"type": "tool_call_response", "id": "c1", "response": "{\"rows\": []}"}
    ]
