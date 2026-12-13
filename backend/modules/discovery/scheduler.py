"""Due-source scheduler and quality/cost-driven adaptive scan interval calculator."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import ConflictError
from backend.core.logging import get_logger
from backend.db.base import utc_now
from backend.db.models import Source, SystemSetting
from backend.db.models.enums import PolicyStatus
from backend.modules.audit.service import record_audit_event
from backend.modules.queueing.redis_client import RedisClientWrapper, get_redis_wrapper
from backend.modules.sources.policy import is_upwork_source

logger = get_logger(__name__)


class AdaptiveScheduleConfig(BaseModel):
    """Configurable bounds and thresholds for adaptive source interval tuning."""

    min_interval_seconds: int = Field(default=300, ge=60)
    max_interval_seconds: int = Field(default=86400, ge=300)
    high_yield_threshold: float = Field(default=0.25, ge=0.0, le=1.0)
    high_noise_threshold: float = Field(default=0.70, ge=0.0, le=1.0)
    high_error_threshold: float = Field(default=0.30, ge=0.0, le=1.0)
    speedup_factor: float = Field(default=0.75, gt=0.1, lt=1.0)
    backoff_factor: float = Field(default=1.5, gt=1.0, le=4.0)
    min_records_for_zero_yield_backoff: int = Field(default=10, ge=1)


class SourceSignalMetrics(BaseModel):
    """Quality and error signals used to adapt source scan frequency."""

    records_seen: int = Field(default=0, ge=0)
    qualified_count: int = Field(default=0, ge=0)
    noise_count: int = Field(default=0, ge=0)
    error_count: int = Field(default=0, ge=0)
    total_runs: int = Field(default=0, ge=0)

    @property
    def qualified_rate(self) -> float:
        if self.records_seen <= 0:
            return 0.0
        return min(1.0, max(0.0, self.qualified_count / self.records_seen))

    @property
    def noise_rate(self) -> float:
        if self.records_seen <= 0:
            return 0.0
        return min(1.0, max(0.0, self.noise_count / self.records_seen))

    @property
    def error_rate(self) -> float:
        if self.total_runs <= 0:
            return 0.0
        return min(1.0, max(0.0, self.error_count / self.total_runs))


class AdaptiveScheduleResult(BaseModel):
    """Result of an adaptive scan interval calculation."""

    previous_interval_seconds: int
    new_interval_seconds: int
    changed: bool
    reason: str
    signals: dict[str, float]


class AdaptiveScheduleCalculator:
    """Adjusts scan_interval_seconds within [min, max] using yield, noise, and error rates.

    Never increases frequency solely because a source publishes high raw post volume.
    """

    def __init__(self, config: AdaptiveScheduleConfig | None = None) -> None:
        self.config = config or AdaptiveScheduleConfig()

    def calculate(
        self,
        current_interval_seconds: int,
        metrics: SourceSignalMetrics,
        *,
        min_interval: int | None = None,
        max_interval: int | None = None,
    ) -> AdaptiveScheduleResult:
        low = min_interval if min_interval is not None else self.config.min_interval_seconds
        high = max_interval if max_interval is not None else self.config.max_interval_seconds
        if high < low:
            high = low

        q_rate = metrics.qualified_rate
        n_rate = metrics.noise_rate
        e_rate = metrics.error_rate

        def _clamp(val: float) -> int:
            return max(low, min(high, int(round(val))))

        if e_rate >= self.config.high_error_threshold and metrics.total_runs > 0:
            next_interval = _clamp(current_interval_seconds * self.config.backoff_factor)
            reason = f"Backed off due to elevated error_rate={e_rate:.2f}"
        elif n_rate >= self.config.high_noise_threshold and q_rate < self.config.high_yield_threshold:
            next_interval = _clamp(current_interval_seconds * self.config.backoff_factor)
            reason = f"Backed off due to sustained noise_rate={n_rate:.2f} and qualified_rate={q_rate:.2f}"
        elif q_rate >= self.config.high_yield_threshold and e_rate < self.config.high_error_threshold:
            next_interval = _clamp(current_interval_seconds * self.config.speedup_factor)
            reason = f"Increased frequency due to qualified_rate={q_rate:.2f}"
        elif (
            metrics.records_seen >= self.config.min_records_for_zero_yield_backoff
            and metrics.qualified_count == 0
        ):
            next_interval = _clamp(current_interval_seconds * 1.25)
            reason = f"Backed off due to zero qualified yield across {metrics.records_seen} records"
        else:
            next_interval = _clamp(current_interval_seconds)
            reason = "Interval maintained at steady state"

        return AdaptiveScheduleResult(
            previous_interval_seconds=current_interval_seconds,
            new_interval_seconds=next_interval,
            changed=(next_interval != current_interval_seconds),
            reason=reason,
            signals={
                "qualified_rate": round(q_rate, 4),
                "noise_rate": round(n_rate, 4),
                "error_rate": round(e_rate, 4),
                "records_seen": float(metrics.records_seen),
            },
        )

    async def apply_to_source(
        self,
        session: AsyncSession,
        source: Source,
        metrics: SourceSignalMetrics,
        *,
        min_interval: int | None = None,
        max_interval: int | None = None,
        actor_id: str = "scheduler",
        correlation_id: str | None = None,
    ) -> AdaptiveScheduleResult:
        """Calculate and persist updated scan_interval_seconds with an audit event on change."""
        result = self.calculate(
            int(source.scan_interval_seconds),
            metrics,
            min_interval=min_interval,
            max_interval=max_interval,
        )
        if result.changed:
            before_interval = int(source.scan_interval_seconds)
            source.scan_interval_seconds = result.new_interval_seconds
            await session.flush()
            await record_audit_event(
                session,
                actor_type="SYSTEM",
                actor_id=actor_id,
                action="ADJUST_SOURCE_SCHEDULE",
                entity_type="source",
                entity_id=str(source.id),
                before_json={"scan_interval_seconds": before_interval},
                after_json={
                    "scan_interval_seconds": result.new_interval_seconds,
                    "signals": result.signals,
                },
                reason=result.reason,
                correlation_id=correlation_id,
            )
        return result


class SourceScanLockManager:
    """Per-source distributed lock (`source_scan:{source_id}`) via Redis with asyncio fallback."""

    def __init__(self, *, default_ttl_seconds: int = 600) -> None:
        self.default_ttl_seconds = max(30, int(default_ttl_seconds))
        self._mem_guard = asyncio.Lock()
        self._mem_locks: dict[str, tuple[str, float]] = {}

    def _prune_memory(self, now: float) -> None:
        expired = [k for k, (_, exp) in self._mem_locks.items() if exp <= now]
        for k in expired:
            del self._mem_locks[k]

    async def acquire(
        self,
        source_id: uuid.UUID | str,
        *,
        redis_wrapper: RedisClientWrapper | None = None,
        ttl_seconds: int | None = None,
    ) -> tuple[str, str]:
        """Acquire `source_scan:{source_id}` lock; returns (token, backend) or raises ConflictError."""
        lock_key = f"source_scan:{source_id}"
        ttl = max(30, int(ttl_seconds or self.default_ttl_seconds))
        token = str(uuid.uuid4())
        wrapper = redis_wrapper or get_redis_wrapper()

        if hasattr(wrapper, "set_nx_ex") and hasattr(wrapper, "delete"):
            try:
                acquired = await asyncio.wait_for(
                    wrapper.set_nx_ex(lock_key, token, ttl),
                    timeout=0.35,
                )
                if not acquired:
                    raise ConflictError(
                        f"Discovery scan already in progress for source {source_id}.",
                        details={"source_id": str(source_id), "lock_key": lock_key},
                    )
                return token, "redis"
            except ConflictError:
                raise
            except (RedisError, OSError, TimeoutError, AttributeError) as exc:
                logger.warning(
                    "Redis source scan lock unavailable; using in-memory asyncio lock",
                    extra={"source_id": str(source_id), "error_type": type(exc).__name__},
                )

        now = time.monotonic()
        async with self._mem_guard:
            self._prune_memory(now)
            if lock_key in self._mem_locks:
                raise ConflictError(
                    f"Discovery scan already in progress for source {source_id}.",
                    details={"source_id": str(source_id), "lock_key": lock_key},
                )
            self._mem_locks[lock_key] = (token, now + ttl)
        return token, "memory"

    async def release(
        self,
        source_id: uuid.UUID | str,
        *,
        token: str,
        backend: str,
        redis_wrapper: RedisClientWrapper | None = None,
    ) -> None:
        """Release `source_scan:{source_id}` only if owned by token."""
        lock_key = f"source_scan:{source_id}"
        if backend == "redis":
            wrapper = redis_wrapper or get_redis_wrapper()
            try:
                current = await asyncio.wait_for(wrapper.get(lock_key), timeout=0.35)
                if current == token:
                    await asyncio.wait_for(wrapper.delete(lock_key), timeout=0.35)
            except (RedisError, OSError, TimeoutError, AttributeError):
                pass
            return

        async with self._mem_guard:
            entry = self._mem_locks.get(lock_key)
            if entry is not None and entry[0] == token:
                del self._mem_locks[lock_key]

    @asynccontextmanager
    async def lock(
        self,
        source_id: uuid.UUID | str,
        *,
        redis_wrapper: Any | None = None,
        ttl_seconds: int | None = None,
    ) -> AsyncIterator[str]:
        token, backend = await self.acquire(
            source_id,
            redis_wrapper=redis_wrapper,
            ttl_seconds=ttl_seconds,
        )
        try:
            yield backend
        finally:
            await self.release(
                source_id,
                token=token,
                backend=backend,
                redis_wrapper=redis_wrapper,
            )


_DEFAULT_SCAN_LOCK_MANAGER = SourceScanLockManager()


class SchedulerService:
    """Selects APPROVED, enabled, due sources while respecting global discovery_paused."""

    @staticmethod
    def source_scan_lock(
        source_id: uuid.UUID | str,
        *,
        redis_wrapper: Any | None = None,
        ttl_seconds: int = 600,
    ):
        """Return an async context manager holding `source_scan:{source_id}` lock."""
        return _DEFAULT_SCAN_LOCK_MANAGER.lock(
            source_id,
            redis_wrapper=redis_wrapper,
            ttl_seconds=ttl_seconds,
        )

    @staticmethod
    async def is_discovery_paused(
        session: AsyncSession,
        settings: Settings | None = None,
    ) -> bool:
        cfg = settings or get_settings()
        if cfg.discovery_pause:
            return True

        rows = (
            await session.execute(
                select(SystemSetting).where(
                    SystemSetting.key.in_(("discovery_paused", "discovery_pause"))
                )
            )
        ).scalars().all()
        for row in rows:
            val = row.value_json
            if isinstance(val, dict) and "value" in val:
                val = val["value"]
            if bool(val):
                return True
        return False

    @staticmethod
    async def select_due_sources(
        session: AsyncSession,
        *,
        now: datetime | None = None,
        limit: int = 50,
        settings: Settings | None = None,
    ) -> list[Source]:
        """Return APPROVED, enabled sources whose next_scan_at is unset or <= now."""
        if await SchedulerService.is_discovery_paused(session, settings=settings):
            return []

        check_time = now or utc_now()
        if check_time.tzinfo is None:
            check_time = check_time.replace(tzinfo=timezone.utc)

        stmt = (
            select(Source)
            .where(
                Source.policy_status == PolicyStatus.APPROVED,
                Source.enabled.is_(True),
                or_(Source.next_scan_at.is_(None), Source.next_scan_at <= check_time),
            )
            .order_by(Source.next_scan_at.asc().nullsfirst())
            .limit(max(1, limit))
        )
        bind = session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        candidates = list((await session.execute(stmt)).scalars().all())
        return [
            src
            for src in candidates
            if not is_upwork_source(name=src.name, base_url=src.base_url)
        ]

    @staticmethod
    def compute_next_scan_at(source: Source, *, now: datetime | None = None) -> datetime:
        base_time = now or utc_now()
        if base_time.tzinfo is None:
            base_time = base_time.replace(tzinfo=timezone.utc)
        return base_time + timedelta(seconds=int(source.scan_interval_seconds))
