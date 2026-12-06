"""Tests for the RAGaaS two-leg TokenManager (P8-7 R1.1/R1.3)."""

from __future__ import annotations

import httpx
import pytest
import respx

from se_engine.ragaas.errors import AuthError
from se_engine.ragaas.tokens import REDIS_KEYS, TokenManager


@pytest.mark.asyncio
async def test_refresh_caches_token_per_leg(ingest_tokens: TokenManager) -> None:
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(ingest_tokens.settings.RAGAAS_SSO_TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={"access_token": "tok-ing", "token_type": "Bearer", "expires_in": 3600},
            )
        )
        token = await ingest_tokens.refresh()
        assert token == "tok-ing"
        assert route.called

    cached = await ingest_tokens.redis.get(REDIS_KEYS["ingest"])
    assert cached == b"tok-ing"
    assert ingest_tokens.token_age_seconds is not None
    assert ingest_tokens.token_age_seconds <= 1


@pytest.mark.asyncio
async def test_legs_use_distinct_redis_keys_and_credentials(
    ingest_tokens: TokenManager, search_tokens: TokenManager
) -> None:
    assert REDIS_KEYS["ingest"] != REDIS_KEYS["search"]
    seen_basic: list[str] = []

    def capture(request: httpx.Request) -> httpx.Response:
        seen_basic.append(request.headers["Authorization"])
        return httpx.Response(200, json={"access_token": f"tok-{len(seen_basic)}"})

    with respx.mock() as mock:
        mock.post(ingest_tokens.settings.RAGAAS_SSO_TOKEN_URL).mock(side_effect=capture)
        await ingest_tokens.refresh()
        await search_tokens.refresh()

    # Two different Basic credentials → the legs really are independent pairs.
    assert len(seen_basic) == 2
    assert seen_basic[0] != seen_basic[1]
    assert await ingest_tokens.redis.get(REDIS_KEYS["ingest"]) == b"tok-1"
    assert await search_tokens.redis.get(REDIS_KEYS["search"]) == b"tok-2"


@pytest.mark.asyncio
async def test_get_returns_cached_without_refresh(search_tokens: TokenManager) -> None:
    await search_tokens.redis.set(REDIS_KEYS["search"], "cached-tok")
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(search_tokens.settings.RAGAAS_SSO_TOKEN_URL)
        token = await search_tokens.get()
        assert token == "cached-tok"
        assert not route.called


@pytest.mark.asyncio
async def test_okta_5xx_raises_and_increments_error_metric(
    ingest_tokens: TokenManager,
) -> None:
    from se_engine.ragaas import metrics as m

    before = m.token_refresh_total.labels(leg="ingest", result="error")._value.get()
    with respx.mock(assert_all_called=True) as mock:
        mock.post(ingest_tokens.settings.RAGAAS_SSO_TOKEN_URL).mock(
            return_value=httpx.Response(500, text="boom")
        )
        with pytest.raises(AuthError):
            await ingest_tokens.refresh()

    after = m.token_refresh_total.labels(leg="ingest", result="error")._value.get()
    assert after == before + 1
