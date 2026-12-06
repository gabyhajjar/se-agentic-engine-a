"""The message_handle audit row carries what the message cost."""

import time

from se_engine.orchestrator.engine import _usage_payload
from se_engine.telemetry.genai import TurnUsage


def test_usage_payload_reports_tokens_calls_and_duration() -> None:
    usage = TurnUsage(input_tokens=1200, output_tokens=80, llm_calls=3, tool_calls=2)
    payload = _usage_payload(usage, time.perf_counter() - 1.5)
    assert payload["input_tokens"] == 1200
    assert payload["output_tokens"] == 80
    assert payload["llm_calls"] == 3
    assert payload["tool_calls"] == 2
    assert 1400 <= payload["duration_ms"] < 5000


def test_usage_payload_is_empty_without_usage() -> None:
    assert _usage_payload(None, time.perf_counter()) == {}
