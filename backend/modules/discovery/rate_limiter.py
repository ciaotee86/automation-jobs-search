"""Per-source rate limiter backed by Redis with thread-safe in-memory fallback."""

from __future__ import annotations

import math
import threading
import time
import uuid
from collections import deque

from pydantic import BaseModel
from redis.exceptions import RedisError

from backend.core.errors import RateLimitError
from backend.core.logging import get_logger
from backend.modules.queueing.redis_client import RedisClientWrapper, get_redis_wrapper

logger = get_logger(__name__)


class RateLimitDecision(BaseModel):
    """Outcome of a single rate-limit check/consume operation."""

    allowed: bool
    limit: int
    used: int
    remaining: int
    reset_after_seconds: int
    backend: str


class SourceRateLimiter:
    """Rate limiter enforcing per-source RPM caps via Redis with in-memory fallback."""

    def __init__(
        self,
        redis_wrapper: RedisClientWrapper | None = None,
        *,
        key_prefix: str = "ratelimit:source",
    ) -> None:
        self._redis = redis_wrapper
        self._key_prefix = key_prefix
        self._lock = threading.Lock()
        self._memory_windows: dict[str, deque[float]] = {}

    def _consume_memory(
        self,
        source_key: str,
        *,
        rpm_limit: int,
        window_seconds: int,
    ) -> RateLimitDecision:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._memory_windows.setdefault(source_key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= rpm_limit:
                oldest = bucket[0]
                reset_after = max(1, math.ceil((oldest + window_seconds) - now))
                return RateLimitDecision(
                    allowed=False,
                    limit=rpm_limit,
                    used=len(bucket),
                    remaining=0,
                    reset_after_seconds=reset_after,
                    backend="memory",
                )

            bucket.append(now)
            used = len(bucket)
            remaining = max(0, rpm_limit - used)
            reset_after = max(1, math.ceil((bucket[0] + window_seconds) - now))
            return RateLimitDecision(
                allowed=True,
                limit=rpm_limit,
                used=used,
                remaining=remaining,
                reset_after_seconds=reset_after,
                backend="memory",
            )

    async def check_and_consume(
        self,
        source_id: str | uuid.UUID,
        *,
        rpm_limit: int = 10,
        window_seconds: int = 60,
    ) -> RateLimitDecision:
        """Consume 1 token for source_id if within rpm_limit over window_seconds."""
        effective_limit = max(1, int(rpm_limit))
        effective_window = max(1, int(window_seconds))
        source_str = str(source_id)
        bucket_epoch = int(time.time() // effective_window)
        redis_key = f"{self._key_prefix}:{source_str}:{bucket_epoch}"

        wrapper = self._redis or get_redis_wrapper()
        if hasattr(wrapper, "incr_with_ttl"):
            try:
                used = await wrapper.incr_with_ttl(redis_key, effective_window)
                allowed = used <= effective_limit
                remaining = max(0, effective_limit - min(used, effective_limit))
                seconds_into_bucket = int(time.time()) % effective_window
                reset_after = max(1, effective_window - seconds_into_bucket)
                return RateLimitDecision(
                    allowed=allowed,
                    limit=effective_limit,
                    used=used,
                    remaining=remaining,
                    reset_after_seconds=reset_after,
                    backend="redis",
                )
            except (RedisError, OSError, AttributeError) as exc:
                logger.warning(
                    "Redis rate limiter unavailable; using in-memory fallback",
                    extra={"source_id": source_str, "error_type": type(exc).__name__},
                )
        return self._consume_memory(
            source_str,
            rpm_limit=effective_limit,
            window_seconds=effective_window,
        )

    async def acquire_or_raise(
        self,
        source_id: str | uuid.UUID,
        *,
        rpm_limit: int = 10,
        window_seconds: int = 60,
    ) -> RateLimitDecision:
        """Consume 1 token or raise RateLimitError (HTTP 429)."""
        decision = await self.check_and_consume(
            source_id,
            rpm_limit=rpm_limit,
            window_seconds=window_seconds,
        )
        if not decision.allowed:
            raise RateLimitError(
                f"Rate limit exceeded for source {source_id}.",
                details={
                    "source_id": str(source_id),
                    "limit": decision.limit,
                    "reset_after_seconds": decision.reset_after_seconds,
                },
            )
        return decision

    @staticmethod
    def compute_backoff_seconds(
        attempt: int,
        *,
        base_seconds: float = 2.0,
        max_seconds: float = 300.0,
        retry_after: float | None = None,
    ) -> float:
        """Compute bounded exponential backoff (respecting explicit Retry-After if larger)."""
        exp = min(max_seconds, base_seconds * (2 ** max(0, attempt)))
        if retry_after is not None and retry_after > 0:
            return min(max_seconds, max(exp, float(retry_after)))
        return exp
