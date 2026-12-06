"""Tests for the Graph TokenManager (moved from sharepoint-gateway)."""

from __future__ import annotations

import asyncio

import httpx
import pytest
import respx

from se_engine.sharepoint.errors import AuthError
from se_engine.sharepoint.tokens import REDIS_KEY, TokenManager


@pytest.mark.asyncio
async def test_refresh_caches_token(token_mgr: TokenManager) -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.post(token_mgr.settings.token_url).mock(
            return_value=httpx.Response(
                200, json={"access_token": "graph-tok", "expires_in": 3600}
            )
        )
        token = await token_mgr.refresh()
    assert token == "graph-tok"
    cached = await token_mgr.redis.get(REDIS_KEY)
    assert cached == b"graph-tok"


@pytest.mark.asyncio
async def test_graph_token_5xx_raises(token_mgr: TokenManager) -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.post(token_mgr.settings.token_url).mock(
            return_value=httpx.Response(500, text="boom")
        )
        with pytest.raises(AuthError):
            await token_mgr.refresh()


@pytest.mark.asyncio
async def test_get_returns_cached(token_mgr: TokenManager) -> None:
    await token_mgr.redis.set(REDIS_KEY, "cached")
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(token_mgr.settings.token_url)
        token = await token_mgr.get()
    assert token == "cached"
    assert not route.called


@pytest.mark.asyncio
async def test_stampede_single_refresh(token_mgr: TokenManager) -> None:
    call_count = 0

    async def slow_handler(req: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.05)
        return httpx.Response(200, json={"access_token": f"t-{call_count}", "expires_in": 3600})

    with respx.mock(assert_all_called=True) as mock:
        mock.post(token_mgr.settings.token_url).mock(side_effect=slow_handler)
        results = await asyncio.gather(*[token_mgr.get() for _ in range(8)])
    assert call_count == 1
    assert all(r == "t-1" for r in results)
