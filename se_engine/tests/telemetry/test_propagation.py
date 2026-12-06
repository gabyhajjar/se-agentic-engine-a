"""Redis-stream context propagation (explainer §4.2) and the log correlation."""

from __future__ import annotations

from typing import Any

import pytest

from se_engine import telemetry

from .conftest import Spans


def _trace_id(traceparent: str) -> str:
    return traceparent.split("-")[1]


def test_no_active_span_adds_nothing(spans: Spans) -> None:
    fields: dict[str, Any] = {"request_id": "r1"}
    telemetry.with_trace_context(fields)
    assert fields == {"request_id": "r1"}


def test_parent_mode_continues_the_same_trace(spans: Spans) -> None:
    fields: dict[str, Any] = {"request_id": "r1"}
    with telemetry.root_span("webex receive"):
        with telemetry.produce_span("queue:incoming", fields):
            pass
    assert "traceparent" in fields

    # Consumer side: bytes keys, exactly as redis-py returns them.
    raw = {k.encode(): str(v).encode() for k, v in fields.items()}
    with telemetry.consume_span(
        "process queue:incoming", raw, stream="queue:incoming", entry_id="1-0"
    ):
        pass

    producer = spans.named("send queue:incoming")
    consumer = spans.named("process queue:incoming")
    assert consumer.context.trace_id == producer.context.trace_id
    assert consumer.parent is not None
    assert consumer.parent.span_id == producer.context.span_id
    assert consumer.attributes["se.request_id"] == "r1"
    assert consumer.attributes["messaging.message.id"] == "1-0"
    assert format(producer.context.trace_id, "032x") == _trace_id(fields["traceparent"])


def test_link_mode_starts_a_new_trace_linked_to_the_cause(spans: Spans) -> None:
    fields: dict[str, Any] = {"request_id": "r2", "table": "funnel"}
    with telemetry.root_span("chat turn"):
        telemetry.with_trace_context(fields)
    cause = spans.named("chat turn")

    with telemetry.consume_span(
        "process queue:writeback", fields, stream="queue:writeback", link_only=True
    ):
        pass
    wb = spans.named("process queue:writeback")
    assert wb.context.trace_id != cause.context.trace_id
    assert wb.parent is None
    assert len(wb.links) == 1
    assert wb.links[0].context.trace_id == cause.context.trace_id


def test_link_mode_is_a_root_even_inside_another_span(spans: Spans) -> None:
    with telemetry.root_span("outer"):
        with telemetry.consume_span("process q", {}, stream="q", link_only=True):
            pass
    assert spans.named("process q").parent is None


def test_switching_propagation_off_breaks_the_chain(
    spans: Spans, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SE_TRACE_STREAM_PROPAGATION=false: the demo's 'broken chain' switch."""
    fields: dict[str, Any] = {"request_id": "r3"}
    with telemetry.root_span("webex receive"):
        with telemetry.produce_span("queue:incoming", fields):
            pass
    assert "traceparent" in fields

    monkeypatch.setenv("SE_TRACE_STREAM_PROPAGATION", "false")
    fresh: dict[str, Any] = {}
    with telemetry.root_span("again"):
        telemetry.with_trace_context(fresh)
    assert "traceparent" not in fresh
    # Even an entry that still carries a traceparent is ignored on read.
    with telemetry.consume_span("process queue:incoming", fields, stream="queue:incoming"):
        pass
    consumer = spans.named("process queue:incoming")
    assert consumer.parent is None
    assert consumer.context.trace_id != spans.named("webex receive").context.trace_id


def test_add_trace_ids_stamps_log_lines(spans: Spans) -> None:
    assert telemetry.add_trace_ids(None, "info", {"event": "x"}) == {"event": "x"}
    with telemetry.root_span("logged") as span:
        out = telemetry.add_trace_ids(None, "info", {"event": "x"})
    assert out["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert out["span_id"] == format(span.get_span_context().span_id, "016x")


def test_mark_error_sets_status_and_type(spans: Spans) -> None:
    with telemetry.root_span("failing") as span:
        telemetry.mark_error(span, ValueError("boom"))
    s = spans.named("failing")
    assert s.status.status_code.name == "ERROR"
    assert s.attributes["error.type"] == "ValueError"
    assert s.events[0].name == "exception"
