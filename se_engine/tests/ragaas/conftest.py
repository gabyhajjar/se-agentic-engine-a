"""Shared test fixtures for se_engine.ragaas (P8-7 R1.1)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import fakeredis.aioredis
import pytest_asyncio

from se_engine.ragaas.client import RagaasClient
from se_engine.ragaas.config import Settings
from se_engine.ragaas.tokens import TokenManager


def make_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "RAGAAS_SSO_TOKEN_URL": "https://okta.test/oauth2/v1/token",
        "RAGAAS_INGEST_URL": "https://ragaas.test/genai-rag/ingest/v1.0/ragaas_ingest",
        "RAGAAS_CHAT_URL": "https://ragaas.test/genai-rag/api/v2.0/ragaas",
        "RAGAAS_INGEST_API_KEY": "test-tenant",
        "RAGAAS_INGEST_CLIENT_ID": "test-ingest-id",
        "RAGAAS_INGEST_CLIENT_SECRET": "test-ingest-secret",
        "RAGAAS_SEARCH_API_KEY": "test-tenant-key",
        "RAGAAS_SEARCH_CLIENT_ID": "test-search-id",
        "RAGAAS_SEARCH_CLIENT_SECRET": "test-search-secret",
        "REDIS_URL": "redis://fake",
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
async def ingest_tokens(
    settings: Settings, redis_fake: fakeredis.aioredis.FakeRedis
) -> TokenManager:
    return TokenManager(settings, redis_fake, "ingest")


@pytest_asyncio.fixture
async def search_tokens(
    settings: Settings, redis_fake: fakeredis.aioredis.FakeRedis
) -> TokenManager:
    return TokenManager(settings, redis_fake, "search")


@pytest_asyncio.fixture
async def ragaas_client(
    settings: Settings,
    ingest_tokens: TokenManager,
    search_tokens: TokenManager,
) -> AsyncIterator[RagaasClient]:
    client = RagaasClient(settings, ingest_tokens, search_tokens)
    try:
        yield client
    finally:
        await client.aclose()
