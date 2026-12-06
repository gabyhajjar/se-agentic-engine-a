"""Shared fixtures for se_engine.worker tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import fakeredis.aioredis
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from se_engine.audit import NullAuditWriter
from se_engine.config import Settings

# Well-formed but never-connected DSN: create_async_engine parses it (asyncpg
# dialect) without opening a socket, which is all the worker constructors need.
DUMMY_DSN = "postgresql+asyncpg://localhost:5432/t"


def make_worker_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "POSTGRES_DSN": DUMMY_DSN,
        "REDIS_URL": "redis://fake",
        "LOG_LEVEL": "WARNING",
        "CONSUMER_CONCURRENCY": 1,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


@pytest.fixture
def worker_settings() -> Settings:
    return make_worker_settings()


@pytest_asyncio.fixture
async def redis_fake() -> AsyncIterator[fakeredis.aioredis.FakeRedis]:
    client = fakeredis.aioredis.FakeRedis()
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
def dummy_factory() -> async_sessionmaker:
    engine = create_async_engine(DUMMY_DSN)
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def null_audit() -> NullAuditWriter:
    return NullAuditWriter()
