"""Prometheus metrics — see services/sync-writeback/interface.md."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

events_total = Counter(
    "sync_writeback_events_total",
    "Events processed",
    ["op", "result"],  # op: insert | update | delete | unknown
                       # result: ok | denied | throttled | deferred | error | dlq | skipped
)

latency_seconds = Histogram(
    "sync_writeback_latency_seconds",
    "Per-event end-to-end latency",
    ["op"],
)

delayed_queue_depth = Gauge(
    "sync_writeback_delayed_queue_depth",
    "Entries currently scheduled in delayed:queue:writeback",
)

pending_messages = Gauge(
    "sync_writeback_pending_messages",
    "Pending entries in the consumer group (sampled)",
)
