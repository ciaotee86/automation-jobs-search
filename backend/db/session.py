"""Async SQLAlchemy engine and session management supporting PostgreSQL and SQLite."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from backend.db.base import Base

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def init_engine(database_url: str, *, echo: bool = False) -> AsyncEngine:
    """Initialize the module-level async SQLAlchemy engine and session factory."""
    global _engine, _session_factory

    if not database_url:
        raise ValueError("database_url must be a non-empty connection string")

    kwargs: dict[str, Any] = {"echo": echo}

    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in database_url:
            kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_pre_ping"] = True
        kwargs["pool_size"] = max(1, int(os.getenv("DB_POOL_SIZE", "5")))
        kwargs["max_overflow"] = max(0, int(os.getenv("DB_MAX_OVERFLOW", "10")))
        kwargs["pool_recycle"] = max(30, int(os.getenv("DB_POOL_RECYCLE", "300")))

    _engine = create_async_engine(database_url, **kwargs)
    _session_factory = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return _engine


def get_engine() -> AsyncEngine:
    """Return the initialized AsyncEngine, initializing from DATABASE_URL if unset."""
    global _engine
    if _engine is None:
        env_url = os.getenv("DATABASE_URL")
        if env_url:
            return init_engine(env_url)
        raise RuntimeError(
            "Database engine is not initialized. Call init_engine(database_url) first."
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the initialized async session factory."""
    global _session_factory
    if _session_factory is None:
        get_engine()
    if _session_factory is None:
        raise RuntimeError(
            "Session factory is not initialized. Call init_engine(database_url) first."
        )
    return _session_factory


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async database session for FastAPI dependencies or background tasks."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def dispose_engine() -> None:
    """Dispose the active async engine and reset module state."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


__all__ = [
    "Base",
    "dispose_engine",
    "get_async_session",
    "get_engine",
    "get_session_factory",
    "init_engine",
]
