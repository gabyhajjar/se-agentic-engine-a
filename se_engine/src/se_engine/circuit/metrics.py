"""Prometheus metrics exported by the CIRCUIT client.

Moved verbatim from circuit-gateway (P1). Names unchanged so existing
dashboards/alerts keep working.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

completion_total = Counter(
    "circuit_gateway_completion_total",
    "Total completion calls",
    ["model", "result"],
)

completion_latency_seconds = Histogram(
    "circuit_gateway_completion_latency_seconds",
    "Completion latency",
    ["model"],
)

tokens_total = Counter(
    "circuit_gateway_tokens_total",
    "Total LLM tokens consumed",
    ["model", "kind"],
)

token_age_seconds = Gauge(
    "circuit_gateway_token_age_seconds",
    "Age (seconds) of the cached Okta access token",
)

token_refresh_total = Counter(
    "circuit_gateway_token_refresh_total",
    "Okta token refresh attempts",
    ["result"],
)
