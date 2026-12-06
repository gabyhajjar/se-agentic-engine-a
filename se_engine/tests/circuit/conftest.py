"""Shared test fixtures for se_engine.circuit (moved from circuit-gateway)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import fakeredis.aioredis
import pytest_asyncio

from se_engine.circuit.client import CircuitClient
from se_engine.circuit.config import Settings
from se_engine.circuit.tokens import TokenManager


def make_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "OKTA_CLIENT_ID": "test-okta-id",
        "OKTA_CLIENT_SECRET": "test-okta-secret",
        "OKTA_TOKEN_URL": "https://okta.test/oauth2/v1/token",
        "CIRCUIT_APPKEY": "test-appkey",
        "CIRCUIT_BASE_URL": "https://circuit.test",
        "CIRCUIT_API_VERSION": "2025-04-01-preview",
        "REDIS_URL": "redis://fake",
        "DEFAULT_MODEL": "gemini-3.1-flash-lite",
        "CIRCUIT_ALLOWED_MODELS": "gemini-3.1-flash-lite,gpt-5-nano",
        "TOKEN_CACHE_TTL_SECONDS": 3300,
        "TOKEN_REFRESH_INTERVAL_SECONDS": 3000,
        "LOG_LEVEL": "WARNING",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


@pytest_asyncio.fixture
async def redis_fake() -> AsyncIterator[fakeredis.aioredis.FakeRedis]:
    client = fakeredis.aioredis.FakeRedis()
    try:
        yield client
    finally:
        await client.aclose()


@pytest_asyncio.fixture
async def settings() -> Settings:
    return make_settings()


@pytest_asyncio.fixture
async def token_mgr(
    settings: Settings, redis_fake: fakeredis.aioredis.FakeRedis
) -> TokenManager:
    return TokenManager(settings, redis_fake)


@pytest_asyncio.fixture
async def circuit_client(
    settings: Settings, token_mgr: TokenManager
) -> AsyncIterator[CircuitClient]:
    client = CircuitClient(settings, token_mgr)
    try:
        yield client
    finally:
        await client.aclose()
