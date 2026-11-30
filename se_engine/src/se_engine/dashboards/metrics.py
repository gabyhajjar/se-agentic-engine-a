"""Prometheus metrics."""

from __future__ import annotations

from prometheus_client import Counter, Histogram

render_total = Counter(
    "dashboard_render_total",
    "Dashboard renders",
    ["result"],  # ok | expired | denied | not_found | error
)

render_latency_seconds = Histogram(
    "dashboard_render_latency_seconds",
    "End-to-end render latency",
)

blocks_rendered_total = Counter(
    "dashboard_blocks_rendered_total",
    "Total blocks rendered",
    ["kind"],  # chart | metric | table | text | error
)

block_query_latency_seconds = Histogram(
    "dashboard_block_query_latency_seconds",
    "Block query latency",
    ["kind"],  # query | aggregate
)

result_cache_total = Counter(
    "dashboard_result_cache_total",
    "Block-query result cache lookups",
    ["result"],  # hit | miss
)
# NOTE: the ephemeral-sweep counter is gone — the hourly TTL DELETE moved out to
# se_engine.worker (R2). This render process is pure app_ro; it never sweeps.

drill_total = Counter(
    "dashboard_drill_total",
    "Drill-through requests by result",
    ["result"],
)
