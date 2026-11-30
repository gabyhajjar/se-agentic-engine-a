"""Async SQLAlchemy engine wiring for the app_admin DB role."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def make_engine(dsn: str) -> AsyncEngine:
    # Pool size is intentionally small — the portal is low-traffic.
    return create_async_engine(dsn, pool_size=5, max_overflow=2, pool_pre_ping=True)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
