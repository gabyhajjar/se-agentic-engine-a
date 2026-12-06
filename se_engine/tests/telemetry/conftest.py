"""An in-memory OpenTelemetry SDK for the tracing tests.

Production code only depends on the OTel API (a no-op without an SDK). These
tests install a real TracerProvider + MeterProvider once per session, with an
in-memory span exporter and metric reader, then assert on what was recorded.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

# Re-export the CIRCUIT client fixtures (respx-mocked Okta + CIRCUIT) for test_genai.
from ..circuit.conftest import (  # noqa: E402, F401
    circuit_client,
    redis_fake,
    settings,
    token_mgr,
)

_EXPORTER = InMemorySpanExporter()
_READER = InMemoryMetricReader()
_installed = False


def _install() -> None:
    global _installed
    if _installed:
        return
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
    trace.set_tracer_provider(provider)
    metrics.set_meter_provider(MeterProvider(metric_readers=[_READER]))
    _installed = True


class Spans:
    def __init__(self, exporter: InMemorySpanExporter) -> None:
        self._exporter = exporter

    def all(self) -> list[ReadableSpan]:
        return list(self._exporter.get_finished_spans())

    def named(self, name: str) -> ReadableSpan:
        found = [s for s in self.all() if s.name == name]
        assert found, f"no span named {name!r}; have {[s.name for s in self.all()]}"
        return found[-1]

    def starting(self, prefix: str) -> list[ReadableSpan]:
        return [s for s in self.all() if s.name.startswith(prefix)]


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> Iterator[Spans]:
    _install()
    _EXPORTER.clear()
    monkeypatch.delenv("SE_TRACE_STREAM_PROPAGATION", raising=False)
    monkeypatch.delenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", raising=False)
    yield Spans(_EXPORTER)
    _EXPORTER.clear()


@pytest.fixture
def metric_reader() -> InMemoryMetricReader:
    _install()
    return _READER
