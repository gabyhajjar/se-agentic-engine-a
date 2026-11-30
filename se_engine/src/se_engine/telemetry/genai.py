"""Agentic-AI observability: GenAI spans, chat content and token metrics.

Follows the OpenTelemetry GenAI semantic conventions so any backend that
understands them (Splunk Observability Cloud included) can group LLM calls,
agent runs and tool calls:

* ``invoke_agent se-engine`` — one span per user turn (the agent run).
* ``chat <model>``            — one span per CIRCUIT call (``se_engine.circuit``).
* ``execute_tool <name>``     — one span per tool call the model requested.

Attributes carry the model, the tier (router/read/write/dashboard), the token
usage, the finish reason and the tools the model asked for. With
``OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`` they also carry the
conversation itself — the messages sent to the model and its answer — so the
back-and-forth between the agent and the LLM is readable in the trace. (SE
Engine data is fictional; credentials never pass through here: the CIRCUIT
appkey and Okta token live in the request ``user`` field / headers, which are
never recorded.)

Metrics (OTel histograms, exported with the traces): ``gen_ai.client.token.usage``
and ``gen_ai.client.operation.duration``, each also emitted as ``se.llm.token.usage``
/ ``se.llm.operation.duration`` (the copies Splunk keeps as ordinary metrics).

CIRCUIT is an OpenAI-shaped gateway, but SE Engine calls it with plain httpx,
not the OpenAI SDK — so no ready-made GenAI instrumentation can see these calls.
Everything here is hand-written (explainer §3.1.1.1).
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from opentelemetry import metrics

from . import Span, SpanKind, set_attrs, tracer

PROVIDER = "cisco.circuit"
AGENT_NAME = "se-engine"

# Per-part cap keeps one huge tool result from crowding out the conversation;
# the whole attribute stays under the Splunk distro's 12,000-char default limit.
_PART_MAX_CHARS = 2000

# Bucket boundaries from the GenAI semantic conventions: one call here can use
# 30,000+ tokens, far past the SDK's default top bucket (10,000).
_TOKEN_BUCKETS: list[float] = [1, 4, 16, 64, 256, 1024, 4096, 16384, 65536, 262144, 1048576]
_DURATION_BUCKETS = [0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.64, 1.28, 2.56, 5.12,
                     10.24, 20.48, 40.96, 81.92]

_meter = metrics.get_meter("se_engine.genai")


def _histograms(name: str, unit: str, description: str, buckets: list[float]) -> list[Any]:
    return [
        _meter.create_histogram(name, unit=unit, description=description,
                                explicit_bucket_boundaries_advisory=buckets),
        # Splunk Observability Cloud does not keep gen_ai.client.* metrics that
        # carry the full GenAI attribute set as ordinary metrics (verified on
        # au0, 2026-11-23: the same data under another name is kept). The
        # se.llm.* copy is what charts and detectors use.
        _meter.create_histogram(name.replace("gen_ai.client.", "se.llm."), unit=unit,
                                description=description,
                                explicit_bucket_boundaries_advisory=buckets),
    ]


_token_usage = _histograms(
    "gen_ai.client.token.usage", "{token}",
    "Tokens used per CIRCUIT call, by type (input/output).", _TOKEN_BUCKETS,
)
_operation_duration = _histograms(
    "gen_ai.client.operation.duration", "s",
    "Duration of each CIRCUIT call, including in-call 429 backoff.", _DURATION_BUCKETS,
)


def capture_content() -> bool:
    """``OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`` (the standard
    OTel switch; default off). Accepts true/false and the newer span_only /
    span_and_event values."""
    value = (os.getenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") or "").strip().lower()
    return value in {"true", "1", "yes", "on", "span_only", "span_and_event"}


# Splunk Observability Cloud drops the GenAI content attributes
# (gen_ai.input.messages, gen_ai.output.messages, gen_ai.system_instructions,
# gen_ai.tool.call.arguments/result) from APM span tags — observed on the au0
# realm, 2026-11-20 — while the same text under any other name is kept. So when
# content capture is on, each one is ALSO written under an se.* name, which is
# what the demo notebook and Splunk's span view read.
_MIRROR = {
    "gen_ai.system_instructions": "se.llm.system_instructions",
    "gen_ai.input.messages": "se.llm.input_messages",
    "gen_ai.output.messages": "se.llm.output_messages",
    "gen_ai.tool.call.arguments": "se.tool.arguments",
    "gen_ai.tool.call.result": "se.tool.result",
}


def _set_content(span: Span, key: str, value: str) -> None:
    span.set_attribute(key, value)
    mirror = _MIRROR.get(key)
    if mirror:
        span.set_attribute(mirror, value)


def content_max_chars() -> int:
    try:
        return max(500, int(os.getenv("SE_TRACE_CONTENT_MAX_CHARS", "10000")))
    except ValueError:
        return 10000


# ────────── per-turn context: tier + token accumulator ──────────


@dataclass
class TurnUsage:
    """Token totals for one agent run, summed over every CIRCUIT call in it."""

    input_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 0
    tool_calls: int = 0


_turn: ContextVar[TurnUsage | None] = ContextVar("se_genai_turn", default=None)
_tier: ContextVar[str | None] = ContextVar("se_genai_tier", default=None)


def current_turn() -> TurnUsage | None:
    return _turn.get()


def current_tier() -> str | None:
    return _tier.get()


@contextmanager
def llm_tier(tier: str) -> Iterator[None]:
    """Label every CIRCUIT call made inside the block with its model tier."""
    token = _tier.set(tier)
    try:
        yield
    finally:
        _tier.reset(token)


# ────────── message conversion (OpenAI shape -> GenAI semconv parts) ──────────


def _clip(text: str, limit: int = _PART_MAX_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"… [{len(text) - limit} chars truncated]"


def _parse_args(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return _clip(raw)
    return raw


def _parts(msg: dict[str, Any]) -> list[dict[str, Any]]:
    role = msg.get("role")
    parts: list[dict[str, Any]] = []
    content = msg.get("content")
    if role == "tool":
        parts.append(
            {
                "type": "tool_call_response",
                "id": msg.get("tool_call_id"),
                "response": _clip(content or ""),
            }
        )
        return parts
    if content:
        parts.append({"type": "text", "content": _clip(str(content))})
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        parts.append(
            {
                "type": "tool_call",
                "id": tc.get("id"),
                "name": fn.get("name"),
                "arguments": _parse_args(fn.get("arguments")),
            }
        )
    return parts


def _fit(messages: list[dict[str, Any]], limit: int) -> str:
    """JSON-encode, dropping the OLDEST messages until it fits (the newest turns
    are the ones a reader needs). Keeps the JSON valid, unlike a blind cut."""
    dropped = 0
    while True:
        body = list(messages)
        if dropped:
            body = [
                {
                    "role": "system",
                    "parts": [{"type": "text", "content": f"[{dropped} earlier messages omitted]"}],
                },
                *body,
            ]
        encoded = json.dumps(body, default=str, ensure_ascii=False)
        if len(encoded) <= limit or len(messages) <= 1:
            return encoded[:limit]
        messages = messages[1:]
        dropped += 1


def input_messages(messages: Sequence[dict[str, Any]]) -> tuple[str | None, str]:
    """Split OpenAI-shaped messages into (system_instructions, input_messages)
    as GenAI-semconv JSON strings."""
    limit = content_max_chars()
    system_texts = [str(m.get("content") or "") for m in messages if m.get("role") == "system"]
    system = None
    if system_texts:
        system = json.dumps(
            [{"type": "text", "content": _clip("\n\n".join(system_texts), limit - 200)}],
            ensure_ascii=False,
        )
    converted = [
        {"role": m.get("role"), "parts": _parts(m)}
        for m in messages
        if m.get("role") != "system"
    ]
    return system, _fit(converted, limit)


def output_messages(message: dict[str, Any], finish_reason: str | None) -> str:
    out = {"role": message.get("role") or "assistant", "parts": _parts(message)}
    if finish_reason:
        out["finish_reason"] = finish_reason
    return _fit([out], content_max_chars())


def text_message(role: str, text: str) -> str:
    """One plain text message as semconv JSON (agent input / final answer)."""
    return _fit([{"role": role, "parts": [{"type": "text", "content": _clip(text)}]}], content_max_chars())


# ────────── spans ──────────


@contextmanager
def chat_span(
    *,
    model: str,
    messages: Sequence[dict[str, Any]],
    tools: Sequence[str] | None,
    request_id: str | None,
    conversation_id: str | None,
    actor_email: str | None,
    temperature: float | None,
    max_tokens: int | None,
    server_address: str | None,
) -> Iterator[Span]:
    """The ``chat <model>`` CLIENT span around one CIRCUIT completion."""
    tier = current_tier()
    with tracer.start_as_current_span(
        f"chat {model}",
        kind=SpanKind.CLIENT,
        attributes={
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": PROVIDER,
            "gen_ai.system": PROVIDER,  # older name, still read by some backends
            "gen_ai.request.model": model,
        },
    ) as span:
        set_attrs(
            span,
            gen_ai__request__temperature=temperature,
            gen_ai__request__max_tokens=max_tokens,
            gen_ai__conversation__id=conversation_id,
            server__address=server_address,
            se__request_id=request_id,
            se__agent__tier=tier,
            enduser__id=actor_email,
        )
        if tools:
            span.set_attribute("se.llm.tools_offered", list(tools))
        if capture_content():
            system, inputs = input_messages(messages)
            if system:
                _set_content(span, "gen_ai.system_instructions", system)
            _set_content(span, "gen_ai.input.messages", inputs)
        span.set_attribute("se.llm.input_message_count", len(messages))
        yield span


def record_chat_result(
    span: Span,
    *,
    request_model: str,
    response_model: str | None,
    finish_reason: str | None,
    input_tokens: int,
    output_tokens: int,
    message: dict[str, Any],
) -> None:
    """Attach the response to the chat span, add it to the turn totals, and
    record the token metrics."""
    tool_names = [
        (tc.get("function") or {}).get("name") or ""
        for tc in (message.get("tool_calls") or [])
    ]
    set_attrs(
        span,
        gen_ai__response__model=response_model,
        gen_ai__usage__input_tokens=input_tokens,
        gen_ai__usage__output_tokens=output_tokens,
    )
    if finish_reason:
        span.set_attribute("gen_ai.response.finish_reasons", [finish_reason])
    if tool_names:
        span.set_attribute("se.llm.tool_calls_requested", tool_names)
    if capture_content():
        _set_content(span, "gen_ai.output.messages", output_messages(message, finish_reason))

    turn = current_turn()
    if turn is not None:
        turn.input_tokens += input_tokens
        turn.output_tokens += output_tokens
        turn.llm_calls += 1

    attrs = _metric_attrs(request_model)
    for h in _token_usage:
        h.record(input_tokens, {**attrs, "gen_ai.token.type": "input"})
        h.record(output_tokens, {**attrs, "gen_ai.token.type": "output"})


def record_chat_duration(request_model: str, seconds: float, error_type: str | None) -> None:
    attrs = _metric_attrs(request_model)
    if error_type:
        attrs["error.type"] = error_type
    for h in _operation_duration:
        h.record(seconds, attrs)


def _metric_attrs(request_model: str) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": PROVIDER,
        "gen_ai.request.model": request_model,
    }
    tier = current_tier()
    if tier:
        attrs["se.agent.tier"] = tier
    return attrs


@contextmanager
def agent_span(
    *,
    request_id: str | None,
    conversation_id: str | None,
    actor_email: str | None,
    user_text: str | None,
) -> Iterator[tuple[Span, TurnUsage]]:
    """``invoke_agent se-engine`` — one agent run (one user message). Collects
    the token totals of every CIRCUIT call made inside it."""
    usage = TurnUsage()
    token = _turn.set(usage)
    start = time.perf_counter()
    try:
        with tracer.start_as_current_span(
            f"invoke_agent {AGENT_NAME}",
            kind=SpanKind.INTERNAL,
            attributes={
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.provider.name": PROVIDER,
                "gen_ai.agent.name": AGENT_NAME,
            },
        ) as span:
            set_attrs(
                span,
                gen_ai__conversation__id=conversation_id,
                se__request_id=request_id,
                enduser__id=actor_email,
            )
            if user_text is not None:
                span.set_attribute("se.message.length", len(user_text))
                if capture_content():
                    _set_content(span, "gen_ai.input.messages", text_message("user", user_text))
            try:
                yield span, usage
            finally:
                span.set_attribute("gen_ai.usage.input_tokens", usage.input_tokens)
                span.set_attribute("gen_ai.usage.output_tokens", usage.output_tokens)
                span.set_attribute("se.llm.calls", usage.llm_calls)
                span.set_attribute("se.tool.calls", usage.tool_calls)
                span.set_attribute("se.agent.duration_s", round(time.perf_counter() - start, 3))
    finally:
        _turn.reset(token)


def record_agent_answer(span: Span, answer: str) -> None:
    span.set_attribute("se.reply.length", len(answer))
    if capture_content():
        _set_content(span, "gen_ai.output.messages", text_message("assistant", answer))


@contextmanager
def tool_span(name: str, call_id: str | None, arguments: dict[str, Any]) -> Iterator[Span]:
    """``execute_tool <name>`` — one tool call the model asked for."""
    turn = current_turn()
    if turn is not None:
        turn.tool_calls += 1
    with tracer.start_as_current_span(
        f"execute_tool {name}",
        kind=SpanKind.INTERNAL,
        attributes={
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": name,
            "gen_ai.tool.type": "function",
        },
    ) as span:
        set_attrs(span, gen_ai__tool__call__id=call_id, se__agent__tier=current_tier())
        if capture_content():
            _set_content(
                span,
                "gen_ai.tool.call.arguments",
                _clip(json.dumps(arguments, default=str, ensure_ascii=False), content_max_chars()),
            )
        yield span


def record_tool_result(span: Span, result: dict[str, Any]) -> None:
    error = result.get("error") if isinstance(result, dict) else None
    if error:
        span.set_attribute("se.tool.error", str(error))
        # A tool error is fed back to the model, which usually recovers — it is
        # a span event, not a failed span.
        span.add_event("tool_error", {"se.tool.error": str(error)})
    if capture_content():
        _set_content(
            span,
            "gen_ai.tool.call.result",
            _clip(json.dumps(result, default=str, ensure_ascii=False), content_max_chars()),
        )
