"""Idempotency key helper backed by Redis with an in-memory TTL fallback."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any

from redis.exceptions import RedisError

from backend.core.logging import get_logger
from backend.modules.queueing.redis_client import RedisClientWrapper, get_redis_wrapper

logger = get_logger(__name__)


def build_idempotency_key(namespace: str, *parts: Any) -> str:
    """Build a deterministic SHA-256 idempotency key for queue tasks and API actions."""
    raw = "|".join([namespace.strip().lower(), *(str(part) for part in parts)])
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"idemp:{namespace.strip().lower()}:{digest}"


class IdempotencyHelper:
    """Provides atomic idempotency locking via Redis with in-memory fallback."""

    def __init__(self, redis_wrapper: RedisClientWrapper | None = None) -> None:
        self._redis = redis_wrapper
        self._lock = threading.Lock()
        self._memory_keys: dict[str, tuple[str, float]] = {}
        self._memory_results: dict[str, tuple[str, float]] = {}

    def _prune_memory(self, now: float) -> None:
        expired_keys = [k for k, (_, exp) in self._memory_keys.items() if exp <= now]
        for k in expired_keys:
            del self._memory_keys[k]
        expired_results = [k for k, (_, exp) in self._memory_results.items() if exp <= now]
        for k in expired_results:
            del self._memory_results[k]

    def _acquire_memory(self, full_key: str, value: str, ttl_seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            self._prune_memory(now)
            if full_key in self._memory_keys:
                return False
            self._memory_keys[full_key] = (value, now + max(1, ttl_seconds))
            return True

    async def acquire(
        self,
        key: str,
        *,
        ttl_seconds: int = 3600,
        value: str = "1",
    ) -> bool:
        """Attempt to claim an idempotency key; returns True if claimed, False if duplicate."""
        full_key = key if key.startswith("idemp:") else f"idemp:{key}"
        wrapper = self._redis or get_redis_wrapper()
        try:
            return await wrapper.set_nx_ex(full_key, value, ttl_seconds)
        except (RedisError, OSError) as exc:
            logger.warning(
                "Redis idempotency unavailable; falling back to in-process lock",
                extra={"error_type": type(exc).__name__},
            )
            return self._acquire_memory(full_key, value, ttl_seconds)

    async def release(self, key: str) -> None:
        """Release an idempotency key (e.g., on transient pre-execution validation failure)."""
        full_key = key if key.startswith("idemp:") else f"idemp:{key}"
        with self._lock:
            self._memory_keys.pop(full_key, None)
        wrapper = self._redis or get_redis_wrapper()
        try:
            await wrapper.delete(full_key)
        except (RedisError, OSError):
            pass

    async def get_cached_result(self, key: str) -> dict[str, Any] | None:
        result_key = f"idemp:res:{key}"
        wrapper = self._redis or get_redis_wrapper()
        try:
            raw = await wrapper.get(result_key)
            if raw is not None:
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else None
        except (RedisError, OSError, ValueError):
            pass

        now = time.monotonic()
        with self._lock:
            self._prune_memory(now)
            entry = self._memory_results.get(result_key)
            if entry is not None:
                return json.loads(entry[0])
        return None

    async def store_result(self, key: str, result: dict[str, Any], ttl_seconds: int = 86400) -> None:
        result_key = f"idemp:res:{key}"
        serialized = json.dumps(result, default=str)
        wrapper = self._redis or get_redis_wrapper()
        try:
            await wrapper.set(result_key, serialized, ex=ttl_seconds)
            return
        except (RedisError, OSError):
            pass

        now = time.monotonic()
        with self._lock:
            self._prune_memory(now)
            self._memory_results[result_key] = (serialized, now + max(1, ttl_seconds))
