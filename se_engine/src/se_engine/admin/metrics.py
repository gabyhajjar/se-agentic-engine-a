"""Prometheus metrics for the admin portal."""

from __future__ import annotations

from prometheus_client import Counter, Histogram

request_total = Counter(
    "admin_portal_request_total",
    "HTTP requests handled by the admin portal",
    ["route", "result"],
)

request_latency_seconds = Histogram(
    "admin_portal_request_latency_seconds",
    "Per-request latency for the admin portal",
    ["route"],
)

downstream_call_total = Counter(
    "admin_portal_downstream_call_total",
    "Calls from the admin portal to other internal services",
    ["service", "result"],
)

chat_page_size = Histogram(
    "admin_portal_chat_page_size",
    "Number of turns returned per chat-history page",
    ["thread"],
)
