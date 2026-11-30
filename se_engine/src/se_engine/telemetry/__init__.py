"""OpenTelemetry tracing helpers for SE Engine (tracing demo, 2026-11-19).

This package depends ONLY on ``opentelemetry-api``. With no SDK installed, or with
``OTEL_SDK_DISABLED=true`` (the compose default), every call here is a no-op:
the span code runs but records nothing, exactly as the Traces explainer says
(§3.1.1 "Switch on telemetry"). The SDK, the exporters and the zero-code
instrumentations are installed in the image through the ``otel`` extra and
switched on by the ``opentelemetry-instrument`` launcher in compose.

What lives here:

* ``tracer`` — the hand-written spans' tracer (instrumentation scope ``se_engine``).
* Redis-stream context propagation (explainer §4.2 "Message queues"): the
  zero-code redis instrumentation records each ``XADD`` but never carries the
  trace context inside the message, so every hop through a stream would start a
  new trace. ``with_trace_context`` writes a W3C ``traceparent`` field into the
  stream entry; ``consume_span`` reads it back on the consumer side, either as
  the PARENT (chat path: one end-to-end trace) or as a span LINK (writeback,
  sync, RAGaaS: delayed/retried work gets its own trace, linked to the cause).
* ``SE_TRACE_STREAM_PROPAGATION=false`` switches the stream propagation off on
  both sides, so the demo can show the broken chain of explainer §4 "Where the
  chain breaks" and then switch it back on.
* ``add_trace_ids`` — a structlog processor that stamps ``trace_id``/``span_id``
  on every log line, so logs and traces can be joined.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from typing import Any, TypeVar

from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.trace import Link, Span, SpanKind, Status, StatusCode

TRACER_NAME = "se_engine"
tracer = trace.get_tracer(TRACER_NAME)

_F = TypeVar("_F", bound=MutableMapping[Any, Any])

# The W3C Trace Context carrier keys we copy into / out of a stream entry.
_STREAM_KEYS = ("traceparent", "tracestate")

__all__ = [
    "Link",
    "Span",
    "SpanKind",
    "Status",
    "StatusCode",
    "TRACER_NAME",
    "add_trace_ids",
    "consume_span",
    "context_from_fields",
    "current_span",
    "mark_error",
    "produce_span",
    "root_span",
    "set_attrs",
    "stream_propagation_enabled",
    "tracer",
    "with_trace_context",
]


def _truthy(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def stream_propagation_enabled() -> bool:
    """``SE_TRACE_STREAM_PROPAGATION`` (default on). Read per call so a demo can
    flip it with a container restart and no rebuild."""
    return _truthy(os.getenv("SE_TRACE_STREAM_PROPAGATION"), True)


def current_span() -> Span:
    return trace.get_current_span()


def set_attrs(span: Span, **attrs: Any) -> None:
    """Set attributes, skipping ``None`` values. Keyword names use ``__`` for
    dots, e.g. ``se__request_id`` -> ``se.request_id``."""
    for key, value in attrs.items():
        if value is None:
            continue
        span.set_attribute(key.replace("__", "."), value)


def mark_error(span: Span, error: BaseException | str, *, error_type: str | None = None) -> None:
    """Mark a span as failed when the code handles the error itself (so the
    automatic exception recording of ``start_as_current_span`` never fires)."""
    if isinstance(error, BaseException):
        span.record_exception(error)
        etype = error_type or type(error).__name__
        message = str(error)
    else:
        etype = error_type or "error"
        message = error
    span.set_attribute("error.type", etype)
    span.set_status(Status(StatusCode.ERROR, message[:200]))


# ────────── Redis stream context propagation ──────────


def with_trace_context(fields: _F) -> _F:
    """Write the current trace context into a stream entry and return it.

    Adds a ``traceparent`` (and ``tracestate`` when present) field. With no
    active span, no SDK, or propagation switched off, the entry is unchanged."""
    if not stream_propagation_enabled():
        return fields
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    for key in _STREAM_KEYS:
        if key in carrier:
            fields[key] = carrier[key]
    return fields


def _as_str(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def context_from_fields(fields: Mapping[Any, Any]) -> otel_context.Context | None:
    """Read the trace context back out of a stream entry (str or bytes keys)."""
    if not stream_propagation_enabled():
        return None
    carrier: dict[str, str] = {}
    for raw_key, raw_value in fields.items():
        key = _as_str(raw_key)
        if key in _STREAM_KEYS:
            carrier[key] = _as_str(raw_value)
    if not carrier:
        return None
    return propagate.extract(carrier)


@contextmanager
def produce_span(
    stream: str, fields: dict[str, Any], **attrs: Any
) -> Iterator[Span]:
    """A PRODUCER span around an ``XADD``; injects the context into ``fields``
    from INSIDE the span, so the consumer's span hangs under this one."""
    with tracer.start_as_current_span(
        f"send {stream}",
        kind=SpanKind.PRODUCER,
        attributes={
            "messaging.system": "redis",
            "messaging.destination.name": stream,
            "messaging.operation.type": "send",
        },
    ) as span:
        set_attrs(span, **attrs)
        with_trace_context(fields)
        yield span


@contextmanager
def consume_span(
    name: str,
    fields: Mapping[Any, Any],
    *,
    stream: str,
    entry_id: str | None = None,
    link_only: bool = False,
    **attrs: Any,
) -> Iterator[Span]:
    """A CONSUMER span for one stream entry.

    ``link_only=False`` (chat path): the producer's span becomes the PARENT, so
    the whole journey is one trace. ``link_only=True`` (async work that can be
    delayed or retried): a NEW trace starts here, with a span link back to the
    producer (explainer §4.2: "connected with a link rather than a parent")."""
    extracted = context_from_fields(fields)
    links: list[Link] = []
    parent: otel_context.Context | None = None
    if link_only:
        parent = otel_context.Context()  # always a fresh root
        if extracted is not None:
            sc = trace.get_current_span(extracted).get_span_context()
            if sc.is_valid:
                links.append(Link(sc, {"se.link.reason": "queued_from"}))
    elif extracted is not None:
        parent = extracted
    attributes: dict[str, Any] = {
        "messaging.system": "redis",
        "messaging.destination.name": stream,
        "messaging.operation.type": "process",
    }
    if entry_id:
        attributes["messaging.message.id"] = entry_id
    request_id = fields.get("request_id") or fields.get(b"request_id")
    if request_id:
        attributes["se.request_id"] = _as_str(request_id)
    with tracer.start_as_current_span(
        name,
        context=parent,
        kind=SpanKind.CONSUMER,
        links=links,
        attributes=attributes,
    ) as span:
        set_attrs(span, **attrs)
        yield span


@contextmanager
def root_span(name: str, *, kind: SpanKind = SpanKind.INTERNAL, **attrs: Any) -> Iterator[Span]:
    """Start a NEW trace, whatever is current. Used where work starts without an
    incoming request: a poll cycle, a timer — zero-code tracing gives those no
    root at all (explainer §3.1.2 Limitations)."""
    with tracer.start_as_current_span(name, context=otel_context.Context(), kind=kind) as span:
        set_attrs(span, **attrs)
        yield span


# ────────── log correlation ──────────


def add_trace_ids(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: add ``trace_id`` / ``span_id`` of the current span."""
    sc = trace.get_current_span().get_span_context()
    if sc.is_valid:
        event_dict.setdefault("trace_id", format(sc.trace_id, "032x"))
        event_dict.setdefault("span_id", format(sc.span_id, "016x"))
    return event_dict
