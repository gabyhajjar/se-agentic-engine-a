"""Tests for the CIRCUIT TokenManager (moved from circuit-gateway)."""

from __future__ import annotations

import asyncio

import httpx
import pytest
import respx

from se_engine.circuit.errors import AuthError
from se_engine.circuit.tokens import REDIS_KEY, TokenManager


@pytest.mark.asyncio
async def test_refresh_caches_token(token_mgr: TokenManager) -> None:
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(token_mgr.settings.OKTA_TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={"access_token": "tok-abc", "token_type": "Bearer", "expires_in": 3600},
            )
        )
        token = await token_mgr.refresh()
        assert token == "tok-abc"
        assert route.called

    cached = await token_mgr.redis.get(REDIS_KEY)
    assert cached == b"tok-abc"
    assert token_mgr.token_age_seconds is not None
    assert token_mgr.token_age_seconds <= 1


@pytest.mark.asyncio
async def test_okta_5xx_raises_and_increments_error_metric(
    token_mgr: TokenManager,
) -> None:
    from se_engine.circuit import metrics as m

    before = m.token_refresh_total.labels(result="error")._value.get()
    with respx.mock(assert_all_called=True) as mock:
        mock.post(token_mgr.settings.OKTA_TOKEN_URL).mock(
            return_value=httpx.Response(500, text="upstream boom")
        )
        with pytest.raises(AuthError):
            await token_mgr.refresh()

    after = m.token_refresh_total.labels(result="error")._value.get()
    assert after == before + 1


@pytest.mark.asyncio
async def test_get_returns_cached_without_refresh(token_mgr: TokenManager) -> None:
    await token_mgr.redis.set(REDIS_KEY, "cached-tok")
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(token_mgr.settings.OKTA_TOKEN_URL)
        token = await token_mgr.get()
        assert token == "cached-tok"
        assert not route.called


@pytest.mark.asyncio
async def test_stampede_triggers_single_refresh(token_mgr: TokenManager) -> None:
    """10 concurrent get() calls with an empty cache → exactly 1 refresh."""
    call_count = 0

    async def slow_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.05)
        return httpx.Response(
            200, json={"access_token": f"tok-{call_count}", "expires_in": 3600}
        )

    with respx.mock(assert_all_called=True) as mock:
        mock.post(token_mgr.settings.OKTA_TOKEN_URL).mock(side_effect=slow_handler)

        results = await asyncio.gather(*[token_mgr.get() for _ in range(10)])

    assert call_count == 1
    assert all(r == "tok-1" for r in results)


@pytest.mark.asyncio
async def test_force_refresh_bypasses_cache(token_mgr: TokenManager) -> None:
    await token_mgr.redis.set(REDIS_KEY, "stale-tok")
    with respx.mock(assert_all_called=True) as mock:
        mock.post(token_mgr.settings.OKTA_TOKEN_URL).mock(
            return_value=httpx.Response(
                200, json={"access_token": "fresh-tok", "expires_in": 3600}
            )
        )
        token = await token_mgr.get(force=True)
    assert token == "fresh-tok"
