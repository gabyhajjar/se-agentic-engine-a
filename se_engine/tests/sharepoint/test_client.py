"""Tests for GraphClient retry / throttle behavior (moved from sharepoint-gateway)."""

from __future__ import annotations

import re

import httpx
import pytest
import respx

from se_engine.sharepoint.client import GraphClient
from se_engine.sharepoint.errors import AuthError, NotFound, Throttled, Upstream
from se_engine.sharepoint.tokens import REDIS_KEY


def _token_route(mock: respx.MockRouter, token: str = "tok-1") -> respx.Route:
    return mock.post(re.compile(r"https://login\.test/.*")).mock(
        return_value=httpx.Response(200, json={"access_token": token, "expires_in": 3600})
    )


@pytest.mark.asyncio
async def test_happy_get(graph_client: GraphClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token_route(mock)
        mock.get(re.compile(r"https://graph\.test/.*")).mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        resp = await graph_client.request("GET", "/sites/x", op="sp_test")
    assert resp.json() == {"ok": True}


@pytest.mark.asyncio
async def test_401_refresh_and_retry(graph_client: GraphClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        token = mock.post(re.compile(r"https://login\.test/.*")).mock(side_effect=[
            httpx.Response(200, json={"access_token": "old", "expires_in": 3600}),
            httpx.Response(200, json={"access_token": "new", "expires_in": 3600}),
        ])
        upstream = mock.get(re.compile(r"https://graph\.test/.*")).mock(side_effect=[
            httpx.Response(401, json={"error": "expired"}),
            httpx.Response(200, json={"ok": True}),
        ])
        resp = await graph_client.request("GET", "/sites/x", op="sp_test")
    assert resp.json() == {"ok": True}
    assert token.call_count == 2
    assert upstream.call_count == 2
    assert upstream.calls[1].request.headers["Authorization"] == "Bearer new"


@pytest.mark.asyncio
async def test_429_raises_throttled_and_sets_pause(graph_client: GraphClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token_route(mock)
        mock.get(re.compile(r"https://graph\.test/.*")).mock(
            return_value=httpx.Response(
                429, headers={"Retry-After": "37"}, json={"error": "slow"}
            )
        )
        with pytest.raises(Throttled) as ei:
            await graph_client.request("GET", "/x", op="sp_test")
    assert ei.value.retry_after_seconds == 37
    assert graph_client.limiter.pause_active


@pytest.mark.asyncio
async def test_503_with_retry_after_treated_as_throttle(graph_client: GraphClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token_route(mock)
        mock.get(re.compile(r"https://graph\.test/.*")).mock(
            return_value=httpx.Response(
                503, headers={"Retry-After": "10"}, json={"error": "busy"}
            )
        )
        with pytest.raises(Throttled):
            await graph_client.request("GET", "/x", op="sp_test")


@pytest.mark.asyncio
async def test_404_raises_not_found(graph_client: GraphClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token_route(mock)
        mock.get(re.compile(r"https://graph\.test/.*")).mock(
            return_value=httpx.Response(404, json={"error": "no"})
        )
        with pytest.raises(NotFound):
            await graph_client.request("GET", "/x", op="sp_test")


@pytest.mark.asyncio
async def test_500_retries_once_then_surfaces(graph_client: GraphClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token_route(mock)
        upstream = mock.get(re.compile(r"https://graph\.test/.*")).mock(side_effect=[
            httpx.Response(500, text="boom1"),
            httpx.Response(500, text="boom2"),
        ])
        with pytest.raises(Upstream):
            await graph_client.request("GET", "/x", op="sp_test")
    assert upstream.call_count == 2


@pytest.mark.asyncio
async def test_500_recovers_on_retry(graph_client: GraphClient) -> None:
    with respx.mock(assert_all_called=True) as mock:
        _token_route(mock)
        mock.get(re.compile(r"https://graph\.test/.*")).mock(side_effect=[
            httpx.Response(500, text="boom"),
            httpx.Response(200, json={"ok": True}),
        ])
        resp = await graph_client.request("GET", "/x", op="sp_test")
    assert resp.json() == {"ok": True}


@pytest.mark.asyncio
async def test_persistent_401_raises_auth_error(graph_client: GraphClient) -> None:
    await graph_client.token_mgr.redis.set(REDIS_KEY, "tok")
    with respx.mock(assert_all_called=True) as mock:
        _token_route(mock, token="new")
        mock.get(re.compile(r"https://graph\.test/.*")).mock(
            return_value=httpx.Response(401, json={"error": "bad"})
        )
        with pytest.raises(AuthError):
            await graph_client.request("GET", "/x", op="sp_test")
