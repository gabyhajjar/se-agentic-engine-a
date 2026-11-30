"""Prometheus metrics exported by the RAGaaS client (P8-7 R1.1/R1.3).

Token ages are gauges on /metrics per the monolith convention (the healthz
body stays ``{"status": "ok"}`` — build-plan amendment, v2 critique).
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

ingest_total = Counter(
    "ragaas_ingest_total",
    "RAGaaS ingest calls",
    ["action", "result"],
)

ingest_latency_seconds = Histogram(
    "ragaas_ingest_latency_seconds",
    "RAGaaS ingest call latency",
)

search_total = Counter(
    "ragaas_search_total",
    "RAGaaS search calls",
    ["result"],
)

search_latency_seconds = Histogram(
    "ragaas_search_latency_seconds",
    "RAGaaS search call latency",
)

token_age_seconds = Gauge(
    "ragaas_token_age_seconds",
    "Age (seconds) of the cached Okta SSO token, per leg",
    ["leg"],
)

token_refresh_total = Counter(
    "ragaas_token_refresh_total",
    "Okta SSO token refresh attempts, per leg",
    ["leg", "result"],
)

ledger_docs = Gauge(
    "ragaas_ledger_docs",
    "Documents in the tenant ingestion ledger, by pipeline status (A8)",
    ["status"],
)

ledger_poll_total = Counter(
    "ragaas_ledger_poll_total",
    "Periodic ledger polls feeding the doc-count gauges",
    ["result"],
)
