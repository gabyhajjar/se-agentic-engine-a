"""Prometheus metrics for the MS Graph client.

Moved verbatim from sharepoint-gateway (P1). Names unchanged.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

calls_total = Counter(
    "sp_gateway_calls_total",
    "Outbound Graph calls",
    ["op", "result"],
)

call_latency_seconds = Histogram(
    "sp_gateway_call_latency_seconds",
    "Outbound Graph call latency",
    ["op"],
)

throttled_total = Counter(
    "sp_gateway_throttled_total",
    "Times Graph returned 429/503 with Retry-After",
)

pause_active = Gauge(
    "sp_gateway_pause_active",
    "1 if a global Retry-After pause is currently in effect, else 0",
)

token_age_seconds = Gauge(
    "sp_gateway_token_age_seconds",
    "Age of the cached Graph access token, seconds",
)

token_refresh_total = Counter(
    "sp_gateway_token_refresh_total",
    "Graph token refresh attempts",
    ["result"],
)

pool_in_flight = Gauge(
    "sp_gateway_pool_in_flight",
    "Currently-running Graph calls (worker pool occupancy)",
)

pool_queued = Gauge(
    "sp_gateway_pool_queued",
    "Coroutines waiting on the worker pool semaphore",
)

bucket_tokens_available = Gauge(
    "sp_gateway_bucket_tokens_available",
    "Tokens available in the rate-limit bucket",
)
