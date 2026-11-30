"""Prometheus metrics."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

events_total = Counter(
    "sync_ingester_events_total",
    "Events consumed from queue:sync",
    ["result"],  # ok | throttled | error | aborted | no_change | skipped
)

rows_added_total = Counter(
    "sync_ingester_rows_added_total", "Rows inserted", ["table"]
)

rows_changed_total = Counter(
    "sync_ingester_rows_changed_total", "Rows updated", ["table"]
)

rows_removed_total = Counter(
    "sync_ingester_rows_removed_total", "Rows deleted", ["table"]
)

rows_error_total = Counter(
    "sync_ingester_rows_error_total", "Per-row coercion errors", ["table"]
)

process_duration_seconds = Histogram(
    "sync_ingester_process_duration_seconds",
    "Per-event processing time",
    ["table"],
)

pending_messages = Gauge(
    "sync_ingester_pending_messages",
    "Pending entries in the consumer group (sampled)",
)
