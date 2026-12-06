"""Shared test fixtures for se_engine.sharepoint (moved from sharepoint-gateway)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import fakeredis.aioredis
import pytest_asyncio

from se_engine.sharepoint.client import GraphClient
from se_engine.sharepoint.config import Settings
from se_engine.sharepoint.limiter import GraphLimiter
from se_engine.sharepoint.reads import ReadOps
from se_engine.sharepoint.tokens import TokenManager
from se_engine.sharepoint.writes import WriteOps


def make_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "GRAPH_TENANT_ID": "tenant-xyz",
        "GRAPH_CLIENT_ID": "client-xyz",
        "GRAPH_CLIENT_SECRET": "secret-xyz",
        "GRAPH_TOKEN_URL_TEMPLATE": "https://login.test/{tenant}/oauth2/v2.0/token",
        "GRAPH_BASE_URL": "https://graph.test/v1.0",
        "SHAREPOINT_SITE_ID": "site-1",
        "SHAREPOINT_ROOT_FOLDER": "/Shared Documents/Data",
        "GRAPH_POOL_SIZE": 4,
        "GRAPH_RATE_LIMIT_PER_MINUTE": 600,  # high so tests don't wait for refill
        "REDIS_URL": "redis://fake",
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
async def limiter(settings: Settings) -> GraphLimiter:
    return GraphLimiter(
        pool_size=settings.GRAPH_POOL_SIZE,
        per_minute=settings.GRAPH_RATE_LIMIT_PER_MINUTE,
    )


@pytest_asyncio.fixture
async def graph_client(
    settings: Settings, token_mgr: TokenManager, limiter: GraphLimiter
) -> AsyncIterator[GraphClient]:
    client = GraphClient(settings, token_mgr, limiter)
    try:
        yield client
    finally:
        await client.aclose()


@pytest_asyncio.fixture
async def reads(settings: Settings, graph_client: GraphClient) -> ReadOps:
    return ReadOps(settings, graph_client)


@pytest_asyncio.fixture
async def writes(settings: Settings, graph_client: GraphClient) -> WriteOps:
    return WriteOps(settings, graph_client)
