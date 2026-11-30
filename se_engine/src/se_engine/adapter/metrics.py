"""Prometheus metrics — names match services/bot-adapter/interface.md."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

ws_connected = Gauge(
    "bot_adapter_ws_connected", "1 if the Webex websocket is connected"
)

recv_total = Counter(
    "bot_adapter_recv_total", "Inbound Webex messages processed", ["result"]
)

send_total = Counter(
    "bot_adapter_send_total", "Outbound Webex messages sent", ["result"]
)

recv_latency_seconds = Histogram(
    "bot_adapter_recv_latency_seconds",
    "Recv-loop processing time per frame",
)

ws_reconnects_total = Counter(
    "bot_adapter_ws_reconnects_total", "Times the websocket reconnected"
)
