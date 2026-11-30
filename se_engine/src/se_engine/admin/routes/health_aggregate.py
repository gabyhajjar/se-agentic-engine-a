"""Aggregated /healthz across the current 8+1 topology.

Parallel httpx.get to each live service's /healthz with a 2-second timeout.
Failures land as healthy=false plus the error string; doesn't raise.

The folded legacy services (ai-engine, circuit-gateway, sharepoint-gateway and
the three sync-* services) no longer exist — their surfaces live on ``worker``,
which is probed here instead. Remaining separate containers: admin (self),
dashboard, bot-adapter, mcp-gateway, and the edge-proxy front door."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api")


SERVICES = (
    ("worker",      "WORKER_INTERNAL_URL"),
    ("admin",       "ADMIN_URL"),
    ("dashboard",   "DASHBOARD_URL"),
    ("bot-adapter", "BOT_ADAPTER_URL"),
    ("mcp-gateway", "MCP_GATEWAY_URL"),
    ("edge-proxy",  "EDGE_PROXY_URL"),
)


@router.get("/health")
async def health_aggregate(request: Request) -> JSONResponse:
    settings = request.app.state.settings
    downstream = request.app.state.downstream

    async def probe(name: str, url_key: str | None) -> dict[str, Any]:
        if url_key is None:
            return {"name": name, "healthy": False,
                    "extra": {"error": "no URL configured"}}
        url = getattr(settings, url_key, None)
        if not url:
            return {"name": name, "healthy": False,
                    "extra": {"error": f"{url_key} unset"}}
        result = await downstream.health(
            name, url, ok_redirects=(name == "edge-proxy")
        )
        return {"name": name, **result}

    results = await asyncio.gather(
        *(probe(name, key) for name, key in SERVICES),
        return_exceptions=False,
    )
    return JSONResponse({"services": list(results)})
