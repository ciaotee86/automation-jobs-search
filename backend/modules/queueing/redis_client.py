"""Async Redis client wrapper for queue broker, locks, and rate-limit counters."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from backend.core.config import Settings, get_settings
from backend.core.logging import get_logger

logger = get_logger(__name__)


class RedisClientWrapper:
    """Thin async wrapper around redis.asyncio with safe timeouts and health probing."""

    def __init__(self, redis_url: str, *, connect_timeout: float = 2.0, socket_timeout: float = 2.0) -> None:
        self.redis_url = redis_url
        self.connect_timeout = connect_timeout
        self.socket_timeout = socket_timeout
        self._client: aioredis.Redis | None = None

    def get_client(self) -> aioredis.Redis:
        if self._client is None:
            self._client = aioredis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_connect_timeout=self.connect_timeout,
                socket_timeout=self.socket_timeout,
            )
        return self._client

    async def ping(self) -> bool:
        """Return True if Redis responds to PING, False on connection/timeout errors."""
        try:
            client = self.get_client()
            return bool(await client.ping())
        except (RedisError, OSError, ValueError) as exc:
            logger.warning("Redis ping failed", extra={"error_type": type(exc).__name__})
            return False

    async def get(self, key: str) -> str | None:
        return await self.get_client().get(key)

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        result: Any = await self.get_client().set(key, value, ex=ex, nx=nx)
        return bool(result)

    async def set_nx_ex(self, key: str, value: str, ttl_seconds: int) -> bool:
        return await self.set(key, value, ex=ttl_seconds, nx=True)

    async def delete(self, key: str) -> int:
        return int(await self.get_client().delete(key))

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        client = self.get_client()
        pipe = client.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, ttl_seconds, nx=True)
        results = await pipe.execute()
        return int(results[0])

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


@lru_cache(maxsize=1)
def _cached_wrapper(redis_url: str) -> RedisClientWrapper:
    return RedisClientWrapper(redis_url=redis_url)


def get_redis_wrapper(settings: Settings | None = None) -> RedisClientWrapper:
    """Return a RedisClientWrapper configured from runtime settings."""
    cfg = settings or get_settings()
    return _cached_wrapper(cfg.redis_url)
