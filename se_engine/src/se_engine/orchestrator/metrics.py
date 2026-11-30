"""Prometheus metrics. Subset for MVP — see services/ai-engine/interface.md."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

message_processed_total = Counter(
    "ai_engine_message_processed_total",
    "Inbound messages processed",
    ["result"],
)

message_latency_seconds = Histogram(
    "ai_engine_message_latency_seconds",
    "Per-message processing latency",
)

circuit_call_latency_seconds = Histogram(
    "ai_engine_circuit_call_latency_seconds",
    "Latency of a single circuit-gateway call",
    ["model"],
)

circuit_tokens_total = Counter(
    "ai_engine_circuit_tokens_total",
    "LLM tokens consumed",
    ["kind", "model"],
)

active_sessions = Gauge(
    "ai_engine_active_sessions",
    "Number of session:webex:* keys currently in Redis (sampled)",
)
