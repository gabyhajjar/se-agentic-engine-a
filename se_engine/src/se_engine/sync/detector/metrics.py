"""Prometheus metrics."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

polls_total = Counter(
    "sync_detector_polls_total",
    "Poll cycles (per file) completed",
    ["result"],  # ok | throttled | error | no_change
)

changes_detected_total = Counter(
    "sync_detector_changes_detected_total",
    "eTag changes detected",
    ["table"],
)

poll_duration_seconds = Histogram(
    "sync_detector_poll_duration_seconds",
    "Full poll-cycle duration",
)

last_poll_ts = Gauge(
    "sync_detector_last_poll_ts",
    "Unix ts of the last poll cycle start",
)

active_tables = Gauge(
    "sync_detector_active_tables",
    "Number of tables with status=live",
)
